"""Coordinate capture jobs across API processes that share ArangoDB."""

from functools import partial
from uuid import uuid4

import anyio
import structlog

_LEASE_SECONDS = 60
_LOG = structlog.get_logger(__name__)


async def run_with_capture_lease(graph, key, job) -> None:
    owner = uuid4().hex
    lifetime_ms = int(_LEASE_SECONDS * 1000)
    if not await anyio.to_thread.run_sync(graph.claim_capture_lease, key, owner, lifetime_ms):
        return

    async def renew(cancel_scope):
        while True:
            await anyio.sleep(_LEASE_SECONDS / 3)
            try:
                renewed = await anyio.to_thread.run_sync(
                    partial(graph.claim_capture_lease, key, owner, lifetime_ms, renew=True)
                )
            except Exception as exc:
                _LOG.warning("capture_lease_renewal_failed", error_type=type(exc).__name__)
                renewed = False
            if not renewed:
                cancel_scope.cancel()
                return

    try:
        async with anyio.create_task_group() as active:
            active.start_soon(renew, active.cancel_scope)
            try:
                await job(owner)
            finally:
                active.cancel_scope.cancel()
    finally:
        # On a clean shutdown wait for any in-flight synchronous call before releasing.
        with anyio.CancelScope(shield=True):
            try:
                await anyio.to_thread.run_sync(graph.release_capture_lease, key, owner)
            except Exception as exc:
                _LOG.warning("capture_lease_release_failed", error_type=type(exc).__name__)

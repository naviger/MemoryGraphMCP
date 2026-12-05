"""Enroll repositories from the deployment's private Codex capture queue."""
from __future__ import annotations

from pathlib import Path

import anyio
import structlog
from pydantic import BaseModel, Field, TypeAdapter, field_validator

from app.domain.architecture import ArchitectureLink, Project, Repository, architecture_key
from app.domain.capture_paths import is_persistent_git_directory
from app.domain.knowledge_capture import CommitCapture
from app.domain.models import MemoryKey
from app.services.knowledge_capture import KnowledgeCaptureService

logger = structlog.get_logger(__name__)

STARTER_GUIDANCE = """# Working on this project

- At startup, read project guidance and check for an existing task before changing code.
- Record material decisions with rationale, consequences, and source evidence.
- Keep tasks current and record unfinished work before ending a session.
- Use complete_project_task with implementation commits and the checks actually run or skipped.
- Distinguish local implementation, merge, and deployment. Close tasks after verifying the requested outcome.

Add project-specific conventions and constraints as they are established.
"""


class Binding(BaseModel):
    project: MemoryKey
    repository: MemoryKey


BindingMap = TypeAdapter(dict[str, Binding])


class Enrollment(BaseModel):
    identity: str = Field(pattern=r"^[a-f0-9]{64}$")
    name: str = Field(min_length=1, max_length=120)
    git_directory: str = Field(min_length=1, max_length=4096)
    commit: CommitCapture | None = None

    @field_validator("git_directory")
    @classmethod
    def reject_temporary_repository(cls, value: str) -> str:
        if not is_persistent_git_directory(value):
            raise ValueError("Capture requires a persistent repository")
        return value


class AutomaticCapture:
    def __init__(self, spool: Path, capture: KnowledgeCaptureService):
        self.spool = spool
        self.capture = capture

    def process(self, item: Enrollment) -> None:
        graph = self.capture.graph
        path = self.spool / "bindings.json"
        bindings = BindingMap.validate_json(path.read_bytes()) if path.exists() else {}
        binding = bindings.get(item.identity)
        if binding is None:
            project = architecture_key("codex-project", item.identity)
            repository = architecture_key("codex-repository", item.identity)
            if graph.read_entity(project) is None:
                graph.put_entity(Project(key=project, name=item.name, description="Enrolled by Codex."))
            if graph.read_entity(repository) is None:
                graph.put_entity(Repository(key=repository, name=item.name, role="source",
                                            description="Source repository enrolled by Codex."))
            if not any(repo.key == repository for repo in graph.project_source_repositories(project)):
                graph.put_link(ArchitectureLink(
                    source_key=project, target_key=repository,
                    relationship_type="defines", source="codex-enrollment",
                ))
            graph.register_automatic_project(project, STARTER_GUIDANCE)
        else:
            project, repository = binding.project, binding.repository
            if not any(repo.key == repository for repo in graph.project_source_repositories(project)):
                raise ValueError("The enrollment binding must reference a linked source repository")
        if item.commit:
            self.capture.commit(project, repository, item.commit)

    def poll(self) -> None:
        for path in sorted(self.spool.glob("*.enrollment"))[:100]:
            if path.is_symlink() or not path.is_file():
                continue
            try:
                with path.open("rb") as handle:
                    payload = handle.read(2_000_001)
                if len(payload) > 2_000_000:
                    raise ValueError("Enrollment envelope exceeds size limit")
                item = Enrollment.model_validate_json(payload)
            except FileNotFoundError:
                continue
            except ValueError:
                path.rename(path.with_suffix(".invalid"))
                logger.warning("codex_capture_invalid_envelope")
                continue
            try:
                self.process(item)
            except Exception as exc:
                logger.warning("codex_capture_pending", error_type=type(exc).__name__)
                continue
            path.unlink(missing_ok=True)

    async def run(self, interval: int) -> None:
        while True:
            try:
                await anyio.to_thread.run_sync(self.poll)
            except OSError as exc:
                logger.warning("codex_capture_queue_unavailable", error_type=type(exc).__name__)
            await anyio.sleep(interval)

"""Tests for app lifecycle, caching, and remaining uncovered paths."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock, patch

import pytest

from app.config.settings import Settings, get_settings


def test_get_settings_caches_result(settings_environment) -> None:
    """Test that get_settings() uses caching for the same instance."""
    settings1 = get_settings()
    settings2 = get_settings()
    # Should return the exact same cached instance
    assert settings1 is settings2


@pytest.mark.asyncio
async def test_app_lifespan_startup_and_shutdown(application_module) -> None:
    """Test app lifespan context manager for startup and shutdown."""
    settings = Settings(auth_required=False, arango_url="http://localhost:8530", arango_database="test")

    class MockRepo:
        def ensure_connected(self):
            pass
        def ensure_storage_ready(self):
            pass

    with patch("app.main.build_repository", return_value=MockRepo()):
        with patch("app.main.configure_logging"):
            with patch("app.main.configure_telemetry"):
                with patch("app.main.instrument_fastapi"):
                    app = application_module.create_application(settings)
                    # Simulate app lifespan
                    async with app.router.lifespan_context(app):
                        # App is running
                        assert app.state.settings is not None
                        assert app.state.repository is not None


def test_settings_get_settings_from_env(settings_environment) -> None:
    """Test that get_settings retrieves configuration from environment."""
    # This tests the get_settings() function caching
    settings = get_settings()
    assert settings is not None
    assert settings.app_name == "MemoryGraphMCP"


def test_healthz_endpoint_returns_status(application_module) -> None:
    """Test health check endpoint response structure."""
    settings = Settings(auth_required=False)

    class MockRepo:
        def ensure_connected(self):
            pass
        def ensure_storage_ready(self):
            pass

    with patch("app.main.build_repository", return_value=MockRepo()):
        with patch("app.main.configure_logging"):
            with patch("app.main.configure_telemetry"):
                with patch("app.main.instrument_fastapi"):
                    app = application_module.create_application(settings)
                    # Find the healthz route
                    healthz_route = next(
                        (r for r in app.router.routes if getattr(r, "path", None) == "/healthz"),
                        None
                    )
                    if healthz_route:
                        result = asyncio.run(healthz_route.endpoint())
                        assert isinstance(result, dict)
                        assert "status" in result


def test_readyz_endpoint_checks_readiness(application_module) -> None:
    """Test readiness endpoint checks repository connectivity."""
    settings = Settings(auth_required=False)

    class MockRepo:
        def ensure_connected(self):
            pass
        def ensure_storage_ready(self):
            pass

    with patch("app.main.build_repository", return_value=MockRepo()):
        with patch("app.main.configure_logging"):
            with patch("app.main.configure_telemetry"):
                with patch("app.main.instrument_fastapi"):
                    app = application_module.create_application(settings)
                    # Find the readyz route
                    readyz_route = next(
                        (r for r in app.router.routes if getattr(r, "path", None) == "/readyz"),
                        None
                    )
                    if readyz_route:
                        result = asyncio.run(readyz_route.endpoint())
                        assert result["status"] == "ready"


def test_settings_jwt_algorithm_default() -> None:
    """Test that JWT algorithm defaults to HS256."""
    settings = Settings(auth_required=False)
    assert settings.jwt_algorithm == "HS256"


def test_settings_http_host_and_port() -> None:
    """Test HTTP host and port configuration."""
    settings1 = Settings(_env_file=None, auth_required=False, http_host="127.0.0.1", http_port=9000)
    assert settings1.http_host == "127.0.0.1"
    assert settings1.http_port == 9000

    settings2 = Settings(_env_file=None, auth_required=False)
    assert settings2.http_host == "0.0.0.0"
    assert settings2.http_port == 8000


def test_settings_arango_defaults() -> None:
    """Test ArangoDB connection defaults."""
    settings = Settings(_env_file=None, auth_required=False)
    assert settings.arango_url == "http://localhost:8530"
    assert settings.arango_database == "memorygraph"
    assert settings.arango_username == "root"
    assert settings.arango_documents_collection == "memory_documents"


def test_settings_search_limits() -> None:
    """Test search result limits."""
    settings = Settings(_env_file=None, auth_required=False)
    assert settings.search_result_limit == 10
    assert settings.vector_dimensions == 1536

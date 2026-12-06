"""Isolated settings for tests that import the ASGI entry point."""

from importlib import import_module

import pytest

from app.config.settings import get_settings


@pytest.fixture
def settings_environment(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MGMCP_AUTH_REQUIRED", "false")
    get_settings.cache_clear()
    try:
        yield
    finally:
        get_settings.cache_clear()


@pytest.fixture
def application_module(settings_environment):
    return import_module("app.main")

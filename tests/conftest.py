"""Pytest configuration for async tests using anyio."""

import pytest


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"

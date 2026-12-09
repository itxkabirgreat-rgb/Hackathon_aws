"""Shared pytest configuration for the reports test suite."""

import pytest


@pytest.fixture(autouse=True)
def media_root(settings, tmp_path):
    """Keep test image uploads out of the real media directory."""
    settings.MEDIA_ROOT = str(tmp_path)
    return tmp_path

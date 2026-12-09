import pytest


@pytest.fixture(autouse=True)
def isolated_temp_dir(settings, tmp_path):
    """Redirect the temp directory used by CSV/ZIP import and export (settings.TEMP_DIR) to a per-test directory."""
    settings.TEMP_DIR = str(tmp_path)
    return tmp_path


@pytest.fixture(autouse=True)
def clear_rate_limits():
    """Every test starts with empty rate-limit counters (editor/ratelimit.py); otherwise the password reset
    and registration requests of earlier tests (all from 127.0.0.1) would add up."""
    from django.core.cache import caches
    caches['ratelimit'].clear()

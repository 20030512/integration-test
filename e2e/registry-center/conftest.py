import pytest

from framework.live import required, setting
from framework.sources import repository_snapshot


@pytest.fixture
def registry_source(tmp_path):
    return repository_snapshot(required("E2E_REGISTRY_REPO_PATH"), setting("E2E_REGISTRY_REVISION") or "HEAD",
                               tmp_path / "source")

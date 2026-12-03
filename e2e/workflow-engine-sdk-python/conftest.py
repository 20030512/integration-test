# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Suite-level fixtures for the workflow-engine-sdk FIT package.

The suite talks to the SDK in two ways:

* local cases drive ``WorkflowExecutor`` / ``execute_psop`` with the SDK's own
  ``StubWorkflowEngineClient`` -- no service is started, no network is used;
* environment cases drive a real ``A2ATransport`` or report to a live orchestration-center.
  Missing fixture settings skip the dependent case. Connection failures fail the case.

Per-case scratch space lives under ``e2e/.test-output/tmp`` (git-ignored) rather
than the platform temp directory, so a runner whose temp directory is locked
down by an ACL can still execute the suite; ``E2E_TMP_ROOT`` overrides it.
"""

from __future__ import annotations

import os
import shutil
import sys
import uuid
from pathlib import Path

import pytest

SUITE_DIR = Path(__file__).resolve().parent
REPO_ROOT = SUITE_DIR.parents[1]
sys.path.insert(0, str(SUITE_DIR))

from _support.callbacks import EventCollector


def _tmp_root() -> Path:
    configured = os.getenv("E2E_TMP_ROOT", "").strip()
    root = Path(configured) if configured else REPO_ROOT / "e2e" / ".test-output" / "tmp"
    root.mkdir(parents=True, exist_ok=True)
    return root


@pytest.fixture
def case_dir() -> Path:
    """Per-case scratch directory, removed regardless of the case outcome."""
    directory = _tmp_root() / uuid.uuid4().hex
    directory.mkdir()
    yield directory
    shutil.rmtree(directory, ignore_errors=True)


@pytest.fixture
def psop_dir(case_dir: Path) -> Path:
    """Per-case directory for PSOP fixture files (removed by the case cleanup)."""
    directory = case_dir / "psop"
    directory.mkdir()
    return directory


@pytest.fixture
def events() -> EventCollector:
    """Collects the engine event stream in arrival order."""
    return EventCollector()


def pytest_collection_modifyitems(config, items):
    """Keep the default run to the smoke gate; ``-m full`` selects the rest."""
    if config.option.markexpr:
        return
    default = pytest.mark.skip(reason="not in the default smoke subset; run with -m full")
    for item in items:
        if not item.path.is_relative_to(SUITE_DIR):
            continue
        execution = item.get_closest_marker("execution")
        if execution and execution.args and execution.args[0] != "smoke":
            item.add_marker(default)

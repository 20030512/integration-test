# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Session fixtures for the additional openan-demo e2e cases.

``engine_python`` provisions one interpreter per session that satisfies the
mockagent runtime dependencies; see ``_support/harness.py``.  The deployment
cases from PR #50 do not use these fixtures and keep their own env gates.
"""

from __future__ import annotations

import sys

import pytest

from _support.harness import engine_python as _provision_engine_python


@pytest.fixture(scope="session")
def engine_python(tmp_path_factory) -> str:
    return _provision_engine_python(
        sys.executable, tmp_path_factory.mktemp("engine")
    )

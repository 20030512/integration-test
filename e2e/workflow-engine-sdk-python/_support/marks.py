# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Case metadata and environment gates.

Every test carries the mandatory labels of test-plan section 5.3. The labels are
applied by :func:`case` so a row of the case table maps to exactly one test
function and the case ID stays searchable with ``pytest -k``.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

MILESTONE = "26-winter"
FEATURE = "workflow-engine-sdk"


def case(
    case_id: str,
    *,
    priority: str,
    execution: str,
    components: str = "n/a",
    environment: str = "docker-compose",
    case_type: str = "Functional Test",
) -> Callable:
    """Apply the mandatory case labels (test-plan section 5.3) to one test."""

    def decorate(func: Callable) -> Callable:
        func = pytest.mark.case_id(case_id)(func)
        func = pytest.mark.priority(priority)(func)
        func = pytest.mark.execution(execution)(func)
        func = pytest.mark.components(components)(func)
        func = pytest.mark.environment(environment)(func)
        func = pytest.mark.feature(FEATURE)(func)
        func = pytest.mark.milestone(MILESTONE)(func)
        if execution in {"smoke", "full", "slow"}:
            func = getattr(pytest.mark, execution)(func)
        func.__case_type__ = case_type
        return func

    return decorate

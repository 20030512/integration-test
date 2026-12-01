# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
#
# SPDX-License-Identifier: Apache-2.0

"""Subprocess drivers for the host-side chains of the e2e package.

These modules are NOT imported by the pytest process. They run under
``OC_DRIVER_PYTHON`` (an interpreter with the orchestration-center dependency
set and ``workflow_engine`` >= 0.1.2), started per case by the test files:

- ``sdk_runner``: the host-side SDK driver of execution-observation-001 —
  loads the published PSOP, binds an ExecutionReporter to the returned
  revision and reporting identity, and runs the workflow once through
  ``execute_psop`` with a deterministic recording stub engine client.
- ``host_server``: the standalone Host Agent of the dispatch-proof cases —
  ``HostAgentExecutor`` composed from ``host_agent.service``, serving A2A
  with intake capture plus introspection routes.
"""

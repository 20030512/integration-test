# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""FIT-openan-demo-registry-integration-001: the heartbeat reporting loop.

The existing lifecycle cases register cards into the registry from the test
side (a pull).  This case covers the opposite, product-owned integration
channel: the heartbeat reporter inside the mockagent gateway periodically
POSTs the liveness of every published mockagent_* card to the registry
heartbeat endpoint, adopts the interval announced by the registry response,
carries the owner identity header, and keeps reporting the remaining cards
when the registry rejects one of them with 404.

1. boot a stub registry whose heartbeat answer announces a 1s interval and
   rejects one specific card with 404;
2. boot the gateway with heartbeat reporting enabled against the stub;
3. let two reporting rounds pass, then stop the gateway.

Expected result: the stub receives heartbeats for the other published cards
at roughly the announced interval with the owner CN header, the rejected
card never blocks the others, and the heartbeats stop with the gateway.
"""

from __future__ import annotations

import time

import pytest

from _support.harness import (
    LIVE_ASSURANCE_AGENTS,
    Gateway,
    StubRegistry,
    copy_project,
    demo_repo,
    engine_env,
    free_port,
)

REJECTED_AGENT = "an-l4-ran-agent"


def _card_names(agent_ids: list[str]) -> list[str]:
    names = []
    for agent_id in agent_ids:
        path = demo_repo() / "mockagent" / "agents" / agent_id / "agent_card.json"
        import json

        card = json.loads(path.read_text(encoding="utf-8"))
        names.append(card["name"])
    return names


def test_gateway_heartbeats_published_cards_to_registry(tmp_path, engine_python):
    demo_repo()
    card_names = _card_names([a for a in LIVE_ASSURANCE_AGENTS if a != REJECTED_AGENT])
    rejected_name = _card_names([REJECTED_AGENT])[0]

    copy_project(tmp_path, LIVE_ASSURANCE_AGENTS)
    stub = StubRegistry(interval=1, reject_names={rejected_name}).start()
    env = engine_env(
        tmp_path / "mockagent",
        heartbeat="on",
        registry_url=stub.url,
        heartbeat_interval=1,
    )
    gateway = Gateway(engine_python, tmp_path, env, port=free_port(),
                      agent_ids=LIVE_ASSURANCE_AGENTS)
    try:
        gateway.start()
        assert gateway.health()["status"] == "ok"

        # 2. two reporting rounds at the announced interval
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            rounds = [
                len(stub.beats_for(name)) for name in card_names
            ]
            if all(count >= 2 for count in rounds):
                break
            time.sleep(0.5)
        for name, count in zip(card_names, rounds):
            assert count >= 2, f"{name} was reported {count} times"

        # the owner identity header travels with every heartbeat
        beats = [beat for name in card_names for beat in stub.beats_for(name)]
        assert beats and all(beat["dn"] == "CN=mock-monitor" for beat in beats), beats[:3]

        # the announced interval is adopted (first -> second beat gap >= 0.8s)
        for name in card_names:
            times = [beat["at"] for beat in stub.beats_for(name)]
            gaps = [round(b - a, 3) for a, b in zip(times, times[1:])]
            assert gaps and all(gap >= 0.8 for gap in gaps), (name, gaps)

        # the rejected card is also probed (404) yet never blocks the fleet
        assert stub.beats_for(rejected_name), "the rejected card was never probed"
        assert len(stub.all_beats()) >= 2 * len(card_names)
    finally:
        gateway.stop()

    # 3. heartbeats stop with the gateway
    count_before = len(stub.all_beats())
    time.sleep(3)
    assert len(stub.all_beats()) == count_before
    stub.shutdown()
    stub.server_close()

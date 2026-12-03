"""CloudEvents fixtures and the /api/v1/execution-events client.

Follows the verified ingest contract (orchestrate/server/execution_observation_api.py):

- batch: JSON array, single source + single execution per batch, one
  ``execution.started`` with seq "1" whose data carries ``psop_id`` + the
  published 64-hex ``psop_revision``;
- envelope keys are fixed (extra keys are rejected with INVALID_EVENT_ENVELOPE);
- success answers 200 with a plain body (no envelope), validation failures
  answer ``application/problem+json`` with ``code`` and ``event_index``.
"""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from oc_support.http import HttpResult, request

INGEST_PATH = "/api/v1/execution-events"
BATCH_CONTENT_TYPE = "application/cloudevents-batch+json"
TYPE_PREFIX = "dev.openan.workflow."


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def event(execution_id: str, seq: int, kind: str, data: dict, *,
          source: str, event_id: str | None = None,
          time: str | None = None) -> dict:
    """One CloudEvents 1.0 envelope for the dev.openan.workflow vocabulary."""
    return {
        "specversion": "1.0",
        "id": event_id or str(uuid4()),
        "source": source,
        "type": TYPE_PREFIX + kind + ".v1",
        "subject": execution_id,
        "time": time or _now_iso(),
        "datacontenttype": "application/json",
        "seq": str(seq),
        "data": data,
    }


def start_event(execution_id: str, psop_id: str, revision: str, *,
                source: str) -> dict:
    return event(execution_id, 1, "execution.started",
                 {"psop_id": psop_id, "psop_revision": revision}, source=source)


def finished_event(execution_id: str, seq: int, outcome: str, *,
                   source: str) -> dict:
    return event(execution_id, seq, "execution.finished",
                 {"outcome": outcome}, source=source)


def complete_run_batch(execution_id: str, psop_id: str, revision: str, *,
                       source: str, reply_text: str,
                       task_id: str | None = None,
                       extra_task_progress: bool = False) -> list[dict]:
    """A contiguous batch through execution.finished with > 2 raw events.

    One step (``s0``) with one task (``s0/t0``): started -> agent_call
    sent/received (task.progressed) -> task.finished (outcome + result
    summary carrying ``reply_text``) -> step finished -> execution finished.
    """
    task_identity = {
        "step_ref": "s0",
        "task_ref": "s0/t0",
        "task_id": task_id or str(uuid4()),
        "attempt": 1,
    }
    events = [start_event(execution_id, psop_id, revision, source=source)]
    events.append(event(execution_id, 2, "step.started",
                        {"step_ref": "s0"}, source=source))
    events.append(event(execution_id, 3, "task.started", task_identity, source=source))
    events.append(event(execution_id, 4, "task.progressed",
                        dict(task_identity,
                             interaction={"kind": "agent_call", "phase": "sent"}),
                        source=source))
    events.append(event(execution_id, 5, "task.progressed",
                        dict(task_identity,
                             interaction={"kind": "agent_call", "phase": "received"}),
                        source=source))
    if extra_task_progress:
        events.append(event(execution_id, 6, "task.progressed",
                            dict(task_identity, summary="intermediate answer"),
                            source=source))
    next_seq = len(events) + 1
    events.append(event(execution_id, next_seq, "task.finished",
                        dict(task_identity, outcome="succeeded",
                             result={"summary": reply_text, "outputs": {}}),
                        source=source))
    events.append(event(execution_id, next_seq + 1, "step.finished",
                        {"step_ref": "s0", "outcome": "succeeded"}, source=source))
    events.append(finished_event(execution_id, next_seq + 2, "succeeded",
                                 source=source))
    return events


def post_batch(base_url: str, token: str, batch: list[dict], *,
               verify_tls: bool = False, ca_cert: str | None = None,
               timeout: int = 60) -> HttpResult:
    """POST one CloudEvents batch with the reporter credential."""
    return request(
        "POST", base_url.rstrip("/") + INGEST_PATH,
        json_body=batch,
        headers=[
            f"Authorization: Bearer {token}",
            f"Content-Type: {BATCH_CONTENT_TYPE}",
        ],
        timeout=timeout, verify_tls=verify_tls, ca_cert=ca_cert,
    )


def problem_code(res: HttpResult) -> str | None:
    """The ``code`` field of an application/problem+json rejection."""
    payload = res.json
    if isinstance(payload, dict):
        return payload.get("code")
    return None


class IngestCredential:
    """The resolved reporter identity: a Bearer token + its bound source URN.

    Host-token mode (center runs OPENAN_EXECUTION_HOSTS) resolves directly
    from the environment; user-mode centers fall back to an account token
    plus the ``execution_reporting_source`` the PSOP API returns.
    """

    def __init__(self, token: str, source: str, mode: str):
        self.token = token
        self.source = source
        self.mode = mode

    def __repr__(self) -> str:  # pragma: no cover - diagnostics only
        return f"IngestCredential(source={self.source!r}, mode={self.mode})"


def resolve_ingest_credential(oc_client, config, psop_id: str, *,
                              token: str | None = None) -> IngestCredential:
    """Resolve the credential for reporting ``psop_id`` to this center.

    ``token`` reuses an already-minted external token (the session-scoped
    ``external_token`` fixture): minting a fresh account token per case burns
    the center's per-minute login rate budget and turns later cases into
    429-derived skips. Raises ``RuntimeError`` with an actionable reason when
    neither the host-token path nor the account-token identity path is
    available.
    """
    if config.execution_token and config.execution_source:
        return IngestCredential(config.execution_token, config.execution_source,
                                "host-token")
    if token is None:
        token = _external_token(oc_client, config)
    if not token:
        raise RuntimeError(
            "no ingest credential: OPENAN_EXECUTION_TOKEN/OPENAN_EXECUTION_SOURCE "
            "are not set and the account-token fallback needs ORCH_ACCESS_PASSWORD")
    res = oc_client.external_get_psop(psop_id, token=token)
    if res.status != 200:
        raise RuntimeError(
            f"cannot read reporting source: GET /api/v1/orchestrate/psop/{psop_id} "
            f"-> HTTP {res.status}: {res.body[:200]}")
    data = (res.json or {}).get("data") or {}
    source = data.get("execution_reporting_source")
    if not source:
        raise RuntimeError(
            "the center returned no execution_reporting_source for this PSOP "
            "(external auth must run user/custom mode, or OPENAN_EXECUTION_HOSTS "
            "must be configured)")
    return IngestCredential(token, source, "account-identity")


def external_psop_token(oc_client, config) -> str | None:
    """The external-API token: static bearer token, or a minted account token."""
    return _external_token(oc_client, config)


def _external_token(oc_client, config) -> str | None:
    if config.psop_access_token:
        return config.psop_access_token
    if not config.access_password:
        return None
    res = oc_client.mint_external_token("admin", config.access_password)
    if res.status != 200:
        raise RuntimeError(
            f"POST /api/v1/auth/token failed: HTTP {res.status}: {res.body[:200]}")
    payload = res.json or {}
    token = payload.get("access_token")
    if not token:
        raise RuntimeError(f"token endpoint returned no access_token: {res.body[:200]}")
    return token

# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# SPDX-License-Identifier: Apache-2.0

"""Deterministic OpenAI-compatible chat stub for the generation/retrieval cases.

Run with any stdlib Python (the pytest process's interpreter is enough)::

    python model_stub.py --port <p> --records <json> [--api-key <secret>]

The orchestration center's ``chat`` model is pointed at this server through
``LLM_CONFIG_FILE`` (see ``fixtures/models-stub.yaml``); ``api_key_env`` names
``LLM_CHAT_API_KEY`` on the center process, and the same value is enforced
here so every recorded call also proves the credential path.

Routing is purely structural, mirroring ``orchestrate/core/prompts.py``:

- prompts starting ``Generate a PSOP workflow from the supplied`` are the
  PsopGenerator planning calls. The capability catalog embedded between
  ``## Available capabilities`` and ``## PSOP Format Specification`` carries
  one skill token per skill (``s1``, ``s2``, ...; the real ids are already
  replaced by tokens server-side, the ``name`` labels survive). The answer is
  a two-step AllSuccess draft whose tasks reference catalog tokens, never
  server-owned fields. An intent naming ``capability:<skill name>`` markers
  plans exactly those capabilities, so the generated role workflow binds the
  skills the deployed instance registry serves; without markers the first
  two catalog tokens are planned. When the input text carries the marker
  ``invalid-skill-binding``, the draft instead references a token no catalog
  offers (the rejection fixture).
- prompts starting ``As a senior IT operations expert`` are the retrieval
  calls. The PSOP catalog embedded between ``## Available PSOP Workflows``
  and ``## Selection Criteria`` is filtered to the names that appear in the
  ``## User Intent`` text, ordered by their first occurrence there, and the
  answer is a fenced JSON array of names (empty when nothing matches).

Introspection: ``GET /__e2e/health``, ``GET /__e2e/records`` (per-call log
plus counters), ``POST /__e2e/shutdown``.
"""

from __future__ import annotations

import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

GENERATION_MARKER = "Generate a PSOP workflow from the supplied"
RETRIEVAL_MARKER = "As a senior IT operations expert"
INVALID_BINDING_MARKER = "invalid-skill-binding"
CAPABILITY_MARKER = "capability:"
CHAT_PATH_SUFFIX = "/chat/completions"

_state = {
    "calls": [],
    "counts": {"generation": 0, "retrieval": 0, "unrouted": 0,
               "auth_rejected": 0, "total": 0},
}
_lock = threading.Lock()
_records_path = ""
_expected_key = ""


def _record(call: dict) -> None:
    with _lock:
        _state["calls"].append(call)
        counts = {"generation": 0, "retrieval": 0, "unrouted": 0, "auth_rejected": 0, "total": 0}
        for entry in _state["calls"]:
            for kind in entry["kinds"]:
                counts[kind] = counts.get(kind, 0) + 1
            if entry.get("bearer_ok") is False:
                counts["auth_rejected"] += 1
            counts["total"] += 1
        _state["counts"] = counts
    if _records_path:
        try:
            with open(_records_path, "w", encoding="utf-8") as handle:
                json.dump(_state, handle, ensure_ascii=False, indent=1)
        except OSError:
            pass


def _section(prompt: str, start: str, end: str) -> str | None:
    """The text between two ``##`` heading lines, or None when absent."""
    lines = prompt.splitlines()
    try:
        begin = next(i for i, line in enumerate(lines) if line.strip() == start)
        stop = next(i for i in range(begin + 1, len(lines)) if lines[i].strip() == end)
    except StopIteration:
        return None
    return "\n".join(lines[begin + 1:stop]).strip()


def _generation_answer(prompt: str) -> str:
    catalog_text = _section(prompt, "## Available capabilities", "## PSOP Format Specification")
    intent_text = _section(prompt, "## User Intent", "## Available capabilities")
    if intent_text is None:
        intent_text = _section(prompt, "## SOP steps", "## Available capabilities") or ""
    if not catalog_text:
        raise ValueError("generation prompt carries no capability catalog")
    catalog = json.loads(catalog_text)
    if not isinstance(catalog, list) or not catalog:
        raise ValueError("capability catalog is not a non-empty list")

    # The catalog's skill "name" fields are the human labels the model sees;
    # the real ids are already replaced by sN tokens server-side. Test intents
    # name the exact capability they want planned (``capability:<name>``), so
    # the generated draft is executable against the deployed instance
    # registry; without markers the first two catalog tokens are planned.
    token_by_name = {}
    ordered_tokens = []
    for entry in catalog:
        for skill in entry.get("skills", []):
            token = skill.get("skill")
            if isinstance(token, str) and token:
                ordered_tokens.append(token)
                name = skill.get("name")
                if isinstance(name, str) and name:
                    token_by_name.setdefault(name, token)
    if not ordered_tokens:
        raise ValueError("capability catalog offers no skill token")

    markers = []
    for chunk in intent_text.split(CAPABILITY_MARKER)[1:]:
        head = chunk.strip().splitlines()[0].strip() if chunk.strip() else ""
        if not head:
            continue
        # Two spellings are accepted: the marker name alone on the line, or
        # the marker name as the first word of a longer sentence (trailing
        # punctuation stripped) -- test intents embed the marker naturally.
        first_word = head.split()[0].rstrip(".,;:!?，。；：！？")
        for name in (head, first_word):
            if name and name in token_by_name and token_by_name[name] not in markers:
                markers.append(token_by_name[name])
                break
    if not markers:
        markers = ordered_tokens[:2]
    while len(markers) < 2:
        markers.append(markers[0])

    draft = {
        "name": "e2e generated draft",
        "description": "deterministic two-step stub draft",
        "steps": [
            {
                "name": "e2e_step_one",
                "type": "AllSuccess",
                "subtasks": [{
                    "description": "stub planned step one",
                    "agent": "catalog",
                    "skill": markers[0],
                }],
                "next": [{"step": "e2e_step_two", "condition": ""}],
                "layer": 0,
                "context_from": None,
            },
            {
                "name": "e2e_step_two",
                "type": "AllSuccess",
                "subtasks": [{
                    "description": "stub planned step two",
                    "agent": "catalog",
                    "skill": markers[1],
                }],
                "next": [],
                "layer": 1,
                "context_from": None,
            },
        ],
    }
    if INVALID_BINDING_MARKER in intent_text:
        # The rejection fixture: a token no catalog offers. Deterministic on
        # every retry because the marker lives in the input, not the suffix.
        draft["steps"][0]["subtasks"][0]["skill"] = "s-bogus-token"
    return json.dumps(draft, ensure_ascii=False)


def _retrieval_answer(prompt: str) -> str:
    intent_text = _section(prompt, "## User Intent", "## Available PSOP Workflows") or ""
    catalog_text = _section(prompt, "## Available PSOP Workflows", "## Selection Criteria")
    if not catalog_text:
        raise ValueError("retrieval prompt carries no PSOP catalog")
    catalog = json.loads(catalog_text)
    lowered = intent_text.lower()
    matched = []
    for entry in catalog:
        name = entry.get("name")
        if isinstance(name, str) and name and name.lower() in lowered:
            matched.append((lowered.index(name.lower()), name))
    matched.sort()
    names = [name for _, name in matched]
    return "```json\n" + json.dumps(names, ensure_ascii=False) + "\n```"


def _route(prompt: str) -> tuple[str, str]:
    if prompt.startswith(GENERATION_MARKER):
        return "generation", _generation_answer(prompt)
    if prompt.startswith(RETRIEVAL_MARKER):
        return "retrieval", _retrieval_answer(prompt)
    return "unrouted", "[]"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # noqa: A003 - quiet stdlib logging
        pass

    # ---- introspection ---------------------------------------------------

    def _json(self, status: int, payload) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/__e2e/health":
            self._json(200, {"ok": True})
            return
        if self.path == "/__e2e/records":
            with _lock:
                snapshot = json.loads(json.dumps(_state))
            self._json(200, snapshot)
            return
        self._json(404, {"error": "not found"})

    def do_POST(self):
        global _state
        if self.path == "/__e2e/shutdown":
            self._json(200, {"ok": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        if CHAT_PATH_SUFFIX not in self.path:
            self._json(404, {"error": {"message": f"unknown path {self.path}"}})
            return

        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        bearer_ok = True
        if _expected_key:
            header = self.headers.get("Authorization") or ""
            bearer_ok = header == f"Bearer {_expected_key}"
        if not bearer_ok:
            _record({"ts": time.time(), "path": self.path, "kinds": ["auth_rejected"],
                     "bearer_ok": False, "prompt_head": ""})
            self._json(401, {"error": {"message": "invalid api key", "type": "invalid_request_error"}})
            return

        try:
            payload = json.loads(raw.decode("utf-8"))
            prompt = (payload.get("messages") or [{}])[0].get("content") or ""
            kind, answer = _route(prompt)
        except (ValueError, TypeError, KeyError, IndexError) as exc:
            self._json(400, {"error": {"message": f"malformed chat request: {exc}",
                                       "type": "invalid_request_error"}})
            return
        _record({"ts": time.time(), "path": self.path, "kinds": [kind],
                 "bearer_ok": True, "prompt_head": prompt[:160]})
        self._json(200, {
            "id": "chatcmpl-e2e-stub",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": payload.get("model") or "e2e-stub-chat",
            "choices": [{
                "index": 0,
                "message": {"role": "assistant", "content": answer},
                "finish_reason": "stop",
            }],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        })


def main() -> int:
    global _records_path, _expected_key
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18993)
    parser.add_argument("--records", required=True)
    parser.add_argument("--api-key", default="")
    args = parser.parse_args()
    _records_path = args.records
    _expected_key = args.api_key
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.serve_forever(poll_interval=0.25)
    server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

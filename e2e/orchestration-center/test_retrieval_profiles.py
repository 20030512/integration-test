"""Measure configured live PSOP search pipelines at the model HTTP boundaries."""
import json
from contextlib import ExitStack, contextmanager
from functools import partial

import pytest

from framework.center_deployment import LocalCenter, snapshot, storage
from framework.live import OC, fit, response_json
from framework.model_fixture import chat_response, model_endpoints
from test_ranked_retrieval import definition, remove, store

case = partial(fit, "orchestration-center")
PATH = "/api/v1/orchestrate/search"
INTENT = "Triage the captured circuit incident"
MODELS = {
    "FIT vector-first": [1, 0, 0], "FIT vector-second": [.8, .6, 0],
    "FIT vector-third": [.6, 0, .8], "FIT excluded": [-1, 0, 0],
    "FIT edited": [.98, .1, 0],
}
NAMES = tuple(MODELS)[:4]
ORDERS = {"catalog": [NAMES[3], NAMES[0]], "vector": list(NAMES[:3]), "rerank": [NAMES[2], NAMES[0], NAMES[1]],
          "chat": [NAMES[1], NAMES[2]]}


def configuration(vector=True, rerank=False, llm=False, strict=False, thinking=True):
    values = {"ENABLED": vector, "RERANK": rerank, "LLM_FINAL": llm, "STRICT": strict}
    env = {f"RETRIEVAL_VECTOR_{key}": str(value).lower() for key, value in values.items()}
    return env | {"RETRIEVAL_VECTOR_TOP_K": "3", "RETRIEVAL_VECTOR_MIN_SCORE": "0.01",
                  "RETRIEVAL_LLM_THINKING": str(thinking).lower()}


def embedding(body):
    text = body["input"]
    for name, vector in MODELS.items():
        if text.startswith(f"name: {name}\n"):
            return 200, {"data": [{"embedding": vector}]}
    vector = [-1, 0, 0] if text.startswith("name:") else [1, 0, 0]
    return 200, {"data": [{"embedding": vector}]}


def reranking(body):
    assert body["query"] in (INTENT, "return a valid empty answer")
    assert len(body["documents"]) == 3
    indices = []
    for name in ORDERS["rerank"]:
        indices.append(next(index for index, text in enumerate(body["documents"]) if text.startswith(f"name: {name}\n")))
    return 200, {"results": [{"index": index, "relevance_score": 1.0 - rank / 4}
                             for rank, index in enumerate(indices)]}


def chooser(lane, seen):
    def chat(body):
        prompt = body["messages"][-1]["content"]
        context = prompt.split("## Available PSOP Workflows\n", 1)[1].split("\n\n## Selection Criteria", 1)[0]
        names = [name for name in NAMES if name in context]
        expected = set(NAMES if lane == "catalog" else NAMES[:3])
        assert set(names) == expected
        seen.append([context.index(name) for name in ORDERS["rerank"]])
        answer = ORDERS[lane]
        if "## User Intent\nreturn a valid empty answer\n" in prompt:
            answer = []
        return chat_response(json.dumps(answer))
    return chat


@contextmanager
def search_profile(workspace, mode, config, handlers):
    with ExitStack() as lifetime:
        source = snapshot(workspace)
        env, calls = lifetime.enter_context(model_endpoints(workspace / "models.yml", **handlers))
        database = lifetime.enter_context(storage(mode))
        center = LocalCenter(source, workspace / "runtime", mode, database,
                             RETRIEVAL_VECTOR_INDEX_FILE=str(workspace / "psop-vectors.json"), **(env | config))
        lifetime.callback(center.stop)
        center.start()
        yield center, calls


def authenticated(center, cleanup):
    center.wait_ready()
    editor = cleanup.enter_context(center.connect())
    program = cleanup.enter_context(center.connect())
    center.log_in(editor)
    center.log_in(program, external=True)
    return editor, program


def search(program, intent=INTENT, status=200):
    response = response_json(program.post(PATH, json={"intent": intent, "top_n": 4}), status)
    return [row["name"] for row in response["data"]] if status == 200 else response


@case("FIT-orchestration-center-feature-configuration-001")
@pytest.mark.parametrize(("lane", "mode", "rerank", "chat"), [
    ("catalog", "file", False, True), ("catalog", "postgresql", False, True), ("catalog", "mysql", False, True),
    ("vector", "file", False, False), ("rerank", "postgresql", True, False),
    ("chat", "mysql", False, True), ("chat", "file", True, True),
])
def test_configured_pipeline_calls_only_expected_models_in_order(lane, mode, rerank, chat, tmp_path):
    """FIT-orchestration-center-feature-configuration-001: Compare catalog, vector, rerank and final-chat order and calls."""
    seen = []
    handlers = {"embed": embedding, "rerank": reranking, "chat": chooser("catalog" if lane == "catalog" else "chat", seen)}
    config = configuration(vector=lane != "catalog", rerank=rerank, llm=chat)
    with search_profile(tmp_path, mode, config, handlers) as (center, calls), ExitStack() as cleanup:
        editor, program = authenticated(center, cleanup)
        seeds = [definition(name) for name in NAMES]
        store(editor, cleanup, seeds)
        assert search(program) == ORDERS[lane]
        assert bool(calls["embed"]) is (lane != "catalog")
        assert bool(calls["rerank"]) is rerank
        assert bool(calls["chat"]) is chat
        if rerank and chat:
            assert seen[0] == sorted(seen[0])
            assert search(program, "return a valid empty answer") == []
        if lane == "vector":
            revised = definition("FIT edited", seeds[1]["id"])
            response_json(editor.post(f"{OC}/workflows", json={"psop": revised}), 201)
            remove(editor, seeds[2]["id"])
            assert search(program) == [NAMES[0], "FIT edited"]
            assert any("name: FIT edited\n" in row["input"] for row in calls["embed"])
            index = tmp_path / "psop-vectors.json"
            assert index.is_file() and seeds[2]["id"] not in index.read_text(encoding="utf-8")


@case("FIT-orchestration-center-feature-configuration-002")
@pytest.mark.parametrize("profile", ["fallback", "strict", "rerank-failure", "missing-embed", "missing-rerank"])
def test_retrieval_provider_failure_follows_the_configured_fallback(profile, tmp_path):
    """FIT-orchestration-center-feature-configuration-002: Allow or refuse fallback by profile and validate model startup."""
    def unavailable(_):
        return 503, {"error": {"message": "FIT model temporarily unavailable"}}

    mode = {"fallback": "postgresql", "strict": "mysql"}.get(profile, "file")
    config = configuration(rerank=profile in {"rerank-failure", "missing-rerank"},
                           strict=profile == "strict", thinking=profile != "fallback")
    handlers = {
        "chat": chooser("catalog", []),
        "embed": unavailable if profile in ("fallback", "strict") else embedding,
        "rerank": unavailable if profile == "rerank-failure" else reranking,
    }
    capability = {"missing-embed": "embed", "missing-rerank": "rerank"}.get(profile)
    if capability:
        handlers.pop(capability)
    with search_profile(tmp_path, mode, config, handlers) as (center, calls), ExitStack() as cleanup:
        if capability:
            error = center.expect_startup_failure()
            assert f"configured '{capability}' model" in error
            assert not any(calls.values())
            center.stop()
            center.configuration.update(configuration(vector=False, llm=True))
            center.start()
        editor, program = authenticated(center, cleanup)
        store(editor, cleanup, [definition(name) for name in NAMES])
        if profile == "strict":
            assert search(program, status=500)["message"]
            assert not calls["chat"] and calls["embed"]
        elif profile == "rerank-failure":
            assert search(program) == ORDERS["vector"]
            assert calls["embed"] and calls["rerank"] and not calls["chat"]
        else:
            assert search(program) == ORDERS["catalog"]
            call, = calls["chat"]
            if profile == "fallback":
                assert calls["embed"] and call["thinking"] == {"type": "disabled"}
            else:
                assert not calls.get("embed") and "thinking" not in call

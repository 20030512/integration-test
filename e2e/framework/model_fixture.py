"""Deterministic HTTP model endpoints for live service tests."""
import json
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread


MODEL_PATHS = {"chat": "/v1/chat/completions", "embed": "/v1/embeddings", "rerank": "/v1/rerank"}


@contextmanager
def model_endpoints(config_path, **handlers):
    requests = {capability: [] for capability in handlers}
    errors = []
    routes = {MODEL_PATHS[capability]: capability for capability in handlers}

    class ModelHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            try:
                capability = routes[self.path]
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                assert body["model"] == f"fit-{capability}"
                requests[capability].append(body)
                status, payload = handlers[capability](body)
            except Exception as error:
                errors.append(error)
                payload = {"error": {"message": "Fixture chat response failed"}}
                status = 500
            encoded = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), ModelHandler) as server:
        config = ["models:"]
        for path, capability in routes.items():
            config += [
                f"  {capability}:", "    provider: openai_compatible", f"    model: fit-{capability}",
                f"    url: http://127.0.0.1:{server.server_port}{path}", "    timeout: 5",
            ]
        config_path.write_text("\n".join(config) + "\n", encoding="utf-8")
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": .05})
        worker.start()
        try:
            yield {"LLM_CONFIG_FILE": str(config_path)}, requests
        finally:
            server.shutdown()
            worker.join(timeout=3)
            assert not worker.is_alive()
        assert not errors, errors


def chat_response(content):
    return 200, {"choices": [{"index": 0, "message": {"role": "assistant", "content": content},
                              "finish_reason": "stop"}]}


@contextmanager
def chat_model(config_path, reply):
    with model_endpoints(config_path, chat=lambda body: chat_response(reply(body["messages"]))) as (env, requests):
        yield env, requests["chat"]

from __future__ import annotations

import time
from urllib.parse import quote

from utils.http import HttpResult, request, request_multipart

API = "/rest/v1/orchestrate"
# Server-side defaults (sandbox_api.py); the poll budget is 3x the run timeout
# so slow environments surface `timed_out` from the service instead of here.
POLL_INTERVAL_SECONDS = 2.0
POLL_TIMEOUT_SECONDS = 180.0


class OcLoginError(RuntimeError):
    """The orchestration-center login could not produce a usable session."""


class OcClient:
    """Thin client for the orchestration-center internal API (Bearer session)."""

    def __init__(self, base_url: str, *, verify_tls: bool = False, ca_cert: str | None = None):
        self.base_url = base_url.rstrip("/")
        self.verify_tls = verify_tls
        self.ca_cert = ca_cert
        self.token: str | None = None

    # ---- transport -------------------------------------------------------

    def request(self, method: str, path: str, *, json_body=None, timeout: int = 60,
                headers: list[str] | None = None) -> HttpResult:
        all_headers = list(headers or [])
        if self.token:
            all_headers.append(f"Authorization: Bearer {self.token}")
        return request(
            method, self.base_url + path,
            json_body=json_body, headers=all_headers, timeout=timeout,
            verify_tls=self.verify_tls, ca_cert=self.ca_cert,
        )

    # ---- auth ------------------------------------------------------------

    def login(self, username: str, password: str) -> dict:
        """Log in and keep the session token for later Bearer requests.

        Handles the documented deployments: auth disabled (no token needed),
        a plain session, and the first-boot forced password change flagged by
        ``data.must_change_password`` (rotate to ``<password>1aA!`` and log
        in again, mirroring openan-installation's ``oc_auth`` flow).
        """
        res = self._login_call(username, password)
        if res.status != 200:
            raise OcLoginError(f"login failed: HTTP {res.status} {res.body[:200]}")
        data = (res.json or {}).get("data") or {}
        if not data.get("auth_required"):
            self.token = None
            return {"auth_required": False, "changed": False}
        self.token = self._session_token(res)
        if not self.token:
            raise OcLoginError("login returned auth_required=true without a session_token cookie")
        changed = False
        if data.get("must_change_password"):
            new_password = password + "1aA!"
            change = self.request("POST", f"{API}/auth/change-password", json_body={
                "old_password": password, "new_password": new_password,
            })
            if change.status != 200:
                raise OcLoginError(f"forced password change failed: HTTP {change.status} {change.body[:200]}")
            res = self._login_call(username, new_password)
            if res.status != 200:
                raise OcLoginError(f"re-login after password change failed: HTTP {res.status}")
            self.token = self._session_token(res)
            if not self.token:
                raise OcLoginError("re-login after password change issued no session_token cookie")
            changed = True
        return {"auth_required": True, "changed": changed}

    def _login_call(self, username: str, password: str) -> HttpResult:
        return self.request("POST", f"{API}/auth/login",
                            json_body={"username": username, "password": password})

    @staticmethod
    def _session_token(res: HttpResult) -> str | None:
        return res.cookie("session_token")

    # ---- workflows -------------------------------------------------------

    def create_workflow(self, psop: dict) -> HttpResult:
        return self.request("POST", f"{API}/workflows", json_body={"psop": psop})

    def get_workflow(self, workflow_id: str) -> HttpResult:
        return self.request("GET", f"{API}/workflows/{workflow_id}")

    def delete_workflow(self, workflow_id: str) -> HttpResult:
        return self.request("DELETE", f"{API}/workflows/{workflow_id}")

    def list_workflows(self, *, limit: int | None = None, offset: int | None = None) -> HttpResult:
        """Paged listing: pagination{offset, limit, has_more}, newest first."""
        query = []
        if limit is not None:
            query.append(f"limit={limit}")
        if offset is not None:
            query.append(f"offset={offset}")
        path = f"{API}/workflows" + ("?" + "&".join(query) if query else "")
        return self.request("GET", path)

    # ---- external API (account-token or static bearer) -------------------

    def mint_external_token(self, username: str, password: str) -> HttpResult:
        """POST /api/v1/auth/token -> {access_token, token_type, expires_in}.

        Raw JSON (no envelope); the route is exempt from the session middleware.
        """
        return self.request("POST", "/api/v1/auth/token",
                            json_body={"username": username, "password": password})

    def external_get_psop(self, psop_id: str, *, revision: str | None = None,
                          token: str | None = None) -> HttpResult:
        """GET /api/v1/orchestrate/psop/{id}[?revision=] (frozen revisions)."""
        path = f"/api/v1/orchestrate/psop/{psop_id}"
        if revision is not None:
            path += f"?revision={revision}"
        return self._external_request("GET", path, token=token)

    def external_get_psop_bpmn(self, psop_id: str, *, token: str | None = None) -> HttpResult:
        return self._external_request("GET", f"/api/v1/orchestrate/psop/{psop_id}/bpmn", token=token)

    def _external_request(self, method: str, path: str, *, token: str | None = None,
                           json_body=None, timeout: int = 60) -> HttpResult:
        headers = []
        if token:
            headers.append(f"Authorization: Bearer {token}")
        return request(
            method, self.base_url + path,
            json_body=json_body, headers=headers, timeout=timeout,
            verify_tls=self.verify_tls, ca_cert=self.ca_cert,
        )
    # ---- BPMN export (internal route) ------------------------------------

    def get_workflow_bpmn(self, workflow_id: str) -> HttpResult:
        return self.request("GET", f"{API}/workflows/{workflow_id}/bpmn")

    # ---- solution packages ------------------------------------------------

    def list_solution_packages(self) -> HttpResult:
        return self.request("GET", f"{API}/solution-packages")

    def get_solution_package(self, pdf_filename: str) -> HttpResult:
        return self.request("GET", f"{API}/solution-packages/{pdf_filename}")

    def delete_solution_package(self, pdf_filename: str) -> HttpResult:
        return self.request("DELETE", f"{API}/solution-packages/{pdf_filename}")

    # ---- role catalog ------------------------------------------------------

    def get_role_catalog(self, *, catalog_version: str | None = None) -> HttpResult:
        path = f"{API}/role-catalog"
        if catalog_version is not None:
            path += f"?catalog_version={catalog_version}"
        return self.request("GET", path)

    # ---- execution observation (read side) ----------------------------------

    def list_execution_records(self) -> HttpResult:
        return self.request("GET", f"{API}/execution-records")

    def get_execution_record(self, execution_id: str) -> HttpResult:
        return self.request("GET", f"{API}/execution-records/{execution_id}")

    def delete_execution_record(self, execution_id: str) -> HttpResult:
        return self.request("DELETE", f"{API}/execution-records/{execution_id}")

    def get_execution_events(self, execution_id: str, *, after_cursor: int = 0,
                             limit: int = 100, view: str = "raw",
                             through_cursor: int | None = None,
                             token: str | None = None) -> HttpResult:
        """Paged events: {events: [{cursor, event}], next_cursor} (no envelope).

        ``cursor`` is the run's insertion counter, not the event seq. The
        internal route is used with the session token (the external route is
        the same handler; internal is what the timeline UI consumes).
        """
        query = [f"after_cursor={after_cursor}", f"limit={limit}", f"view={view}"]
        if through_cursor is not None:
            query.append(f"through_cursor={through_cursor}")
        path = f"{API}/executions/{execution_id}/events?" + "&".join(query)
        if token is not None:
            return self._external_request("GET", path, token=token)
        return self.request("GET", path)

    def get_execution_stream(self, execution_id: str, *, last_event_id: str | None = None,
                             budget_seconds: int = 90) -> HttpResult:
        """SSE replay: GET /rest/v1/orchestrate/executions/{id}/stream.

        Reads with a bounded curl budget; a terminal execution closes the
        stream after catch-up, and a fully caught-up re-open answers 204 with
        X-Execution-Stream-State / X-Execution-Cursor headers.
        """
        headers = []
        if last_event_id is not None:
            headers.append(f"Last-Event-ID: {last_event_id}")
        return self.request("GET", f"{API}/executions/{execution_id}/stream",
                            headers=headers, timeout=budget_seconds)

    # ---- execution dispatch (SSE) -------------------------------------------

    def execute_workflow_sse(self, psop_id: str, *, user_intent: str = "",
                              target_agent: str | None = None,
                              scope: str | None = None,
                              authorized_instances: list[str] | None = None,
                              tie_break: str | None = None,
                              budget_seconds: int = 120) -> HttpResult:
        """GET /rest/v1/orchestrate/execute?psop_id= (the signed dispatch path).

        The optional parameters feed dispatch-time role resolution for
        role-bound workflows; ordinary workflows ignore them.
        """
        path = f"{API}/execute?psop_id={psop_id}"
        if user_intent:
            path += f"&user_intent={quote(user_intent)}"
        if target_agent:
            path += f"&target_agent={quote(target_agent)}"
        if scope:
            path += f"&scope={quote(scope)}"
        if authorized_instances:
            path += "&authorized_instances=" + quote(",".join(authorized_instances), safe=",")
        if tie_break:
            path += f"&tie_break={quote(tie_break)}"
        return self.request("GET", path, timeout=budget_seconds)

    # ---- sandbox verification -------------------------------------------

    def run_sandbox(self, workflow_id: str, *, scenario: str, lang: str = "en",
                    templates: list | None = None, psop: dict | None = None,
                    runtime_intent: str | None = None) -> HttpResult:
        body: dict = {"scenario": scenario, "lang": lang}
        if templates is not None:
            body["templates"] = templates
        if psop is not None:
            body["psop"] = psop
        if runtime_intent is not None:
            body["runtime_intent"] = runtime_intent
        return self.request("POST", f"{API}/sandbox/{workflow_id}/run", json_body=body)

    def get_verification(self, verification_id: str) -> HttpResult:
        return self.request("GET", f"{API}/sandbox/verifications/{verification_id}")

    def list_verifications(self) -> HttpResult:
        return self.request("GET", f"{API}/sandbox/verifications")

    def delete_verification(self, verification_id: str) -> HttpResult:
        return self.request("DELETE", f"{API}/sandbox/verifications/{verification_id}")

    def get_verification_events(self, verification_id: str) -> HttpResult:
        return self.request("GET", f"{API}/sandbox/verifications/{verification_id}/events")

    def wait_for_report(self, verification_id: str, *,
                        interval: float = POLL_INTERVAL_SECONDS,
                        timeout: float = POLL_TIMEOUT_SECONDS) -> dict:
        """Bounded poll until the stored report payload is available.

        Returns the stored payload (``status`` + ``report`` + ``events``).
        The job result (``status``) becomes visible slightly before the
        report file is persisted, so a completed status without a report is
        not terminal for the poll; keep waiting until ``report`` appears.
        Raises TimeoutError with the last observed status when the budget is
        exhausted; no wall-clock duration is ever asserted.
        """
        deadline = time.monotonic() + timeout
        last = {"status": "<no response yet>"}
        while True:
            res = self.get_verification(verification_id)
            if res.status == 404:
                raise RuntimeError(f"verification {verification_id} disappeared: HTTP 404")
            if res.status != 200:
                raise RuntimeError(f"polling verification {verification_id} got HTTP {res.status}: {res.body[:200]}")
            payload = res.json or {}
            data = payload.get("data")
            if isinstance(data, dict):
                last = data
                if "report" in data:
                    return data
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"verification {verification_id} did not finish within {timeout:g}s; "
                    f"last status={last.get('status')}")
            time.sleep(interval)

    # ---- sandbox templates ----------------------------------------------

    def put_templates(self, workflow_id: str, templates: list) -> HttpResult:
        return self.request("PUT", f"{API}/sandbox/templates/{workflow_id}", json_body=templates)

    def get_templates(self, workflow_id: str) -> HttpResult:
        return self.request("GET", f"{API}/sandbox/templates/{workflow_id}")

    # ---- unified generation (batch A) ------------------------------------

    def generate_psop_json(self, *, source: str, input_data, name: str | None = None,
                           binding: str | None = None, catalog_version: str | None = None,
                           timeout: int = 120) -> HttpResult:
        """POST /rest/v1/orchestrate/generate-psop (JSON body).

        ``source`` is ``intent`` (``input`` = intent text) or ``preflow``
        (``input`` = a PreFlow object with ``steps_md``). ``binding`` selects
        the role path; ``catalog_version`` requires ``binding=role``.
        """
        body = {"source": source, "input": input_data}
        if name is not None:
            body["name"] = name
        if binding is not None:
            body["binding"] = binding
        if catalog_version is not None:
            body["catalog_version"] = catalog_version
        return self.request("POST", f"{API}/generate-psop", json_body=body,
                            timeout=timeout)

    def generate_psop_pdf(self, pdf_path: str, *, name: str | None = None,
                          binding: str | None = None,
                          catalog_version: str | None = None,
                          timeout: int = 240) -> HttpResult:
        """POST /rest/v1/orchestrate/generate-psop (multipart source=spg_pdf).

        The upload is also imported as a solution package (the response links
        the generated workflow to it).
        """
        fields = [("source", "spg_pdf")]
        if name is not None:
            fields.append(("name", name))
        if binding is not None:
            fields.append(("binding", binding))
        if catalog_version is not None:
            fields.append(("catalog_version", catalog_version))
        return self._multipart(f"{API}/generate-psop", fields=fields,
                               files=[("file", pdf_path, "application/pdf")],
                               timeout=timeout)

    def parse_pdf(self, pdf_path: str, *, timeout: int = 240) -> HttpResult:
        """POST /rest/v1/orchestrate/parse-pdf (internal PDF import).

        Stores the solution package and returns the extracted PreFlow.
        """
        return self._multipart(f"{API}/parse-pdf",
                               files=[("file", pdf_path, "application/pdf")],
                               timeout=timeout)

    def _multipart(self, path: str, *, fields=None, files=None, timeout: int = 120,
                   headers: list[str] | None = None) -> HttpResult:
        all_headers = list(headers or [])
        if self.token:
            all_headers.append(f"Authorization: Bearer {self.token}")
        return request_multipart(
            "POST", self.base_url + path,
            fields=fields, files=files, headers=all_headers, timeout=timeout,
            verify_tls=self.verify_tls, ca_cert=self.ca_cert,
        )

    # ---- retrieval + external search (batch A) ---------------------------

    def retrieve_by_intent(self, user_intent: str) -> HttpResult:
        """POST /rest/v1/orchestrate/retrieve-by-intent (single best match)."""
        return self.request("POST", f"{API}/retrieve-by-intent",
                            json_body={"user_intent": user_intent})

    def retrieve_topn_by_intent(self, user_intent: str, *, top_n: int = 3) -> HttpResult:
        """POST /rest/v1/orchestrate/retrieve-topn-by-intent (ranked ids)."""
        return self.request("POST", f"{API}/retrieve-topn-by-intent",
                            json_body={"user_intent": user_intent, "top_n": top_n})

    def external_search(self, intent: str, *, top_n: int = 5,
                        token: str | None = None) -> HttpResult:
        """POST /api/v1/orchestrate/search (ranked public summaries)."""
        return self._external_request("POST", "/api/v1/orchestrate/search",
                                      token=token, json_body={"intent": intent,
                                                              "top_n": top_n})

    def external_execute(self, task: str, *, token: str | None = None,
                         timeout: int = 120) -> HttpResult:
        """POST /api/v1/orchestrate/execute (SSE; select-and-execute by task)."""
        return self._external_request("POST", "/api/v1/orchestrate/execute",
                                      token=token, json_body={"task": task},
                                      timeout=timeout)

    def external_sop_json(self, sop_content: str, *, name: str | None = None,
                          binding: str | None = None,
                          catalog_version: str | None = None,
                          token: str | None = None,
                          timeout: int = 120) -> HttpResult:
        """POST /api/v1/orchestrate/sop (JSON sop_content authoring)."""
        body = {"sop_content": sop_content}
        if name is not None:
            body["name"] = name
        if binding is not None:
            body["binding"] = binding
        if catalog_version is not None:
            body["catalog_version"] = catalog_version
        return self._external_request("POST", "/api/v1/orchestrate/sop",
                                      token=token, json_body=body, timeout=timeout)

    def external_sop_file(self, file_path: str, *, name: str | None = None,
                          binding: str | None = None,
                          catalog_version: str | None = None,
                          token: str | None = None,
                          timeout: int = 180) -> HttpResult:
        """POST /api/v1/orchestrate/sop (multipart txt/md SOP upload)."""
        headers = []
        if token:
            headers.append(f"Authorization: Bearer {token}")
        fields = []
        if name is not None:
            fields.append(("name", name))
        if binding is not None:
            fields.append(("binding", binding))
        if catalog_version is not None:
            fields.append(("catalog_version", catalog_version))
        content_type = "text/plain" if str(file_path).lower().endswith(".txt") else "text/markdown"
        return request_multipart(
            "POST", self.base_url + "/api/v1/orchestrate/sop",
            fields=fields or None, files=[("file", file_path, content_type)],
            headers=headers, timeout=timeout,
            verify_tls=self.verify_tls, ca_cert=self.ca_cert,
        )

    def external_intent(self, intent: str, *, name: str | None = None,
                        binding: str | None = None,
                        catalog_version: str | None = None,
                        token: str | None = None,
                        timeout: int = 120) -> HttpResult:
        """POST /api/v1/orchestrate/intent (intent authoring)."""
        body = {"intent": intent}
        if name is not None:
            body["name"] = name
        if binding is not None:
            body["binding"] = binding
        if catalog_version is not None:
            body["catalog_version"] = catalog_version
        return self._external_request("POST", "/api/v1/orchestrate/intent",
                                      token=token, json_body=body, timeout=timeout)

    def dispatch_intent(self, intent: str, agent_name: str, *, lang: str | None = None,
                        budget_seconds: int = 120) -> HttpResult:
        """GET /rest/v1/orchestrate/dispatch (intent-only host dispatch, SSE)."""
        path = f"{API}/dispatch?intent={quote(intent)}&agent_name={quote(agent_name)}"
        if lang:
            path += f"&lang={lang}"
        return self.request("GET", path, timeout=budget_seconds)

    # ---- workflow templates (batch A) -------------------------------------

    def list_workflow_templates(self) -> HttpResult:
        """GET /rest/v1/orchestrate/templates (built-in template summaries)."""
        return self.request("GET", f"{API}/templates")

    def import_workflow_template(self, template_id: str) -> HttpResult:
        """POST /rest/v1/orchestrate/templates/{id}/import (fresh draft copy)."""
        return self.request("POST", f"{API}/templates/{template_id}/import")

    # ---- role execution (batch A) ------------------------------------------

    def role_execution_preview(self, psop_id: str, *, scope: str | None = None,
                               authorized_instance_ids: list | None = None,
                               task_overrides: dict | None = None,
                               group_overrides: dict | None = None,
                               tie_break: str | None = None) -> HttpResult:
        """POST /rest/v1/orchestrate/role-execution/preview (read-only plan)."""
        body = {"psop_id": psop_id}
        if scope is not None:
            body["scope"] = scope
        if authorized_instance_ids is not None:
            body["authorized_instance_ids"] = authorized_instance_ids
        if task_overrides is not None:
            body["task_overrides"] = task_overrides
        if group_overrides is not None:
            body["group_overrides"] = group_overrides
        if tie_break is not None:
            body["tie_break"] = tie_break
        return self.request("POST", f"{API}/role-execution/preview", json_body=body)

    def role_execution_execute(self, psop_id: str, confirm_fingerprint: str, *,
                               scope: str | None = None,
                               user_intent: str | None = None,
                               target_agent: str | None = None,
                               task_overrides: dict | None = None,
                               group_overrides: dict | None = None,
                               tie_break: str | None = None,
                               budget_seconds: int = 120) -> HttpResult:
        """POST /rest/v1/orchestrate/role-execution/execute (confirmed SSE run)."""
        body = {"psop_id": psop_id, "confirm_fingerprint": confirm_fingerprint}
        if scope is not None:
            body["scope"] = scope
        if user_intent is not None:
            body["user_intent"] = user_intent
        if target_agent is not None:
            body["target_agent"] = target_agent
        if task_overrides is not None:
            body["task_overrides"] = task_overrides
        if group_overrides is not None:
            body["group_overrides"] = group_overrides
        if tie_break is not None:
            body["tie_break"] = tie_break
        return self.request("POST", f"{API}/role-execution/execute", json_body=body,
                            timeout=budget_seconds)

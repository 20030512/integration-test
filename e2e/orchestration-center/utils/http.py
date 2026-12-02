from __future__ import annotations

import json
import subprocess


class HttpError(RuntimeError):
    """The HTTP transport itself failed (curl could not complete the call)."""


class HttpResult:
    """One curl response: status, raw body, parsed JSON, headers and cookies."""

    def __init__(self, status: int, body: str, set_cookies: list[str],
                 headers: dict[str, str] | None = None):
        self.status = status
        self.body = body
        self.set_cookies = set_cookies
        self.headers = {name.lower(): value for name, value in (headers or {}).items()}

    @property
    def json(self):
        if not self.body:
            return None
        try:
            return json.loads(self.body)
        except ValueError:
            return None

    def envelope(self, key: str = "data"):
        payload = self.json
        if not isinstance(payload, dict):
            raise AssertionError(f"expected a JSON object, got HTTP {self.status}: {self.body[:300]}")
        return payload

    def header(self, name: str) -> str | None:
        """One response header (case-insensitive), value stripped."""
        return self.headers.get(name.lower())

    def cookie(self, name: str) -> str | None:
        for value in self.set_cookies:
            head = value.split(";", 1)[0].strip()
            if head.startswith(f"{name}="):
                return head[len(name) + 1:]
        return None

    def __repr__(self) -> str:  # pragma: no cover - diagnostics only
        return f"HttpResult(status={self.status}, body={self.body[:120]!r})"


def request(
    method: str,
    url: str,
    *,
    json_body=None,
    headers: list[str] | None = None,
    timeout: int = 60,
    verify_tls: bool = False,
    ca_cert: str | None = None,
) -> HttpResult:
    """Run one HTTP call through curl and return the parsed response.

    Mirrors the repo-wide ``curl_request`` convention (``curl -k`` for the
    self-signed test deployments); ``verify_tls=True`` switches verification
    on, optionally against ``ca_cert``. JSON request bodies travel on stdin so
    large payloads never hit the command-line length limit.
    """
    cmd = ["curl", "-s", "-S", "-i", "-w", "\n%{http_code}",
           "--max-time", str(timeout), "-X", method]
    if not verify_tls:
        cmd.append("-k")
    elif ca_cert:
        cmd += ["--cacert", ca_cert]
    for header in headers or []:
        cmd += ["-H", header]
    stdin = None
    if json_body is not None:
        cmd += ["-H", "Content-Type: application/json", "--data-binary", "@-"]
        stdin = json.dumps(json_body, ensure_ascii=False)
    cmd.append(url)
    return _run_curl(cmd, stdin, method, url, timeout)


def request_multipart(
    method: str,
    url: str,
    *,
    fields: list[tuple[str, str]] | None = None,
    files: list[tuple[str, str, str]] | None = None,
    headers: list[str] | None = None,
    timeout: int = 120,
    verify_tls: bool = False,
    ca_cert: str | None = None,
) -> HttpResult:
    """One ``multipart/form-data`` call: text fields plus file uploads.

    ``files`` entries are ``(form name, filesystem path, content type)``;
    curl streams the bytes itself, so binary PDFs never pass through the
    test process. The response parsing is shared with ``request``.
    """
    cmd = ["curl", "-s", "-S", "-i", "-w", "\n%{http_code}",
           "--max-time", str(timeout), "-X", method]
    if not verify_tls:
        cmd.append("-k")
    elif ca_cert:
        cmd += ["--cacert", ca_cert]
    for header in headers or []:
        cmd += ["-H", header]
    for name, value in fields or []:
        cmd += ["-F", f"{name}={value}"]
    for name, path, content_type in files or []:
        cmd += ["-F", f"{name}=@{path};type={content_type}"]
    cmd.append(url)
    return _run_curl(cmd, None, method, url, timeout)


def _run_curl(cmd: list[str], stdin: str | None, method: str, url: str,
              timeout: int) -> HttpResult:
    try:
        proc = subprocess.run(
            cmd, input=stdin, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout + 15,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise HttpError(f"curl {method} {url} failed: {exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise HttpError(f"curl {method} {url} exited {proc.returncode}: {detail}")
    return _parse_output(proc.stdout)


def _parse_output(raw: str) -> HttpResult:
    head, _, status_text = raw.rpartition("\n")
    try:
        status = int(status_text.strip())
    except ValueError:
        status = 0
    headers_blob, _, body = head.partition("\r\n\r\n")
    if not body and "\n\n" in head and "\r\n" not in head:
        # A server that answers with bare LF line endings (rare, but the
        # parse must not silently glue headers into the body).
        headers_blob, _, body = head.partition("\n\n")
    set_cookies = []
    headers = {}
    for line in headers_blob.splitlines():
        if ":" not in line:
            continue
        name, _, value = line.partition(":")
        name, value = name.strip(), value.strip()
        headers.setdefault(name, value)
        if name.lower() == "set-cookie":
            set_cookies.append(value)
    return HttpResult(status, body.strip("\n"), set_cookies, headers)

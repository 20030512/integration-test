from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


class OcConfigError(RuntimeError):
    """The e2e environment is not configured (URLs/tokens missing)."""


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _flag(name: str, default: str = "false") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


def _setting(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _parse_env_file(path: Path) -> dict:
    values = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = _unquote(value.strip())
    return values


def load_env(env_file: Path | None = None) -> dict:
    """Load e2e/.env values into the process env (never overriding real env)."""
    if env_file is None:
        env_file = Path(__file__).resolve().parents[2] / ".env"
    values = _parse_env_file(Path(env_file))
    for key, value in values.items():
        os.environ.setdefault(key, value)
    return values


@dataclass(frozen=True)
class OcConfig:
    base_url: str
    access_password: str
    registry_base_url: str
    registry_token: str
    registry_verify_tls: bool
    registry_ca_cert: str
    # ---- this round: execution observation, dispatch proof, drivers ----
    execution_token: str
    execution_source: str
    psop_access_token: str
    dispatch_key: str
    driver_python: str
    oc_repo_path: str
    solution_packages_dir: str
    # ---- this round: batch A (model stub, role pilot, scoped ingest) ----
    model_stub_port: int
    llm_chat_api_key: str
    role_dispatch_key: str
    technical_port_a: int
    technical_port_b: int
    execution_token_a: str
    execution_source_a: str
    execution_token_b: str
    execution_source_b: str


def _port(name: str, default: str) -> int:
    raw = _setting(name, default)
    try:
        return int(raw)
    except ValueError:
        raise OcConfigError(f"{name} must be a port number, got {raw!r}")


def oc_config() -> OcConfig:
    """Typed accessors for the orchestration-center package's variables."""
    load_env()
    base_url = _setting("ORCHESTRATION_CENTER_URL")
    if not base_url:
        raise OcConfigError("ORCHESTRATION_CENTER_URL is not set")
    registry_base_url = _setting("REGISTRY_CENTER_URL")
    if not registry_base_url:
        raise OcConfigError("REGISTRY_CENTER_URL is not set")
    return OcConfig(
        base_url=base_url.rstrip("/"),
        # Reuses the pre-existing e2e/.env.template slot (same contract as
        # openan-installation's OC admin password); no duplicate variable.
        access_password=_setting("ORCH_ACCESS_PASSWORD"),
        registry_base_url=registry_base_url.rstrip("/"),
        registry_token=_setting("REGISTRY_ACCESS_TOKEN"),
        registry_verify_tls=_flag("REGISTRY_VERIFY_TLS", "false"),
        registry_ca_cert=_setting("REGISTRY_CA_CERT"),
        # Host ingest credential (center runs OPENAN_EXECUTION_HOSTS); the
        # account-token identity path is the fallback when unset.
        execution_token=_setting("OPENAN_EXECUTION_TOKEN"),
        execution_source=_setting("OPENAN_EXECUTION_SOURCE"),
        # Static external token, only for centers running external.auth.mode=bearer.
        psop_access_token=_setting("OPENAN_PSOP_ACCESS_TOKEN"),
        # Shared HMAC key for the signed center dispatch (center AND host driver).
        dispatch_key=_setting("OPENAN_CENTER_DISPATCH_KEY"),
        # Driver subprocess runtime (interpreter + orchestration-center checkout).
        driver_python=_setting("OC_DRIVER_PYTHON"),
        oc_repo_path=_setting("OC_REPO_PATH"),
        # The center's solution-packages store directory (file-mode deployments).
        solution_packages_dir=_setting("OC_SOLUTION_PACKAGES_DIR"),
        # Deterministic model stub (fixtures/models-stub.yaml points here; the
        # center runs LLM_CONFIG_FILE=<that file> + LLM_CHAT_API_KEY=<key>).
        model_stub_port=_port("OC_MODEL_STUB_PORT", "18993"),
        llm_chat_api_key=_setting("LLM_CHAT_API_KEY"),
        # Role-pilot dispatch signature key (center AND host driver, >= 32 bytes).
        role_dispatch_key=_setting("ORCH_ROLE_DISPATCH_KEY"),
        # The deterministic role-pilot instance ports (must match
        # fixtures/role-registry-e2e.json on the standard deployment).
        technical_port_a=_port("OC_TECHNICAL_PORT_A", "18991"),
        technical_port_b=_port("OC_TECHNICAL_PORT_B", "18992"),
        # Per-source ingest credentials for the scoping case (the center runs
        # OPENAN_EXECUTION_HOSTS with one pinned entry per source).
        execution_token_a=_setting("OPENAN_EXECUTION_TOKEN_A"),
        execution_source_a=_setting("OPENAN_EXECUTION_SOURCE_A"),
        execution_token_b=_setting("OPENAN_EXECUTION_TOKEN_B"),
        execution_source_b=_setting("OPENAN_EXECUTION_SOURCE_B"),
    )

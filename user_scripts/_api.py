from __future__ import annotations

"""Shared HTTP client helpers for operator-facing CLI scripts.

Teaching note:
- These helpers intentionally keep the scripts HTTP-only.
- We load the same env files that Docker Compose uses for the app so operators do
  not need to manually copy API keys between shells.
- CLI flags still win over env-file values because explicit user intent should be
  stronger than ambient configuration.
"""

import json
import os
from pathlib import Path
from typing import Any

import requests

try:
    from dotenv import load_dotenv
except Exception:  # pragma: no cover - dependency exists in repo requirements
    load_dotenv = None


REPO_ROOT = Path(__file__).resolve().parents[1]
ENV_FILE_MAP = {
    "local": REPO_ROOT / "docker" / "app.env.local",
    "prod": REPO_ROOT / "docker" / "app.env",
    "test": REPO_ROOT / "docker" / "app.env.test",
}
DEFAULT_API_URLS = {
    "local": "http://127.0.0.1:8787",
    "prod": "http://127.0.0.1:8000",
    "test": "http://127.0.0.1:8000",
}


def _normalize_base_url(raw: str) -> str:
    return raw.rstrip("/")


def _load_env_file_fallback(path: Path) -> None:
    """Minimal dotenv loader for operator scripts.

    Teaching note:
    - The server may not have `python-dotenv` installed even though the repo
      declares it in `requirements.txt`.
    - These docker env files are simple `KEY=value` pairs, so a tiny fallback
      loader keeps the CLI usable without adding an operational dependency.
    - Existing process env vars still win; we do not overwrite them.
    """
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            continue
        if value and len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        os.environ.setdefault(key, value)


def resolve_env_file(app_env: str | None, env_file: str | None) -> Path:
    if env_file:
        path = Path(env_file)
        if not path.is_absolute():
            path = REPO_ROOT / env_file
        return path
    key = (app_env or "local").strip().lower()
    try:
        return ENV_FILE_MAP[key]
    except KeyError as exc:
        allowed = ", ".join(sorted(ENV_FILE_MAP))
        raise SystemExit(f"Unknown app env '{app_env}'. Use one of: {allowed}") from exc


def load_runtime_config(*, app_env: str | None, env_file: str | None, api_url: str | None, api_key: str | None) -> dict[str, Any]:
    """Resolve API config from explicit args, then env file, then process env.

    Resolution order:
    1. explicit CLI args
    2. selected docker env file
    3. existing process env
    4. built-in default API URL for the chosen app env
    """
    chosen_env = (app_env or "local").strip().lower()
    chosen_file = resolve_env_file(chosen_env, env_file)

    if not chosen_file.exists():
        raise SystemExit(f"Env file not found: {chosen_file}")
    if load_dotenv is not None:
        # Do not override shell-exported values. This keeps manual overrides simple.
        load_dotenv(chosen_file, override=False)
    else:
        _load_env_file_fallback(chosen_file)

    resolved_url = (api_url or os.getenv("API_URL") or DEFAULT_API_URLS.get(chosen_env) or "").strip()
    resolved_key = (api_key or os.getenv("API_KEY") or "").strip()

    if not resolved_url:
        raise SystemExit(
            "API URL is not configured. Pass --api-url or export API_URL."
        )
    if not resolved_key:
        raise SystemExit(
            f"API key is not configured. Checked CLI args, process env, and {chosen_file}."
        )

    return {
        "app_env": chosen_env,
        "env_file": chosen_file,
        "api_url": _normalize_base_url(resolved_url),
        "api_key": resolved_key,
    }


class ApiClient:
    def __init__(self, *, api_url: str, api_key: str, timeout_seconds: int = 60):
        self.api_url = _normalize_base_url(api_url)
        self.timeout_seconds = timeout_seconds
        self.session = requests.Session()
        self.session.headers.update(
            {
                "X-API-Key": api_key,
                "Accept": "application/json",
            }
        )

    def request(self, method: str, path: str, *, params: dict[str, Any] | None = None, json_body: dict[str, Any] | None = None) -> Any:
        url = f"{self.api_url}{path}"
        response = self.session.request(
            method=method,
            url=url,
            params=params,
            json=json_body,
            timeout=self.timeout_seconds,
        )
        if response.status_code >= 400:
            detail = response.text.strip()
            raise SystemExit(f"API request failed: {response.status_code} {response.reason}\nURL: {url}\nResponse: {detail}")
        if not response.content:
            return None
        ctype = response.headers.get("content-type", "")
        if "application/json" in ctype:
            return response.json()
        return response.text


def build_client(*, app_env: str | None, env_file: str | None, api_url: str | None, api_key: str | None, timeout_seconds: int = 60) -> tuple[ApiClient, dict[str, Any]]:
    cfg = load_runtime_config(app_env=app_env, env_file=env_file, api_url=api_url, api_key=api_key)
    return ApiClient(api_url=cfg["api_url"], api_key=cfg["api_key"], timeout_seconds=timeout_seconds), cfg


def dump_json(data: Any) -> None:
    print(json.dumps(data, indent=2, sort_keys=True, default=str))


def add_common_connection_args(parser) -> None:
    parser.add_argument(
        "--env",
        choices=sorted(ENV_FILE_MAP),
        default="local",
        help="Which docker env profile to read for API credentials (default: local)",
    )
    parser.add_argument(
        "--env-file",
        help="Explicit env file path. Overrides --env. Useful for non-standard deployments.",
    )
    parser.add_argument(
        "--api-url",
        help="Base URL of the running app. Overrides API_URL and the env-based default.",
    )
    parser.add_argument(
        "--api-key",
        help="Explicit API key override. Normally this is loaded from the selected env file.",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=60,
        help="HTTP timeout in seconds (default: 60)",
    )


def print_runtime_hint(cfg: dict[str, Any]) -> None:
    print(
        f"Using env={cfg['app_env']} env_file={cfg['env_file']} api_url={cfg['api_url']}",
        flush=True,
    )

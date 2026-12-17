"""Load startup settings and the explicitly selected production server."""

from __future__ import annotations

from dataclasses import dataclass, replace
import os
from pathlib import Path
import shlex
import tomllib
from urllib.parse import urlsplit, urlunsplit


DEFAULT_CONFIG_PATH = Path("config.toml")
EXAMPLE_CONFIG_PATH = Path(__file__).resolve().parents[1] / "config.example.toml"
SANDBOX_ENV_KEYS = {
    "APP_ENV",
    "FHIR_BASE_URL",
    "EPIC_CLIENT_ID",
    "OAUTH_REDIRECT_URI",
    "OAUTH_CLIENT_TYPE",
    "SMART_SCOPE_VERSION",
    "APP_TLS_CERTFILE",
    "APP_TLS_KEYFILE",
}
SANDBOX_BASE_URL = "https://fhir.epic.com/interconnect-fhir-oauth/api/FHIR/R4"
MOCK_BASE_URL = "http://mock.fhir.local/r4"
PRODUCTION_BASE_URL = "https://epicproxy.et0965.epichosted.com/FHIRProxy/api/FHIR/R4"
PRODUCTION_REDIRECT_URI = "https://127.0.0.1:8765/oauth/callback"
PRODUCTION_DISABLED = "Production startup is disabled. Select Production Server in the viewer."
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


@dataclass(frozen=True)
class ServerConfig:
    fhir_base_url: str
    client_id: str
    redirect_uri: str
    smart_scope_version: str


@dataclass(frozen=True)
class AppConfig:
    mode: str
    listen_host: str
    listen_port: int
    max_pages: int
    max_records: int
    request_timeout_seconds: float
    mock: ServerConfig
    sandbox: ServerConfig
    production: ServerConfig
    tls_certfile: Path | None = None
    tls_keyfile: Path | None = None
    sandbox_client_type: str = "public"

    @property
    def active(self) -> ServerConfig:
        if self.mode == "mock":
            return self.mock
        if self.mode == "sandbox":
            return self.sandbox
        if self.mode == "production":
            return self.production
        raise ValueError(PRODUCTION_DISABLED)

    @property
    def is_mock(self) -> bool:
        return self.mode == "mock"

    @property
    def local_origin(self) -> str:
        redirect = urlsplit(self.active.redirect_uri)
        return urlunsplit((redirect.scheme, redirect.netloc, "", "", ""))

    def validate_redirect(self, redirect_uri: str) -> None:
        redirect = urlsplit(redirect_uri)
        redirect_port = redirect.port
        if redirect_port is None:
            redirect_port = {"http": 80, "https": 443}.get(redirect.scheme)
        if (redirect.hostname not in LOOPBACK_HOSTS or redirect.scheme not in {"http", "https"}
                or redirect_port != self.listen_port or redirect.path != "/oauth/callback"
                or redirect.query or redirect.fragment or redirect.username is not None):
            raise ValueError("OAuth redirect_uri must use a loopback HTTP or HTTPS address and match app.listen_port.")
        if redirect.hostname != "localhost" and self.listen_host not in {"localhost", redirect.hostname}:
            raise ValueError("OAuth redirect_uri and app.listen_host must use the same loopback interface.")
        if redirect.scheme == "https":
            for setting, path in (("tls_certfile", self.tls_certfile), ("tls_keyfile", self.tls_keyfile)):
                if path is None or not path.is_file():
                    raise ValueError(f"HTTPS loopback requires a valid app.{setting} path.")

    def validate_sandbox(self) -> None:
        if self.sandbox.client_id.startswith("REPLACE_") or not self.sandbox.client_id.strip():
            raise ValueError("Set EPIC_CLIENT_ID in .env.sandbox or [sandbox].client_id in config.toml before using sandbox mode.")
        if self.sandbox_client_type not in {"public", "non-confidential", "nonconfidential"}:
            raise ValueError("This app supports only a public/non-confidential OAuth client; set OAUTH_CLIENT_TYPE=public.")
        if self.sandbox.fhir_base_url != SANDBOX_BASE_URL:
            raise ValueError("Epic Sandbox requires Epic's public R4 sandbox base URL.")
        self.validate_redirect(self.sandbox.redirect_uri)


def _server(values: dict[str, object], name: str) -> ServerConfig:
    try:
        base = str(values["fhir_base_url"]).rstrip("/")
        client_id = str(values["client_id"])
        redirect_uri = str(values["redirect_uri"])
        scope_version = str(values.get("smart_scope_version", "2"))
    except KeyError as exc:
        raise ValueError(f"Missing [{name}] configuration value: {exc.args[0]}") from exc

    parsed_base = urlsplit(base)
    placeholder_production = name == "production" and base.startswith("REPLACE_")
    if not placeholder_production and (not parsed_base.scheme or not parsed_base.hostname or parsed_base.query or parsed_base.fragment):
        raise ValueError(f"[{name}].fhir_base_url must be an absolute URL without query or fragment.")
    if scope_version not in {"1", "2"}:
        raise ValueError(f"[{name}].smart_scope_version must be '1' or '2'.")
    if not client_id.strip():
        raise ValueError(f"[{name}].client_id cannot be empty.")
    return ServerConfig(base, client_id, redirect_uri, scope_version)


def _read_environment(path: Path) -> dict[str, str]:
    """Parse supported settings without evaluating shell syntax or merging sources."""
    values: dict[str, str] = {}
    if path.exists():
        with path.open(encoding="utf-8") as handle:
            for line_number, line in enumerate(handle, start=1):
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("export "):
                    line = line[len("export "):].lstrip()
                key, separator, raw_value = line.partition("=")
                if not separator:
                    continue
                key = key.strip()
                if key not in SANDBOX_ENV_KEYS:
                    continue
                try:
                    parts = shlex.split(raw_value.strip(), comments=True, posix=True)
                except ValueError as exc:
                    raise ValueError(f"Invalid quoting in the settings file on line {line_number}.") from exc
                if len(parts) > 1:
                    raise ValueError(
                        f"Use quotes around values containing spaces in the settings file on line {line_number}."
                    )
                values[key] = parts[0] if parts else ""

    return values


def _sandbox_environment(path: Path) -> dict[str, str]:
    values = _read_environment(path)
    # Shell overrides apply only to the sandbox.
    for key in SANDBOX_ENV_KEYS:
        if key in os.environ:
            values[key] = os.environ[key]
    return values


def load_production_config(config: AppConfig) -> AppConfig:
    """Use only the personal registration and the already running HTTPS listener."""
    if config.local_origin + "/oauth/callback" != PRODUCTION_REDIRECT_URI:
        raise ValueError("Start the viewer with the HTTPS callback at 127.0.0.1:8765 before selecting Production Server.")
    config.validate_redirect(PRODUCTION_REDIRECT_URI)
    path = Path.home() / ".config" / ".env.washu-fhir"
    if not path.is_file():
        raise ValueError("Missing production settings. Check the file location in app/config.py.")
    values = _read_environment(path)
    if values.get("APP_ENV") != "production" or values.get("OAUTH_CLIENT_TYPE") != "public":
        raise ValueError("The production server requires APP_ENV=production and OAUTH_CLIENT_TYPE=public.")
    if values.get("FHIR_BASE_URL", "").rstrip("/") != PRODUCTION_BASE_URL:
        raise ValueError("The production FHIR base must match the configured production R4 endpoint.")
    if values.get("OAUTH_REDIRECT_URI") != PRODUCTION_REDIRECT_URI:
        raise ValueError("The production callback must match the registered HTTPS loopback URI.")
    client_id = values.get("EPIC_CLIENT_ID", "")
    if (not client_id or client_id.startswith(("REPLACE_", "YOUR_")) or any(c.isspace() for c in client_id)
            or client_id in {config.sandbox.client_id, config.mock.client_id}):
        raise ValueError("Set a distinct EPIC_CLIENT_ID for the production server.")
    if values.get("SMART_SCOPE_VERSION", "2") != "2":
        raise ValueError("The production server requires SMART_SCOPE_VERSION=2 for this registration.")
    server = ServerConfig(PRODUCTION_BASE_URL, client_id, PRODUCTION_REDIRECT_URI, "2")
    return replace(config, mode="production", production=server)


def load_config(path: Path | str | None = None) -> AppConfig:
    """Load TOML configuration and optional sandbox-only environment overrides."""
    config_path = Path(path) if path else DEFAULT_CONFIG_PATH
    if config_path.exists():
        with config_path.open("rb") as handle:
            raw = tomllib.load(handle)
    else:
        with EXAMPLE_CONFIG_PATH.open("rb") as handle:
            raw = tomllib.load(handle)

    sandbox_env = _sandbox_environment(config_path.parent / ".env.sandbox")
    app = dict(raw.get("app", {}))
    sandbox_values = dict(raw.get("sandbox", {}))
    if "APP_ENV" in sandbox_env:
        app["mode"] = sandbox_env["APP_ENV"]
    for env_key, config_key in (
        ("FHIR_BASE_URL", "fhir_base_url"),
        ("EPIC_CLIENT_ID", "client_id"),
        ("OAUTH_REDIRECT_URI", "redirect_uri"),
        ("SMART_SCOPE_VERSION", "smart_scope_version"),
    ):
        if env_key in sandbox_env:
            sandbox_values[config_key] = sandbox_env[env_key]

    mode = str(app.get("mode", "auto")).lower()
    if mode not in {"auto", "mock", "sandbox", "production"}:
        raise ValueError("app.mode must be 'auto', 'mock', 'sandbox', or 'production'.")
    host = str(app.get("listen_host", "127.0.0.1"))
    if host not in LOOPBACK_HOSTS:
        raise ValueError("The app may listen only on loopback (127.0.0.1, localhost, or ::1).")
    port = int(app.get("listen_port", 8765))
    if not 1 <= port <= 65535:
        raise ValueError("app.listen_port must be between 1 and 65535.")

    mock = _server(raw.get("mock", {}), "mock")
    sandbox = _server(sandbox_values, "sandbox")
    production = _server(raw.get("production", {}), "production")
    if mode == "production":
        raise ValueError(PRODUCTION_DISABLED)
    if mode == "auto":
        mode = "mock" if sandbox.client_id.startswith("REPLACE_") else "sandbox"
    client_type = sandbox_env.get("OAUTH_CLIENT_TYPE", "public").strip().lower().replace("_", "-")

    tls_files: list[Path | None] = []
    for setting in ("tls_certfile", "tls_keyfile"):
        raw_path = str(sandbox_env.get(f"APP_{setting.upper()}", app.get(setting, "")))
        path = config_path.parent / Path(raw_path).expanduser() if raw_path else None
        tls_files.append(path)

    config = AppConfig(
        mode=mode,
        listen_host=host,
        listen_port=port,
        max_pages=max(1, min(int(app.get("max_pages", 20)), 100)),
        max_records=max(1, min(int(app.get("max_records", 2000)), 10000)),
        request_timeout_seconds=max(1.0, min(float(app.get("request_timeout_seconds", 15)), 60.0)),
        mock=mock,
        sandbox=sandbox,
        production=production,
        tls_certfile=tls_files[0],
        tls_keyfile=tls_files[1],
        sandbox_client_type=client_type,
    )
    if config.is_mock:
        config.validate_redirect(config.mock.redirect_uri)
    else:
        config.validate_sandbox()
    return config

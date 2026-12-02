"""Application settings loaded from environment variables (prefix ``CPM_``)."""

import os
import sys
from functools import lru_cache
from pathlib import Path
from typing import Annotated

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# The page the app opens on: the account library, not Profiles at the bare
# address. The web UI leads a sign-in to the same page (web/src/lib/pages.ts).
FIRST_PAGE = "/account-library/"


class Settings(BaseSettings):
    """Runtime configuration. Values come from the environment or a ``.env`` file."""

    model_config = SettingsConfigDict(env_prefix="CPM_", env_file=".env", extra="ignore")

    host: str = "127.0.0.1"
    port: int = 8000
    cors_origins: Annotated[list[str], NoDecode] = ["http://localhost:3000"]
    api_key: str | None = None
    db_path: str = "data/profiles.db"
    secret_key: str | None = None
    webui_dir: str | None = None
    # Lifetime of a login session. Sessions are stored server-side, so shortening
    # this takes effect for existing sessions on their next request.
    session_ttl_hours: int = 168
    # Optional server-managed administrator. When both are set, startup keeps that
    # account's password and role in step with this configuration, so a forgotten
    # password is recovered by editing the deployment's environment and restarting
    # — the credential lives with the server, not with a browser profile. Leave
    # both unset to manage accounts only with `camoufox-pm user`.
    admin_username: str | None = None
    admin_password: str | None = None
    # Force the Secure flag on the session cookie. The flag is set automatically
    # when the request itself arrived over HTTPS, but behind a TLS-terminating
    # proxy the app sees plain HTTP — set this there.
    secure_cookies: bool = False
    # How long a profile lease survives without a heartbeat, in seconds. The
    # heartbeat renews every 30s while a browser is open, so this is really the
    # window in which an instance that died without releasing anything keeps
    # its profiles locked to the rest of the fleet.
    lease_ttl: int = 120
    # How the browser and the proxy check reach a profile's proxy: "system"
    # follows this computer's proxy settings, "direct" never uses one, and a
    # URL (http://host:port, socks5://host:port) names one explicitly.
    # The variable must not end in "_PROXY": urllib treats every such variable
    # as a proxy definition and then stops consulting the operating system.
    front_proxy_mode: str = "system"
    # The page a browser opened by hand shows first. Empty opens nothing.
    start_url: str = "https://claude.ai"
    # The one switch for everything this program does inside a profile's browser
    # on its own. Off, which is the default, a browser is opened and left to the
    # person. On, today: on the start page, the profile's email address is
    # entered in the sign-in form and its SSO button is pressed. Automation added
    # later belongs behind this switch too, so that off always means "nothing is
    # done in my browsers for me".
    # Left unset here, the switch is the one on the Settings screen, which is
    # saved in the database. Set here, either way, it overrides that one. Ask
    # core.app_settings.automation_enabled rather than reading this field.
    automation_enabled: bool = False
    # The most disk a profile's browser may use for cached pages, in megabytes.
    # The browser's own default grows with free disk space, up to a gigabyte per
    # profile, which is what fills the disk on an installation with hundreds of
    # them. Zero leaves the browser's default in place.
    browser_cache_mb: int = Field(default=50, ge=0)

    @field_validator("lease_ttl")
    @classmethod
    def _lease_ttl_outlives_the_heartbeat(cls, value: int) -> int:
        # Two heartbeat intervals. At or below one, a lease expires while the
        # instance holding it is still renewing: the browser keeps running and
        # another instance is free to open the same profile, which is the exact
        # failure the lease exists to prevent. Zero or negative would disable
        # mutual exclusion outright, and silently.
        if value < 60:
            raise ValueError(
                "CPM_LEASE_TTL must be at least 60 seconds (the heartbeat renews every 30s)"
            )
        return value

    @model_validator(mode="after")
    def _configured_admin_is_all_or_nothing(self):
        if (self.admin_username is None) != (self.admin_password is None):
            raise ValueError("CPM_ADMIN_USERNAME and CPM_ADMIN_PASSWORD must be set together")
        if self.admin_username is not None:
            self.admin_username = self.admin_username.strip()
            if not self.admin_username:
                raise ValueError("CPM_ADMIN_USERNAME must not be empty")
        if self.admin_password is not None and len(self.admin_password) < 8:
            raise ValueError("CPM_ADMIN_PASSWORD must be at least 8 characters")
        return self

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_csv(cls, value: object) -> object:
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value


@lru_cache
def get_settings() -> Settings:
    """Return a cached ``Settings`` instance."""
    return Settings()


def desktop_data_dir() -> Path:
    """A stable, writable location; never relative to the app bundle or cwd."""
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Camoufox Profile Manager"
    if sys.platform == "win32":
        return (
            Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
            / "Camoufox Profile Manager"
        )
    return (
        Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local" / "share")))
        / "camoufox-profile-manager"
    )


def bootstrap_desktop() -> None:
    """Configure packaged desktop defaults without changing CLI installations.

    Explicit environment/.env configuration wins. Keep the generated key beside
    the database across upgrades; never generate a replacement for a lost key
    on an existing database.
    """
    from cryptography.fernet import Fernet

    configured = Settings()
    if "db_path" not in configured.model_fields_set:
        os.environ["CPM_DB_PATH"] = str(desktop_data_dir() / "profiles.db")
    get_settings.cache_clear()
    settings = get_settings()
    data_dir = Path(settings.db_path).expanduser().resolve().parent
    data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not settings.secret_key:
        key_path = data_dir / "secret.key"
        if not key_path.exists() and not Path(settings.db_path).exists():
            try:
                fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                pass
            else:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(Fernet.generate_key())
        if key_path.exists():
            key = key_path.read_text().strip()
            Fernet(key.encode())  # Fail clearly instead of starting with a broken key.
            os.environ["CPM_SECRET_KEY"] = key
    get_settings.cache_clear()
    from .core.bundled_browser import configure_browser_cache, provision_bundled_browser

    configure_browser_cache()
    provision_bundled_browser()

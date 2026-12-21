"""Engine configuration files the screens edit: secrets.ini, domains.txt, preferences.

The engine keeps its settings in ``<engine root>/config``. This module reads and
writes them without reimplementing the engine: secrets are merged section by
section (unknown keys and sections are kept), and card/member-proxy management
goes through the engine's own HTTP API instead.
"""

from __future__ import annotations

import configparser
import re
from pathlib import Path

from camoufox_pm.automation.engine import engine

SECRET_SECTIONS = {
    "nocaptcha": ["user_token"],
    "mailbox": ["url", "bind"],
    "proxy_subdomain": ["url", "token"],
    # Key names are the ones the engine's team_billing / console_credits scripts read.
    "team_billing": ["name", "country", "address_line1", "address_line2", "city", "state", "postal_code",
                     "card_number", "card_exp", "card_cvc"],
    "console_billing": ["card_number", "card_exp", "card_cvc"],
}
SECRET_MASK = re.compile(r"(token|password|secret|key|cvc)", re.I)


def config_dir() -> Path:
    path = engine.root / "config"
    path.mkdir(parents=True, exist_ok=True)
    return path


def secrets_path() -> Path:
    return config_dir() / "secrets.ini"


def ensure_defaults() -> None:
    """Point the engine at this suite's mailbox unless it already has its own.

    The vendored panel defaults to its old mailbox endpoint; a fresh install
    should read codes from the Worker this repository deploys.
    """
    sections = read_secrets()
    mailbox = sections.get("mailbox") or {}
    if mailbox.get("url"):
        return
    write_secrets(
        {
            "mailbox": {
                "url": "https://mailbox.lusizhao.app/api/v1/mailbox/{email}/latest",
            }
        }
    )


def read_secrets() -> dict[str, dict[str, str]]:
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str
    try:
        parser.read(secrets_path(), encoding="utf-8")
    except (configparser.Error, OSError):
        return {}
    return {section: dict(parser.items(section)) for section in parser.sections()}


def write_secrets(values: dict[str, dict[str, str]]) -> None:
    """Merge the given sections into secrets.ini; unknown keys stay untouched."""
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str
    try:
        parser.read(secrets_path(), encoding="utf-8")
    except (configparser.Error, OSError):
        parser = configparser.ConfigParser(interpolation=None)
        parser.optionxform = str
    for section, items in values.items():
        if not parser.has_section(section):
            parser.add_section(section)
        for key, value in items.items():
            if value is None:
                continue
            parser.set(section, key, str(value))
    path = secrets_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        parser.write(handle)
    try:
        path.chmod(0o600)
    except OSError:
        pass


def platform_sections() -> list[dict]:
    """``[platform.<name>]`` sections, with secrets masked for the screen."""
    out = []
    for section, items in read_secrets().items():
        if not section.startswith("platform."):
            continue
        name = section.split(".", 1)[1]
        masked = {}
        for key, value in items.items():
            if key in {"password", "token", "api_key", "secret"} and value:
                masked[key] = f"•••• {value[-4:]}" if len(value) > 4 else "••••"
            else:
                masked[key] = value
        out.append({"name": name, "section": section, "values": masked, "has_secret": bool(items.get("password") or items.get("token"))})
    return sorted(out, key=lambda item: item["name"])


def save_platform(name: str, values: dict[str, str]) -> None:
    section = name if name.startswith("platform.") else f"platform.{name}"
    write_secrets({section: values})


def delete_platform(name: str) -> None:
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str
    try:
        parser.read(secrets_path(), encoding="utf-8")
    except (configparser.Error, OSError):
        return
    section = name if name.startswith("platform.") else f"platform.{name}"
    if parser.has_section(section):
        parser.remove_section(section)
        with secrets_path().open("w", encoding="utf-8") as handle:
            parser.write(handle)


def read_domains() -> list[str]:
    path = config_dir() / "domains.txt"
    try:
        lines = path.read_text("utf-8").splitlines()
    except OSError:
        return []
    return [line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")]


def write_domains(text: str) -> list[str]:
    seen, out = set(), []
    for raw in re.split(r"[\s,]+", str(text or "")):
        value = raw.strip().rstrip(".").lower()
        if not value or value in seen or "." not in value:
            continue
        seen.add(value)
        out.append(value)
    path = config_dir() / "domains.txt"
    path.write_text("\n".join(out) + ("\n" if out else ""), "utf-8")
    return out


def engine_files() -> dict:
    """What the settings screen shows about the engine's own files."""
    return {
        "root": str(engine.root),
        "domains": len(read_domains()),
        "secrets": sorted(read_secrets().keys()),
        "platforms": platform_sections(),
    }

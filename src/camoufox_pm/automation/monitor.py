"""Platform account monitoring: samples, history and Telegram alerts.

The engine already polls every configured platform and attaches the result to
each identity (``platforms`` in ``/api/identities``): status level, 5h/7d usage
and money. This module turns that into a timeline, keeps it in the app's
database, and pushes level changes to Telegram when a bot is configured.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

import httpx

SCHEMA = """
CREATE TABLE IF NOT EXISTS platform_samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    email TEXT NOT NULL,
    platform TEXT NOT NULL,
    account_id TEXT NOT NULL,
    level TEXT NOT NULL DEFAULT '',
    label TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    five REAL,
    week REAL,
    money TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_platform_samples_email ON platform_samples(email, at DESC);
CREATE INDEX IF NOT EXISTS idx_platform_samples_at ON platform_samples(at DESC);
"""


def ensure_tables(connection) -> None:
    connection.executescript(SCHEMA)
    connection.commit()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def collect(identities: list[dict]) -> list[dict]:
    """One row per platform account, taken from the engine's identity view."""
    rows = []
    for item in identities:
        email = str(item.get("email") or item.get("name") or "")
        for status in item.get("platforms") or []:
            usage = status.get("usage") or {}
            five = ((usage.get("five") or {}).get("pct")) if isinstance(usage, dict) else None
            week = ((usage.get("week") or {}).get("pct")) if isinstance(usage, dict) else None
            rows.append(
                {
                    "email": email,
                    "platform": str(status.get("platform") or ""),
                    "account_id": str(status.get("account_id") or ""),
                    "level": str(status.get("level") or ""),
                    "label": str(status.get("label") or ""),
                    "detail": str(status.get("detail") or "")[:300],
                    "five": five,
                    "week": week,
                    "money": json.dumps(status.get("money") or [], ensure_ascii=False),
                    "archived": bool(status.get("archived")),
                    "can_relogin": bool(status.get("can_relogin")),
                    "tag": str(status.get("tag") or ""),
                }
            )
    return rows


def store(connection, rows: list[dict]) -> None:
    if not rows:
        return
    at = _now()
    with connection:
        connection.executemany(
            "INSERT INTO platform_samples(at, email, platform, account_id, level, label, detail, five, week, money) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            [
                (at, row["email"], row["platform"], row["account_id"], row["level"], row["label"],
                 row["detail"], row["five"], row["week"], row["money"])
                for row in rows
            ],
        )


def previous(connection, email: str, platform: str, account_id: str) -> dict | None:
    row = connection.execute(
        "SELECT * FROM platform_samples WHERE email=? AND platform=? AND account_id=? ORDER BY at DESC LIMIT 1",
        (email, platform, account_id),
    ).fetchone()
    return dict(row) if row else None


def history(connection, email: str, limit: int = 50) -> list[dict]:
    rows = connection.execute(
        "SELECT * FROM platform_samples WHERE email=? ORDER BY at DESC LIMIT ?", (email, limit)
    ).fetchall()
    return [dict(row) for row in rows]


def summary(connection, identities: list[dict]) -> dict:
    """Counts by level, plus the rows themselves for the table."""
    rows = collect(identities)
    counts: dict[str, int] = {}
    for row in rows:
        if row["archived"]:
            continue
        counts[row["level"] or "off"] = counts.get(row["level"] or "off", 0) + 1
    return {"counts": counts, "rows": rows, "checked_at": _now()}


def changes(connection, rows: list[dict]) -> list[dict]:
    """Accounts whose level got worse since the last sample (bad/off from ok/warn)."""
    out = []
    for row in rows:
        before = previous(connection, row["email"], row["platform"], row["account_id"])
        if not before:
            continue
        if before["level"] == row["level"]:
            continue
        rank = {"ok": 0, "warn": 1, "bad": 2, "off": 3}
        if rank.get(row["level"], 0) > rank.get(before["level"], 0):
            out.append({"row": row, "from": before["level"], "to": row["level"]})
    return out


def telegram_text(items: list[dict]) -> str:
    lines = ["赵露思上号系统 · 平台监控"]
    for item in items[:20]:
        row = item["row"]
        lines.append(f"· {row['email']} @ {row['platform']}: {item['from']} → {row['to']}  {row['label']} {row['detail']}"[:300])
    return "\n".join(lines)


async def send_telegram(token: str, chat_id: str, text: str) -> dict:
    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": text, "disable_web_page_preview": True},
        )
    payload: Any
    try:
        payload = response.json()
    except ValueError:
        payload = {"ok": False, "description": response.text[:200]}
    return payload

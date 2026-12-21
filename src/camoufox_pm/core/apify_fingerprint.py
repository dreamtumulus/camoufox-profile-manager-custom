"""Local Apify fingerprint-suite runner with a Camoufox-compatible result schema."""

import json
from pathlib import Path
from typing import Any

_GENERATOR = Path(__file__).resolve().parent.parent / "fingerprint_suite" / "generator.mjs"


def generate(conditions: dict[str, Any]) -> dict[str, Any]:
    from camoufox.browser_pin import load_pin
    from nodejs_wheel import node

    payload = dict(conditions)
    pin = load_pin()
    if pin is not None:
        payload.setdefault("minVersion", int(pin.version.split(".", 1)[0]))
    result = node(
        [str(_GENERATOR)],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        timeout=30,
        return_completed_process=True,
    )
    if result.returncode:
        message = result.stderr.strip() or "Apify fingerprint generation failed"
        raise RuntimeError(message)
    try:
        fingerprint = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError("Apify fingerprint generator returned invalid JSON") from exc
    if not isinstance(fingerprint, dict):
        raise RuntimeError("Apify fingerprint generator returned an invalid fingerprint")
    return fingerprint

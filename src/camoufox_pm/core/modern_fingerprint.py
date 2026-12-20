"""Modern real-device samples layered over Apify's browser-level fingerprint data."""

import copy
import json
import random
from functools import lru_cache, wraps
from pathlib import Path
from typing import Any

_POOL_PATH = Path(__file__).resolve().parent.parent / "modern_fingerprints.json"


@lru_cache(maxsize=1)
def _pool() -> tuple[dict[str, Any], ...]:
    return tuple(json.loads(_POOL_PATH.read_text(encoding="utf-8")))


# Native physical 100%-scale desktop panels. Fractional-scaled, browser-zoomed
# or portrait dimensions (e.g. 2176x1224, 2048x1152, 1707x960, 1536x864, 1080x1920)
# without matching devicePixelRatio are excluded so DPR=1 sessions stay coherent.
_NATIVE_DESKTOP_SCREENS = frozenset(
    {
        (1920, 1080),
        (2560, 1440),
        (3840, 2160),
        (3440, 1440),
        (2560, 1080),
        (1680, 1050),
        (1440, 900),
    }
)


def _screen_pair(entry: dict[str, Any]) -> tuple[int, int]:
    scr = entry.get("screen") or {}
    return (int(scr.get("width") or 0), int(scr.get("height") or 0))


def apply_modern_device(sample: dict[str, Any]) -> dict[str, Any]:
    requested_screen = sample.get("_requested_screen")
    if sample.get("os") != "Windows":
        if requested_screen is not None:
            cleaned = copy.deepcopy(sample)
            cleaned.pop("_requested_screen", None)
            return cleaned
        return sample
    target = (
        tuple(requested_screen)
        if isinstance(requested_screen, (tuple, list)) and len(requested_screen) == 2
        else (1920, 1080)
    )
    pool = _pool()
    candidates = [item for item in pool if _screen_pair(item) == target]
    if not candidates:
        candidates = [item for item in pool if _screen_pair(item) in _NATIVE_DESKTOP_SCREENS]
    modern = random.SystemRandom().choice(candidates or pool)
    result = copy.deepcopy(sample)
    result.pop("_requested_screen", None)
    for key in ("screen", "window", "gpu", "fonts"):
        result[key] = copy.deepcopy(modern[key])
    if _screen_pair(result) != target and target[0] > 0 and target[1] > 0:
        w, h = int(target[0]), int(target[1])
        avail_h = max(h - 48, 600)
        result["screen"].update(
            width=w, height=h, availWidth=w, availHeight=avail_h, availLeft=0, availTop=0
        )
        result["window"].update(outerWidth=w, outerHeight=avail_h, screenX=0, screenY=0)
    result["navigator"].update(modern["navigator"])
    result["_modern_config"] = copy.deepcopy(modern["config"])
    result["_modern_source"] = modern["source"]
    result["_modern_source_id"] = modern["source_id"]
    return result


def is_modern_renderer(renderer: Any) -> bool:
    return isinstance(renderer, str) and any(
        modern["gpu"]["renderer"] == renderer for modern in _pool()
    )


_original_webgl_for_gpu: Any = None


def install() -> None:
    global _original_webgl_for_gpu
    if _original_webgl_for_gpu is not None:
        return
    import camoufox.utils
    import camoufox.webgl

    _original_webgl_for_gpu = camoufox.utils.webgl_for_gpu

    @wraps(_original_webgl_for_gpu)
    def webgl_for_gpu(target_os, vendor, renderer, seed=None):
        if target_os == "win":
            for modern in _pool():
                if (vendor, renderer) == (
                    modern["gpu"]["vendor"],
                    modern["gpu"]["renderer"],
                ):
                    return copy.deepcopy(modern["config"])
        return _original_webgl_for_gpu(target_os, vendor, renderer, seed=seed)

    camoufox.utils.webgl_for_gpu = webgl_for_gpu
    camoufox.webgl.webgl_for_gpu = webgl_for_gpu

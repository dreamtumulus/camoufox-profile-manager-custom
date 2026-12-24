"""Generate Firefox device fingerprints with Camoucat's native Bayesian fpgen model."""

import asyncio
import json
import random
from typing import Any

from .models import BrowserSettings

_FPGEN_OS = {"windows": "Windows", "macos": "MacOS", "linux": "Linux"}
_FPGEN_TO_CAMOUFOX_OS = {value.lower(): key for key, value in _FPGEN_OS.items()}


def _parse_screen_pair(value: Any) -> tuple[int, int] | None:
    if not isinstance(value, str) or "x" not in value.lower():
        return None
    try:
        w, h = (int(part) for part in value.lower().split("x", 1))
    except ValueError:
        return None
    return (w, h) if w > 0 and h > 0 else None


def generate_fpgen_fingerprint(
    os_name: str | list[str] | tuple[str, ...] | None = None,
    screen: str | None = None,
) -> dict:
    """Draw one complete Firefox fingerprint natively through Camoucat's fpgen model."""
    from camoucore.fpgen_model import load_fpgen
    from camoufox.fingerprints import Screen, generate_fingerprint

    # Ensure the pinned model-2/2026 is verified before sampling.
    load_fpgen()
    requested_pair = _parse_screen_pair(screen)
    screen_constraint = (
        Screen(
            min_width=requested_pair[0],
            max_width=requested_pair[0],
            min_height=requested_pair[1],
            max_height=requested_pair[1],
        )
        if requested_pair is not None
        else None
    )
    os_arg: Any = None
    if isinstance(os_name, str) and os_name:
        os_arg = os_name.lower()
    elif os_name:
        os_arg = [str(name).lower() for name in os_name]
    return generate_fingerprint(os=os_arg, screen=screen_constraint)


def _integer(value: Any) -> int | None:
    return value if type(value) is int else None


_ALLOWED_WINDOWS_DPRS = frozenset({1.0, 1.25, 1.5})


def _is_rejected_renderer(renderer: Any) -> bool:
    if not isinstance(renderer, str) or not renderer:
        return False
    if renderer == "Mozilla":
        return True
    try:
        from camoufox.fingerprints import is_software_renderer

        return bool(is_software_renderer(renderer))
    except ImportError:
        return (
            "Basic Render Driver" in renderer or "llvmpipe" in renderer or "SwiftShader" in renderer
        )


def _is_clean_windows_screen(fingerprint: dict[str, Any], explicit_screen: Any) -> bool:
    """Reject scraped browser-zoom / fractional-rounding / oversized-4K artefacts on unconstrained Windows draws."""
    if explicit_screen is not None or fingerprint.get("os") != "Windows":
        return True
    screen = fingerprint.get("screen") or {}
    width, height = _integer(screen.get("width")), _integer(screen.get("height"))
    if not width or not height or width < height or width < 1280 or height < 720:
        return False
    dpr = (fingerprint.get("window") or {}).get("devicePixelRatio")
    if dpr is None:
        return True
    if isinstance(dpr, bool) or not isinstance(dpr, int | float):
        return False
    scale = float(dpr)
    if scale not in _ALLOWED_WINDOWS_DPRS:
        return False
    if scale != 1.0:
        phys_w = width * scale
        phys_h = height * scale
        if not phys_w.is_integer() or not phys_h.is_integer():
            return False
        if int(phys_w) > 2560 or int(phys_h) > 1600:
            return False
    return True


class FingerprintGenerator:
    """Generate realistic, Camoufox-friendly browser constraints with Apify."""

    def __init__(self) -> None:
        self._last_gpu: str | None = None
        self._samples: set[str] = set()
        self._draw_lock = asyncio.Lock()
        self.language_sets = {
            "us": ["en-US", "en"],
            "uk": ["en-GB", "en"],
            "russia": ["ru-RU", "ru", "en-US"],
            "germany": ["de-DE", "de", "en"],
            "france": ["fr-FR", "fr", "en"],
            "spain": ["es-ES", "es", "en"],
            "italy": ["it-IT", "it", "en"],
            "china": ["zh-CN", "zh", "en"],
            "japan": ["ja-JP", "ja", "en"],
        }
        self.locale_map = {
            "us": "en_US",
            "uk": "en_GB",
            "russia": "ru_RU",
            "germany": "de_DE",
            "france": "fr_FR",
            "spain": "es_ES",
            "italy": "it_IT",
            "china": "zh_CN",
            "japan": "ja_JP",
        }
        self.timezone_map = {
            "us": "America/New_York",
            "uk": "Europe/London",
            "russia": "Europe/Moscow",
            "germany": "Europe/Berlin",
            "france": "Europe/Paris",
            "spain": "Europe/Madrid",
            "italy": "Europe/Rome",
            "china": "Asia/Shanghai",
            "japan": "Asia/Tokyo",
        }
        self.coords_map = {
            "us": {"lat": 40.7128, "lon": -74.0060},
            "uk": {"lat": 51.5074, "lon": -0.1278},
            "russia": {"lat": 55.7558, "lon": 37.6176},
            "germany": {"lat": 52.5200, "lon": 13.4050},
            "france": {"lat": 48.8566, "lon": 2.3522},
            "spain": {"lat": 40.4168, "lon": -3.7038},
            "italy": {"lat": 41.9028, "lon": 12.4964},
            "china": {"lat": 31.2304, "lon": 121.4737},
            "japan": {"lat": 35.6762, "lon": 139.6503},
        }

    async def generate_fingerprint(
        self, constraints: dict[str, Any] | BrowserSettings | None = None
    ) -> BrowserSettings:
        """Draw a coherent fpgen sample and retain its user-editable constraints."""
        settings, _ = await self.generate_device(constraints)
        return settings

    async def generate_device(
        self,
        constraints: dict[str, Any] | BrowserSettings | None = None,
        *,
        avoid_gpu: str | None = None,
        any_gpu: bool = False,
    ) -> tuple[BrowserSettings, dict]:
        """Return a new device sample, rejecting a consecutive or current GPU repeat.

        With `any_gpu` the first draw is taken whatever its card, and is not
        remembered as the last one given: for a caller that keeps its machines
        apart by the whole sample. Nearly every macOS sample has the one card,
        so a different one cannot be asked for there time after time.
        """
        if isinstance(constraints, BrowserSettings):
            constraints = constraints.model_dump()

        requested = constraints or {}
        explicit_screen = requested.get("screen") or None if isinstance(constraints, dict) else None
        max_attempts = 24
        async with self._draw_lock:
            rejected_gpus = set() if any_gpu else {self._last_gpu, avoid_gpu} - {None}
            for attempt in range(max_attempts):
                fingerprint = await asyncio.to_thread(
                    generate_fpgen_fingerprint, requested.get("os"), explicit_screen
                )
                touch_points = _integer((fingerprint.get("navigator") or {}).get("maxTouchPoints"))
                if fingerprint.get("os") == "Windows" and touch_points:
                    if attempt + 1 == max_attempts:
                        raise ValueError(
                            "Could not generate a non-touch Windows fingerprint; retry"
                        )
                    continue
                if not _is_clean_windows_screen(fingerprint, explicit_screen):
                    if attempt + 1 == max_attempts:
                        raise ValueError("Could not generate a coherent Windows screen; retry")
                    continue
                gpu = (fingerprint.get("gpu") or {}).get("renderer")
                if _is_rejected_renderer(gpu):
                    if attempt + 1 == max_attempts:
                        raise ValueError("Could not generate a hardware GPU fingerprint; retry")
                    continue
                encoded = json.dumps(fingerprint, sort_keys=True, separators=(",", ":"))
                if encoded in self._samples:
                    if attempt + 1 == max_attempts:
                        raise ValueError("Could not generate a different fingerprint; retry")
                    continue
                if gpu and gpu in rejected_gpus:
                    if attempt + 1 == max_attempts:
                        raise ValueError("Could not generate a different GPU; retry")
                    continue
                if gpu and not any_gpu:
                    self._last_gpu = gpu
                self._samples.add(encoded)
                break
        navigator = fingerprint.get("navigator") or {}
        screen = fingerprint.get("screen") or {}
        window = fingerprint.get("window") or {}
        width, height = _integer(screen.get("width")), _integer(screen.get("height"))
        os_name = _FPGEN_TO_CAMOUFOX_OS.get(str(fingerprint.get("os", "")).lower())
        if os_name is None:
            os_name = requested.get("os") or "windows"

        resolved_screen = f"{width}x{height}" if width and height else "1920x1080"
        win_pair = _parse_screen_pair(resolved_screen) or (1920, 1080)
        drawn_win_w = _integer(window.get("outerWidth"))
        drawn_win_h = _integer(window.get("outerHeight"))
        req_win_w = _integer(requested.get("window_width"))
        req_win_h = _integer(requested.get("window_height"))
        if req_win_w and req_win_w > 0 and req_win_h and req_win_h > 0:
            final_win_w, final_win_h = req_win_w, req_win_h
        elif (
            drawn_win_w
            and drawn_win_h
            and 640 <= drawn_win_w <= win_pair[0]
            and 480 <= drawn_win_h <= win_pair[1]
        ):
            final_win_w, final_win_h = drawn_win_w, drawn_win_h
        else:
            final_win_w, final_win_h = win_pair[0], win_pair[1]

        settings = BrowserSettings(
            os=os_name,
            screen=resolved_screen,
            window_width=final_win_w,
            window_height=final_win_h,
            hardware_concurrency=_integer(navigator.get("hardwareConcurrency")),
            device_memory=_integer(navigator.get("deviceMemory")),
            max_touch_points=_integer(navigator.get("maxTouchPoints")) or 0,
            fingerprint_source="fpgen",
            stable_canvas=requested.get("stable_canvas", False),
        )
        region = requested.get("region")
        if region:
            settings.languages = self.language_sets.get(region, ["en-US", "en"])
            settings.locale = self.locale_map.get(region, "en_US")
            settings.timezone = self.timezone_map.get(region, "UTC")
            settings.geolocation = self._geolocation_for_region(region)
        return settings, fingerprint

    async def reset_fingerprint(self, profile_id: str) -> BrowserSettings:
        """Regenerate a fingerprint from scratch."""
        return await self.generate_fingerprint()

    async def rotate_fingerprint(self, current: BrowserSettings) -> BrowserSettings:
        """Rotate a fingerprint, keeping the same operating system."""
        return await self.generate_fingerprint({"os": current.os})

    def _geolocation_for_region(self, region: str) -> dict[str, float]:
        """Return approximate coordinates for a region with a small random offset."""
        base = self.coords_map.get(region, {"lat": 0.0, "lon": 0.0})
        return {
            "lat": base["lat"] + random.uniform(-0.5, 0.5),
            "lon": base["lon"] + random.uniform(-0.5, 0.5),
        }

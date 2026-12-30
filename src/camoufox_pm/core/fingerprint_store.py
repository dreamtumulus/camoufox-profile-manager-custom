"""Freeze a profile's fingerprint so it looks like the same machine every time.

Camoufox generates a fresh fingerprint on every launch. That is the right default
for a privacy tool, but it is the opposite of what a profile manager needs: an
account opened from a machine with 12 cores and an NVIDIA GPU should not come
back tomorrow with 32 cores and an AMD GPU.

So the first launch resolves the fingerprint once, and it is stored and replayed
from then on. Camoufox fills a config key only when it is absent (``set_into`` /
``merge_into``), so a stored value always wins over a freshly generated one.

Not everything is frozen. A profile's hardware is an identity and must never
drift; its geolocation, timezone and WebRTC address describe *where it is
connecting from* and must follow the proxy in use. Freezing those would pin a
Berlin timezone onto a profile that later moves to a Tokyo proxy — a mismatch
that is trivial to detect and worse than no spoofing at all.
"""

import hashlib
import json
import os
import re
from collections.abc import Iterator, Mapping
from collections.abc import Set as AbstractSet
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from typing import Any, Literal

from loguru import logger

from .renderer_probe import configure_renderer_probe

_AVOID_SIGNATURES: ContextVar[frozenset[str]] = ContextVar("_AVOID_SIGNATURES", default=frozenset())

_DESKTOP_OS_CODES = {
    "windows": "win",
    "macos": "mac",
    "linux": "lin",
}

_SOFTWARE_RENDERER_TOKENS = ("llvmpipe", "softpipe", "swiftshader", "software")
_FORBIDDEN_DRAFT_EXTENSIONS = frozenset(
    {
        "WEBGL_multi_draw",
        "WEBGL_clip_cull_distance",
        "WEBGL_compressed_texture_etc1",
    }
)


@contextmanager
def avoid_signatures(signatures: AbstractSet[str]) -> Iterator[None]:
    """Scope existing profile hardware signatures so resolve() avoids collisions."""
    token = _AVOID_SIGNATURES.set(frozenset(signatures))
    try:
        yield
    finally:
        _AVOID_SIGNATURES.reset(token)


# Prefixes whose values describe the machine. These are frozen for the life of
# the profile: navigator, screen/window geometry, GPU, and the noise seeds that
# drive canvas/audio/font rendering.
_FROZEN_PREFIXES = (
    "navigator.",
    "screen.",
    "window.",
    "webGl:",
    "webGl2:",
    "webGl.",
    "webGl2.",
    "cpu:",
    "media:",
    "input:",
    "canvas:",
    "audio:",
    "fonts",
    "mediaDevices:",
    "voices",
    "AudioContext:",
)

# Never frozen, even though they match a prefix above:
#  - navigator.language(s) follow the profile's configured languages.
#  - window.history.length is session state, not hardware; a real profile's
#    history grows, so let Camoufox keep varying it.
#  - addons are absolute paths on the machine that generated them.
_NEVER_FROZEN = frozenset(
    {
        "navigator.language",
        "navigator.languages",
        "window.history.length",
        "addons",
    }
)


# Values that describe the browser *build* rather than the machine it runs on.
# A real computer updates its browser while staying the same computer, so these
# are the only parts a version refresh replaces. Everything else in the pin —
# GPU, screen, cores, fonts, noise seeds — is the device and must survive.
#
# Only navigator.userAgent carries the version in Camoufox 152 (the HTTP
# User-Agent header is derived from it, so freezing one keeps both in step, and
# navigator.buildID is not emitted). buildID is listed for when it is.
_BROWSER_VERSION_KEYS = frozenset(
    {
        "navigator.userAgent",
        "navigator.buildID",
    }
)

_UA_VERSION = re.compile(r"rv:(\d+)")


def normalize_screen_origin(pin: dict[str, Any]) -> dict[str, Any]:
    """Pin the browser's existing zero defaults for a complete available rect.

    Camoufox's fpgen converter drops zero values, but each subsequent launch
    fills absent config keys from another generated fingerprint. An omitted
    availLeft can therefore become another monitor's nonzero origin. The native
    MaskConfig::GetRect defaults only left/top to zero when both available
    dimensions exist. Make those supported defaults explicit; do not infer any
    other missing properties or incomplete screen geometry.
    """
    normalized = dict(pin)
    dimensions = (pin.get("screen.availWidth"), pin.get("screen.availHeight"))
    if all(type(value) is int and 0 < value <= 4_294_967_295 for value in dimensions):
        normalized.setdefault("screen.availLeft", 0)
        normalized.setdefault("screen.availTop", 0)
    return normalized


def freeze(resolved: dict[str, Any]) -> dict[str, Any]:
    """Return the subset of a resolved Camoufox config that identifies the machine.

    Everything else — geolocation, timezone, locale, WebRTC, request headers —
    is left out so it keeps tracking the profile's settings and its proxy.
    """
    return normalize_screen_origin(
        {
            key: value
            for key, value in resolved.items()
            if key not in _NEVER_FROZEN and key.startswith(_FROZEN_PREFIXES)
        }
    )


# Tokens that name the machine rather than the platform. Firefox leaves every
# one of them out of navigator.appVersion.
_APP_VERSION_DROPPED = ("Win64", "x64", "Mobile", "Tablet")
_USER_AGENT_PLATFORM = re.compile(r"Mozilla/5\.0 \(([^)]*)\)")


def _app_version_from_user_agent(user_agent: str) -> str | None:
    """The appVersion Firefox reports for a browser sending this user agent.

    "5.0 (<OS tokens>)": the parenthesised part of the user agent without the
    architecture or the Gecko revision, with Windows collapsed to its family
    name. Derived from the user agent rather than from navigator.platform
    because a fifth of the bundled Linux presets carry a distro token —
    "X11; Ubuntu" — that a platform lookup flattens to "X11", which no real
    Firefox reports. Checked against 800 captured fingerprints: exact on every
    one, Android and Ubuntu included.
    """
    block = _USER_AGENT_PLATFORM.match(user_agent or "")
    if not block:
        return None
    kept = []
    for token in (part.strip() for part in block.group(1).split(";")):
        if (
            token.startswith("rv:")
            or token in _APP_VERSION_DROPPED
            or token.startswith("Linux ")
            or token.startswith("Intel Mac OS X")
        ):
            continue
        kept.append("Windows" if token.startswith("Windows") else token)
    return f"5.0 ({'; '.join(kept)})" if kept else None


def _fill_app_version(pin: dict[str, Any]) -> None:
    """Give a pin the appVersion its own user agent implies, if it has none.

    Camoufox's generated fingerprints carry one; the ones built from a device
    preset do not, and an absent value falls through to the *host's* — a Linux
    preset pinned on a macOS machine reported "5.0 (Macintosh)" beside platform
    "Linux x86_64", which any page can read in two properties. Worse for a pin:
    the value would follow whichever machine opened the profile, so the same
    profile would not be the same computer. Reported and fixed upstream in
    daijro/camoufox#753; filled here so profiles pinned before that lands are
    whole.
    """
    if "navigator.appVersion" in pin:
        return
    user_agent = pin.get("navigator.userAgent")
    if not isinstance(user_agent, str):
        return
    derived = _app_version_from_user_agent(user_agent)
    if derived:
        pin["navigator.appVersion"] = derived


def pin_signature(pin: Mapping[str, Any] | None) -> str | None:
    """Deterministic hardware-identity digest used to prevent duplicate draws."""
    if not pin or not isinstance(pin.get("navigator.userAgent"), str):
        return None
    voices_raw = pin.get("voices")
    speechd_raw = pin.get("voices:speechd")
    if isinstance(voices_raw, list):
        voice_names = [v.get("name", "") if isinstance(v, dict) else str(v) for v in voices_raw]
    elif isinstance(speechd_raw, dict):
        langs = [
            item[1] if isinstance(item, list) and len(item) > 1 else str(item)
            for item in (speechd_raw.get("languages") or [])
        ]
        variants = [str(v) for v in (speechd_raw.get("variants") or [])]
        voice_names = langs + variants
    elif isinstance(speechd_raw, list):
        voice_names = [v.get("name", "") if isinstance(v, dict) else str(v) for v in speechd_raw]
    else:
        voice_names = []
    payload = {
        "os": pinned_os(dict(pin)),
        "cores": pin.get("navigator.hardwareConcurrency"),
        "cpu": [pin.get("cpu:manufacturer"), pin.get("cpu:arch")],
        "screen": [
            pin.get("screen.width"),
            pin.get("screen.height"),
            pin.get("window.devicePixelRatio"),
            pin.get("screen.colorDepth"),
        ],
        "window": [pin.get("window.outerWidth"), pin.get("window.outerHeight")],
        "gpu": [pin.get("webGl:vendor"), pin.get("webGl:renderer")],
        "fonts": list(pin.get("fonts") or []),
        "voices": voice_names,
        "media": [
            pin.get("mediaDevices:webcamLabels"),
            pin.get("mediaDevices:microphoneLabels"),
            pin.get("mediaDevices:speakerLabels"),
        ],
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def validate_pin(
    pin: Mapping[str, Any] | None,
    *,
    target_os: str | None = None,
    explicit_keys: AbstractSet[str] = frozenset(),
    allow_nonzero_touch: bool = False,
    is_preset: bool = False,
    host_cores: int | None = None,
) -> list[str]:
    """Validate a candidate hardware pin against multi-layer anti-fraud invariants.

    Returns an empty list when the identity is self-consistent across Sift
    (``s-122.js``), Claude frontend / Datadog RUM, and Cloudflare JSD checks;
    otherwise returns human-readable defect codes so ``resolve()`` resamples.
    """
    if not pin:
        return ["empty_pin"]

    issues: list[str] = []
    pin_dict = dict(pin)
    detected_os = pinned_os(pin_dict)
    expected_os = target_os if target_os in _DESKTOP_OS_CODES else detected_os
    if detected_os is None:
        issues.append("missing_platform_os")
    elif target_os in _DESKTOP_OS_CODES and detected_os != target_os:
        issues.append(f"os_mismatch:{detected_os}!={target_os}")

    # 1. Camoucat whole-identity coherence (Apple Silicon cores, DPR, GPU/OS/CPU fit).
    os_code = _DESKTOP_OS_CODES.get(expected_os or "")
    if os_code:
        try:
            from camoucat import coherence

            for violation in coherence.validate(pin_dict, os_code):
                issues.append(f"coherence:{violation.rule}")
        except ImportError:  # pragma: no cover
            pass

    # 2. Modern Firefox release floor (Claude modern bundle gate checks Firefox >= 155).
    major = browser_major(pin_dict)
    if major is None or major < 155:
        issues.append(f"outdated_browser_major:{major}")

    # 3. appVersion / userAgent / platform alignment.
    app_ver = pin.get("navigator.appVersion")
    if not isinstance(app_ver, str) or not app_ver.startswith("5.0 ("):
        issues.append("missing_app_version")

    # 4. Desktop zero-touch invariant (prevents Sift tamperedOS_ & Claude Mac->iPad).
    if expected_os in _DESKTOP_OS_CODES and not allow_nonzero_touch:
        tp = pin.get("navigator.maxTouchPoints", 0)
        if type(tp) is not int or tp != 0:
            issues.append(f"desktop_nonzero_touch:{tp}")

    # 5. CPU core floor (>= 4 avoids 2009 device_year_class) & host parallelism cap.
    cores = pin.get("navigator.hardwareConcurrency")
    if type(cores) is not int or cores < 1:
        issues.append(f"invalid_cores:{cores}")
    elif not is_preset and "navigator.hardwareConcurrency" not in explicit_keys:
        detected_host_cores = host_cores if host_cores is not None else (os.cpu_count() or 16)
        core_cap = max(4, int(detected_host_cores))
        if cores < 4 or cores > core_cap:
            issues.append(f"cores_out_of_bounds:{cores} not in [4,{core_cap}]")

    # 6. Screen & 4-layer window geometry inequality (inner <= outer <= avail <= screen).
    sw, sh = pin.get("screen.width"), pin.get("screen.height")
    aw, ah = pin.get("screen.availWidth"), pin.get("screen.availHeight")
    ow, oh = pin.get("window.outerWidth"), pin.get("window.outerHeight")
    if not (type(sw) is int and type(sh) is int and sw > 0 and sh > 0):
        issues.append("missing_screen_dims")
    else:
        if not is_preset and "screen.width" not in explicit_keys and (sw < 1366 or sh < 768):
            issues.append(f"sub_modern_screen:{sw}x{sh}")
        if not (type(aw) is int and type(ah) is int and 0 < aw <= sw and 0 < ah <= sh):
            issues.append("tampered_avail_resolution")
        elif expected_os in ("windows", "macos") and not is_preset and ah == sh and aw == sw:
            issues.append("missing_desktop_taskbar_reserve")
        if ow is not None or oh is not None:
            max_w = aw if type(aw) is int else sw
            max_h = ah if type(ah) is int else sh
            if not (
                type(ow) is int and type(oh) is int and 600 <= ow <= max_w and 500 <= oh <= max_h
            ):
                issues.append(f"invalid_outer_window:{ow}x{oh}")
        iw, ih = pin.get("window.innerWidth"), pin.get("window.innerHeight")
        if iw is not None and type(ow) is int and (type(iw) is not int or not (0 < iw <= ow)):
            issues.append(f"invalid_inner_width:{iw}")
        if ih is not None and type(oh) is int and (type(ih) is not int or not (0 < ih < oh)):
            issues.append(f"invalid_inner_height:{ih}")

    # 7. Plausible DPR & colorDepth.
    dpr = pin.get("window.devicePixelRatio")
    if not (
        isinstance(dpr, (int, float)) and not isinstance(dpr, bool) and 1.0 <= float(dpr) <= 3.0
    ):
        issues.append(f"invalid_dpr:{dpr}")
    cd = pin.get("screen.colorDepth")
    if type(cd) is not int or cd not in (24, 30):
        issues.append(f"invalid_color_depth:{cd}")

    # 8. WebGL presence & release-Firefox extension hygiene (prevents fvch=None / software leak).
    vendor = pin.get("webGl:vendor")
    renderer = pin.get("webGl:renderer")
    if not (
        isinstance(vendor, str)
        and vendor.strip()
        and isinstance(renderer, str)
        and renderer.strip()
    ):
        issues.append("missing_webgl_identity")
    elif any(tok in renderer.lower() for tok in _SOFTWARE_RENDERER_TOKENS):
        issues.append(f"software_webgl_renderer:{renderer}")
    exts = pin.get("webGl:supportedExtensions")
    if not isinstance(exts, list) or not exts:
        issues.append("missing_webgl_extensions")
    elif _FORBIDDEN_DRAFT_EXTENSIONS.intersection(exts):
        issues.append("draft_webgl_extension_exposed")

    # 9. Fail-closed speech voices guard (blocks host OS voice leak).
    # Windows and macOS carry a synthesized OS voice list; Linux carries either a
    # voices list or a voices:speechd language/variant table alongside blockIfNotDefined.
    voices_val = pin.get("voices")
    speechd_val = pin.get("voices:speechd")
    if pin.get("voices:blockIfNotDefined") is not True:
        issues.append("unprotected_speech_voices")
    elif expected_os in ("windows", "macos"):
        if not (isinstance(voices_val, list) and len(voices_val) > 0):
            issues.append("unprotected_speech_voices")
    elif not (isinstance(voices_val, list) or isinstance(speechd_val, (dict, list))):
        issues.append("unprotected_speech_voices")

    # 10. Media devices & font list completeness.
    if pin.get("mediaDevices:enabled") is not True:
        issues.append("missing_media_devices")
    fonts = pin.get("fonts")
    if not isinstance(fonts, list) or len(fonts) < 10:
        issues.append("insufficient_fonts")

    return issues


def resolve(
    launch_options: dict[str, Any],
    preset: dict[str, Any] | None = None,
    *,
    existing_signatures: AbstractSet[str] | None = None,
    max_attempts: int = 24,
) -> dict[str, Any]:
    """Ask Camoucat to resolve and gatekeep a full fingerprint for these constraints.

    With a ``preset``, the fingerprint is built from a captured real device
    instead of being generated synthetically. Synthetic draws pass through
    :func:`validate_pin` and anti-collision signature deduplication, resampling
    automatically so incoherent or duplicate hardware never enters the store.
    """
    try:
        from camoucat.utils import launch_options as camoufox_launch_options
    except ImportError:  # pragma: no cover - exercised only without camoucat
        logger.warning("Camoucat is not installed; cannot pin a fingerprint")
        return {}

    # launch_options() resolves the fingerprint but knows nothing about the
    # Playwright-level arguments, so those are dropped first.
    base_constraints = {
        key: value
        for key, value in launch_options.items()
        if key
        not in (
            "user_data_dir",
            "persistent_context",
            "proxy",
            "stripe_checkout_domain",
            "proxy_auth",
        )
    }
    base_constraints["headless"] = True
    base_constraints["geoip"] = False

    caller_config = dict(base_constraints.get("config") or {})
    explicit_keys = frozenset(caller_config)
    explicit_touch = caller_config.get("navigator.maxTouchPoints")
    allow_nonzero_touch = type(explicit_touch) is int and explicit_touch > 0
    target_os_hint = (
        base_constraints.get("os") if isinstance(base_constraints.get("os"), str) else None
    )

    if target_os_hint in _DESKTOP_OS_CODES and "navigator.maxTouchPoints" not in caller_config:
        caller_config["navigator.maxTouchPoints"] = 0

    prefs = base_constraints.get("firefox_user_prefs") or {}
    if (
        "canvas_noise" not in base_constraints
        and prefs.get("privacy.baselineFingerprintingProtection") is not False
    ):
        base_constraints["canvas_noise"] = True

    if preset is not None:
        base_constraints["fingerprint_preset"] = preset
        cores = preset.get("navigator", {}).get("hardwareConcurrency")
        if isinstance(cores, int) and not isinstance(cores, bool) and cores > 0:
            caller_config.setdefault("navigator.hardwareConcurrency", cores)

    avoid = (
        frozenset(existing_signatures)
        if existing_signatures is not None
        else _AVOID_SIGNATURES.get()
    )
    attempts = 1 if preset is not None else max(1, int(max_attempts))

    configure_renderer_probe()
    last_candidate: dict[str, Any] = {}
    last_valid_candidate: dict[str, Any] = {}
    last_issues: list[str] = []

    for attempt in range(1, attempts + 1):
        attempt_constraints = dict(base_constraints)
        attempt_constraints["config"] = dict(caller_config)
        try:
            resolved = camoufox_launch_options(**attempt_constraints)
            chunks = sorted(
                (int(match[1]), value)
                for key, value in resolved["env"].items()
                if (match := re.fullmatch(r"CAMOU_CONFIG_([1-9][0-9]*)", key))
            )
            if [number for number, _ in chunks] != list(range(1, len(chunks) + 1)) or not chunks:
                raise ValueError("The resolved fingerprint configuration is incomplete")
            config = json.loads("".join(value for _, value in chunks))
        except Exception as exc:  # noqa: BLE001 - never block a launch over this
            logger.warning(f"Could not resolve a fingerprint to pin: {exc}")
            return {}

        frozen = freeze(config)
        _fill_app_version(frozen)
        if (
            target_os_hint in _DESKTOP_OS_CODES
            and not allow_nonzero_touch
            and "navigator.userAgent" in frozen
        ):
            frozen.setdefault("navigator.maxTouchPoints", 0)

        last_candidate = frozen
        if preset is not None:
            source = "preset"
            logger.info(f"Pinned a {source} fingerprint with {len(frozen)} properties")
            return frozen

        issues = validate_pin(
            frozen,
            target_os=target_os_hint,
            explicit_keys=explicit_keys,
            allow_nonzero_touch=allow_nonzero_touch,
            is_preset=False,
        )
        if issues:
            last_issues = issues
            logger.debug(f"Resampling candidate fingerprint ({attempt}/{attempts}): {issues}")
            continue

        last_valid_candidate = frozen
        sig = pin_signature(frozen)
        if avoid and sig and sig in avoid:
            logger.debug(f"Resampling colliding fingerprint signature ({attempt}/{attempts})")
            continue

        logger.info(
            f"Pinned a generated fingerprint with {len(frozen)} properties (attempt {attempt})"
        )
        return frozen

    chosen = last_valid_candidate or last_candidate
    if last_issues and not last_valid_candidate:
        logger.warning(
            f"Returning best-effort fingerprint after {attempts} attempts; remaining issues: {last_issues}"
        )
    return chosen


# --- Real device presets -----------------------------------------------------
#
# Camoufox ships fingerprints captured from actual machines. A generated
# fingerprint is internally consistent but is still an assembly of parts; a
# preset is a combination that genuinely exists in the wild.


def _browser_version() -> str:
    from camoucat.pkgman import installed_verstr

    from .browser_install import custom_browser_version, selected_browser

    path = selected_browser()
    return custom_browser_version(path) if path else installed_verstr()


def _catalogue_version() -> Any:
    """The Firefox version Camoufox should pick its preset catalogue for.

    Camoufox falls back to a much smaller, older catalogue when it is not told
    which version to use. That version normally comes from the installed browser
    — but the presets themselves ship inside the Python package, so the catalogue
    must not disappear just because the browser has not been fetched yet.
    """
    from camoucat.fingerprints import PRESETS_V150_MIN_FF

    try:
        return _browser_version()
    except Exception:  # noqa: BLE001 - the browser may not be installed yet
        return PRESETS_V150_MIN_FF


@lru_cache(maxsize=4)
def _presets_for(version: Any) -> dict[str, list[dict[str, Any]]]:
    """Load the bundled presets for a Firefox version, keyed by operating system."""
    try:
        from camoucat.fingerprints import load_presets

        data = load_presets(version)
    except Exception as exc:  # noqa: BLE001 - presets are optional
        logger.warning(f"Could not load fingerprint presets: {exc}")
        return {}
    if not data:
        return {}
    presets = data.get("presets", data)
    return {os_name: entries for os_name, entries in presets.items() if isinstance(entries, list)}


def _presets() -> dict[str, list[dict[str, Any]]]:
    """Return the preset catalogue for the browser currently installed.

    Keyed on the version rather than cached outright, so a user who runs
    `camoufox fetch` while the app is up gets the right catalogue without a
    restart, and the parse is still done only once per version.
    """
    try:
        return _presets_for(_catalogue_version())
    except ImportError as exc:  # pragma: no cover - exercised only without camoufox
        logger.warning(f"Could not load fingerprint presets: {exc}")
        return {}


# navigator.platform is the pin's own statement of which OS it is, independent of
# whatever the profile's settings currently say.
_PLATFORM_OS = {
    "Win32": "windows",
    "Win64": "windows",
    "MacIntel": "macos",
    "Linux x86_64": "linux",
    "Linux i686": "linux",
}


def pinned_os(fingerprint: dict[str, Any] | None) -> str | None:
    """The operating system a pinned fingerprint describes.

    Read from the pin rather than the profile's settings, which can disagree with
    it: someone may change the OS dropdown long after the machine was pinned.
    Resolving a new user agent from the settings in that case would put a macOS
    browser on Windows hardware.
    """
    if not fingerprint:
        return None
    platform = str(fingerprint.get("navigator.platform", ""))
    if platform in _PLATFORM_OS:
        return _PLATFORM_OS[platform]
    oscpu = str(fingerprint.get("navigator.oscpu", "")).lower()
    for needle, name in (("windows", "windows"), ("mac", "macos"), ("linux", "linux")):
        if needle in oscpu:
            return name
    return None


def browser_major(fingerprint: dict[str, Any] | None) -> int | None:
    """The Firefox major version a pinned fingerprint claims, from its user agent."""
    if not fingerprint:
        return None
    match = _UA_VERSION.search(str(fingerprint.get("navigator.userAgent", "")))
    return int(match.group(1)) if match else None


def installed_major() -> int | None:
    """The Firefox major version of the browser on disk."""
    try:
        match = re.match(r"(\d+)", _browser_version())
        return int(match.group(1)) if match else None
    except Exception:  # noqa: BLE001 - the browser may not be installed
        return None


def is_outdated(fingerprint: dict[str, Any] | None, installed: int | None = None) -> bool:
    """Whether a pin claims an older browser than the one now installed.

    A pinned fingerprint never ages on its own, so a profile kept for months
    keeps advertising the version it was created with. Real machines update, and
    a browser several releases behind is itself unusual enough to notice.

    ``installed`` lets a caller that already knows the version pass it in.
    Reading it costs a config file, and a profile list would otherwise pay for
    that once per profile per field.
    """
    pinned = browser_major(fingerprint)
    current = installed_major() if installed is None else installed
    return pinned is not None and current is not None and pinned < current


def refresh_browser_version(pinned: dict[str, Any], resolved: dict[str, Any]) -> dict[str, Any]:
    """Move a pin onto a newer browser without changing the machine.

    Takes the browser-version values from ``resolved`` and keeps everything else
    from ``pinned``, which is what a real device looks like after an update: same
    GPU, screen, cores, fonts and noise seeds; newer user agent.
    """
    updated = normalize_screen_origin(pinned)
    for key in _BROWSER_VERSION_KEYS:
        if key in resolved:
            updated[key] = resolved[key]
        else:
            # The new build no longer emits it; a stale value would be worse.
            updated.pop(key, None)
    return updated


def can_resolve() -> bool:
    """Whether a fingerprint can be resolved right now.

    Resolving asks Camoufox to build a full config, which needs the browser
    binary on disk — the presets themselves do not. So the catalogue can be
    listed before ``camoufox fetch`` has run, while pinning cannot.
    """
    try:
        return bool(_browser_version())
    except Exception:  # noqa: BLE001 - any failure means it is not usable
        return False


def describe_preset(preset: dict[str, Any]) -> dict[str, Any]:
    """Reduce a preset to the few values worth choosing between."""
    navigator = preset.get("navigator", {})
    screen = preset.get("screen", {})
    webgl = preset.get("webgl", {})
    width, height = screen.get("width"), screen.get("height")
    return {
        "screen": f"{width}x{height}" if width and height else None,
        "hardware_concurrency": navigator.get("hardwareConcurrency"),
        "gpu": webgl.get("unmaskedRenderer"),
        "vendor": webgl.get("unmaskedVendor"),
        "user_agent": navigator.get("userAgent"),
    }


def list_presets(os_name: str | None = None) -> list[dict[str, Any]]:
    """Return the available real device presets, newest catalogue first.

    Each entry carries an ``id`` of ``"<os>:<index>"``. The index is only a
    selector: once a profile is created the resolved fingerprint is pinned, so a
    later Camoufox update reshuffling the catalogue cannot move an existing
    profile onto different hardware.
    """
    catalogue = _presets()
    wanted = [os_name] if os_name else list(catalogue)
    entries = []
    for name in wanted:
        for index, preset in enumerate(catalogue.get(name, [])):
            entries.append({"id": f"{name}:{index}", "os": name, **describe_preset(preset)})
    return entries


def get_preset(preset_id: str) -> dict[str, Any] | None:
    """Look up one preset by the id from :func:`list_presets`."""
    os_name, _, index = preset_id.partition(":")
    entries = _presets().get(os_name, [])

    # Only a plain run of ASCII digits names a preset. int() is far more
    # permissive: it accepts a sign, surrounding whitespace, underscores as digit
    # separators and non-ASCII digits, so "windows:-1" indexed from the end and
    # "windows:1_0" resolved to index 10 — a different device than the id reads as.
    if not (index.isascii() and index.isdigit()):
        logger.warning(f"Unknown fingerprint preset {preset_id!r}")
        return None

    position = int(index)
    if position < len(entries):
        return entries[position]
    logger.warning(f"Unknown fingerprint preset {preset_id!r}")
    return None


def summarize(
    fingerprint: dict[str, Any] | None,
    settings_os: str | None = None,
    *,
    selected_major: int | None | Literal["managed"] = "managed",
) -> dict[str, Any] | None:
    """Describe a pinned fingerprint in the few values worth showing a user.

    The stored config is ~40 properties and tens of kilobytes; this is what the
    UI displays so someone can confirm the profile really has a fixed machine.

    ``settings_os`` is the profile's own OS setting, reported next to the OS the
    pin describes so the two can be seen to disagree. While a pin exists the
    setting has no effect on what a page sees, so a disagreement is silent
    otherwise.
    """
    if not fingerprint:
        return None

    width = fingerprint.get("screen.width")
    height = fingerprint.get("screen.height")
    fonts = fingerprint.get("fonts")
    installed = installed_major() if selected_major == "managed" else selected_major
    pinned = pinned_os(fingerprint)
    return {
        "user_agent": fingerprint.get("navigator.userAgent"),
        "platform": fingerprint.get("navigator.platform"),
        "hardware_concurrency": fingerprint.get("navigator.hardwareConcurrency"),
        "screen": f"{width}x{height}" if width and height else None,
        "gpu": fingerprint.get("webGl:renderer"),
        "font_count": len(fonts) if isinstance(fonts, list) else None,
        "property_count": len(fingerprint),
        # So the UI can offer an update without re-deriving this itself.
        "browser_major": browser_major(fingerprint),
        "installed_major": installed,
        "browser_outdated": installed is not None and is_outdated(fingerprint, installed),
        "pinned_os": pinned,
        "settings_os": settings_os,
        "os_mismatch": bool(pinned and settings_os and pinned != settings_os),
    }

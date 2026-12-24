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
import random
import re
import struct
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

from loguru import logger

from .renderer_probe import configure_renderer_probe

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


def _use_recorded_fpgen_gpu(constraints: dict[str, Any], sample: dict[str, Any]) -> None:
    """Keep a supported hardware fpgen GPU through Camoucat's own recorded-device resolver."""
    gpu = sample.get("gpu") or {}
    vendor, renderer = gpu.get("vendor"), gpu.get("renderer")
    target_os = {"windows": "win", "macos": "mac", "linux": "lin"}.get(
        str(sample.get("os", "")).lower()
    )
    if not vendor or not renderer or target_os is None:
        return
    from camoufox.webgl import firefox_gpus, is_software_renderer

    if (vendor, renderer) in firefox_gpus(target_os) and not is_software_renderer(renderer):
        constraints.setdefault("os", str(sample["os"]).lower())
        constraints.setdefault("webgl_config", (vendor, renderer))


def _read_sfnt_families(path: Path) -> set[str]:
    """Read OpenType/TrueType font family names (nameID 1 & 16) from headers only."""
    families: set[str] = set()
    try:
        with path.open("rb") as fh:
            head = fh.read(12)
            if len(head) < 12:
                return families
            offsets: list[int] = []
            if head[:4] == b"ttcf":
                _, _, num_fonts = struct.unpack(">4sII", head)
                count = min(num_fonts, 64)
                raw_offs = fh.read(count * 4)
                if len(raw_offs) == count * 4:
                    offsets.extend(struct.unpack(f">{count}I", raw_offs))
            else:
                offsets.append(0)

            for sfnt_off in offsets:
                fh.seek(sfnt_off)
                sfnt_head = fh.read(12)
                if len(sfnt_head) < 12:
                    continue
                _, num_tables = struct.unpack(">IH", sfnt_head[:6])
                table_dir = fh.read(min(num_tables, 128) * 16)
                name_off = name_len = 0
                for idx in range(0, len(table_dir) - 15, 16):
                    tag, _, t_off, t_len = struct.unpack_from(">4sIII", table_dir, idx)
                    if tag == b"name":
                        name_off, name_len = t_off, min(t_len, 262_144)
                        break
                if not name_off or name_len < 6:
                    continue
                fh.seek(name_off)
                name_buf = fh.read(name_len)
                if len(name_buf) < 6:
                    continue
                _, rec_count, str_off = struct.unpack_from(">HHH", name_buf, 0)
                rec_pos = 6
                for _ in range(min(rec_count, 512)):
                    if rec_pos + 12 > len(name_buf):
                        break
                    pid, eid, lid, nid, length, s_off = struct.unpack_from(
                        ">HHHHHH", name_buf, rec_pos
                    )
                    rec_pos += 12
                    if nid not in (1, 16) or str_off + s_off + length > len(name_buf):
                        continue
                    raw = name_buf[str_off + s_off : str_off + s_off + length]
                    if pid in (0, 3):
                        if pid == 3 and lid not in (0x0409, 0):
                            continue
                        text = raw.decode("utf-16-be", "ignore").strip("\x00").strip()
                    elif pid == 1 and eid == 0 and lid == 0:
                        text = raw.decode("mac_roman", "ignore").strip("\x00").strip()
                    else:
                        continue
                    if text:
                        families.add(text)
    except OSError:
        return families
    return families


@lru_cache(maxsize=1)
def _installed_windows_font_families() -> frozenset[str]:
    """Return font families physically installed in system/user Windows Fonts directories."""
    if sys.platform != "win32":
        return frozenset()
    dirs: list[Path] = []
    windir = os.environ.get("WINDIR") or r"C:\Windows"
    dirs.append(Path(windir) / "Fonts")
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        dirs.append(Path(local_app) / "Microsoft" / "Windows" / "Fonts")
    families: set[str] = set()
    for folder in dirs:
        if not folder.is_dir():
            continue
        try:
            entries = list(folder.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.suffix.lower() in {".ttf", ".otf", ".ttc"}:
                families.update(_read_sfnt_families(entry))
    return frozenset(families)


def _diversify_windows_native_fonts(
    frozen: dict[str, Any],
    seed_material: Any,
    installed_families: frozenset[str] | None = None,
    locale: str | None = None,
) -> None:
    """Add a seeded per-profile subset of optional font units genuinely installed on this Windows host.

    Camoucat's native Windows mode claims only the 125-font OS base so an uninstalled
    font is never advertised, which makes every Windows profile expose the exact same
    font list. Filtering Camoucat's own `font-groups.json` units against the host's
    installed font files gives each profile a distinct, realistic font list while
    keeping 100% native DirectWrite rendering with zero glyph fallback mismatches.
    """
    base_fonts = frozen.get("fonts")
    if not isinstance(base_fonts, list) or not base_fonts:
        return
    available = (
        _installed_windows_font_families() if installed_families is None else installed_families
    )
    if not available:
        return
    try:
        from camoufox.fingerprints import _load_font_groups

        units = _load_font_groups().get("win") or []
    except Exception:  # noqa: BLE001
        return
    if not units:
        return

    blob = json.dumps(seed_material, sort_keys=True, separators=(",", ":"), default=str)
    seed = int.from_bytes(hashlib.sha256(blob.encode("utf-8")).digest()[:8], "big")
    rng = random.Random(seed)
    result = list(base_fonts)
    chosen = set(result)

    for unit in units:
        required_locale = unit.get("requiresLocale")
        if required_locale and not (locale or "").lower().startswith(str(required_locale).lower()):
            continue
        unit_fonts = [f for f in (unit.get("fonts") or []) if isinstance(f, str)]
        if not unit_fonts:
            continue
        kind = unit.get("kind")
        if kind == "bundle":
            # Never split co-shipped bundles: claim a bundle only if all its faces exist locally.
            if not all(f in available for f in unit_fonts):
                continue
            if rng.random() >= float(unit.get("prob") or 0.0):
                continue
            for font in unit_fonts:
                if font not in chosen:
                    result.append(font)
                    chosen.add(font)
        elif kind == "alacarte":
            candidates = [f for f in unit_fonts if f in available and f not in chosen]
            if not candidates or rng.random() >= float(unit.get("prob") or 0.0):
                continue
            sizes = unit.get("sizes") or [{"n": len(candidates), "w": 1.0}]
            roll = rng.random() * sum(float(s.get("w") or 0.0) for s in sizes)
            cumulative = 0.0
            count = int(sizes[-1].get("n") or 1)
            for size in sizes:
                cumulative += float(size.get("w") or 0.0)
                if roll < cumulative:
                    count = int(size.get("n") or 1)
                    break
            count = max(1, min(count, len(candidates)))
            for font in rng.sample(candidates, count):
                result.append(font)
                chosen.add(font)

    frozen["fonts"] = result


def resolve(
    launch_options: dict[str, Any],
    preset: dict[str, Any] | None = None,
    fpgen_fingerprint: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve a full native Camoucat fpgen or real-device fingerprint for these constraints.

    Synthetic identities are drawn natively from Camoucat's pinned Bayesian fpgen
    model and validated by Camoucat's own coherence, WebGL and CPU resolvers.
    With a ``preset`` the captured real device is used instead.

    Returns the frozen subset, or an empty dict if Camoufox cannot resolve one
    (it is not installed, or its internals moved). An empty result is not fatal:
    the browser still launches, it just keeps generating a fingerprint per run.
    """
    try:
        from camoufox.utils import launch_options as camoufox_launch_options
    except ImportError:  # pragma: no cover - exercised only without camoufox
        logger.warning("Camoufox is not installed; cannot pin a fingerprint")
        return {}

    # launch_options() resolves the fingerprint but knows nothing about the
    # Playwright-level arguments, so those are dropped first.
    constraints = {
        key: value
        for key, value in launch_options.items()
        if key not in ("user_data_dir", "persistent_context", "proxy")
    }
    constraints["headless"] = True
    # Resolve the machine offline. Only hardware is frozen — freeze() deliberately
    # leaves timezone, coordinates and WebRTC out, and those follow the proxy at
    # launch. Leaving geoip on made pinning reach the internet *through the proxy*
    # to geolocate it, so creating a profile from a device preset failed outright
    # whenever the proxy was unreachable, which has nothing to do with its screen
    # or its GPU.
    constraints["geoip"] = False
    has_explicit_screen = "screen" in constraints
    if preset is not None:
        constraints["fingerprint_preset"] = preset
        constraints.pop("screen", None)
        constraints.pop("window", None)
        # The selected device is the identity, not a suggestion to regenerate
        # its CPU from this host. Camoufox 0.5.8 otherwise replaces a preset's
        # count with host parallelism (including rounding a two-core host to
        # four). Mark it explicit before resolution, as replaying a pin already
        # does on subsequent launches. An explicit profile override still wins.
        cores = preset.get("navigator", {}).get("hardwareConcurrency")
        if isinstance(cores, int) and not isinstance(cores, bool) and cores > 0:
            config = dict(constraints.get("config") or {})
            config.setdefault("navigator.hardwareConcurrency", cores)
            constraints["config"] = config

    configure_renderer_probe()
    try:
        if preset is None:
            from .fingerprint_generator import generate_fpgen_fingerprint

            if fpgen_fingerprint is not None:
                constraints["fingerprint"] = {
                    key: value
                    for key, value in fpgen_fingerprint.items()
                    if not key.startswith("_modern_")
                }
                _use_recorded_fpgen_gpu(constraints, fpgen_fingerprint)
            elif "fingerprint" not in constraints:
                screen_opt = constraints.get("screen")
                screen_str = (
                    f"{screen_opt.min_width}x{screen_opt.min_height}"
                    if screen_opt is not None
                    and getattr(screen_opt, "min_width", None)
                    and getattr(screen_opt, "min_width", None)
                    == getattr(screen_opt, "max_width", None)
                    and getattr(screen_opt, "min_height", None)
                    and getattr(screen_opt, "min_height", None)
                    == getattr(screen_opt, "max_height", None)
                    else None
                )
                constraints["fingerprint"] = generate_fpgen_fingerprint(
                    constraints.get("os"), screen_str
                )
            cores = constraints["fingerprint"].get("navigator", {}).get("hardwareConcurrency")
            if type(cores) is int and cores > 0:
                config = dict(constraints.get("config") or {})
                config.setdefault("navigator.hardwareConcurrency", cores)
                constraints["config"] = config
        resolved = camoufox_launch_options(**constraints)
        # Windows limits each chunk to 2047 characters; fonts and WebGL data
        # commonly span several chunks. Reassemble the entire config in numeric
        # order, matching the browser, before freezing any identity properties.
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
    resolved_os = pinned_os(frozen)
    if (
        preset is None
        and (has_explicit_screen or fpgen_fingerprint is not None)
        and "window.devicePixelRatio" not in frozen
    ):
        drawn_dpr = (
            ((fpgen_fingerprint or {}).get("window") or {}).get("devicePixelRatio")
            if isinstance(fpgen_fingerprint, dict)
            else None
        )
        plausible_dprs: tuple[float, ...] = ()
        try:
            import camoufox.coherence as coherence  # type: ignore[import-untyped]

            target_key = {"windows": "win", "macos": "mac", "linux": "lin"}.get(
                resolved_os or "", ""
            )
            plausible_dprs = tuple(float(v) for v in coherence.PLAUSIBLE_DPR.get(target_key, ()))
        except Exception:  # noqa: BLE001
            plausible_dprs = (1.0, 1.25, 1.5, 2.0)

        if (
            not has_explicit_screen
            and isinstance(drawn_dpr, int | float)
            and not isinstance(drawn_dpr, bool)
            and float(drawn_dpr) in plausible_dprs
        ):
            frozen["window.devicePixelRatio"] = (
                int(drawn_dpr) if float(drawn_dpr).is_integer() else float(drawn_dpr)
            )
        else:
            sw, sh = frozen.get("screen.width"), frozen.get("screen.height")
            if isinstance(sw, int) and isinstance(sh, int) and sw > 0 and sh > 0:
                is_mac_retina = resolved_os == "macos" and (sw, sh) in {
                    (1440, 900),
                    (1680, 1050),
                    (1512, 982),
                    (1728, 1117),
                }
                frozen["window.devicePixelRatio"] = 2 if is_mac_retina else 1
    if (
        sys.platform == "win32"
        and resolved_os == "windows"
        and "fonts" not in launch_options
        and "fonts" not in (launch_options.get("config") or {})
    ):
        locale_opt = launch_options.get("locale")
        primary_locale = (
            locale_opt[0]
            if isinstance(locale_opt, list) and locale_opt
            else str(locale_opt or "").split(",", 1)[0].strip() or None
        )
        _diversify_windows_native_fonts(
            frozen,
            fpgen_fingerprint or preset or frozen,
            locale=primary_locale,
        )
    source = "real-device preset" if preset is not None else "fpgen"
    logger.info(f"Pinned a {source} fingerprint with {len(frozen)} properties")
    return frozen


class DuplicateFingerprint(ValueError):
    pass


def _identity_key(settings: dict, sample: dict | None, pin: dict | None) -> str | None:
    preset_id = settings.get("fingerprint_preset_id")
    if settings.get("fingerprint_source") == "preset" and preset_id:
        return f"preset:{preset_id}"
    value = sample if sample is not None else pin
    if value is None:
        return None
    kind = "sample" if sample is not None else "pin"
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return f"{kind}:{hashlib.sha256(encoded.encode()).hexdigest()}"


def profile_identity_key(profile: Any) -> str | None:
    settings = profile.browser_settings.model_dump() if profile.browser_settings else {}
    return _identity_key(settings, profile.fpgen_sample, profile.fingerprint)


def assert_unique(connection: Any, profile: Any) -> None:
    """Refuse to publish a device sample or captured preset already in use."""
    key = profile_identity_key(profile)
    if key is None:
        return
    if connection.execute(
        "SELECT 1 FROM profile_fingerprint_allocations WHERE identity_key=?", (key,)
    ).fetchone():
        raise DuplicateFingerprint("This device fingerprint is already assigned")
    rows = connection.execute(
        "SELECT id,browser_settings,fpgen_sample,fingerprint FROM profiles WHERE id<>?",
        (profile.id,),
    )
    for row in rows:
        other = _identity_key(
            json.loads(row["browser_settings"]),
            json.loads(row["fpgen_sample"]) if row["fpgen_sample"] else None,
            json.loads(row["fingerprint"]) if row["fingerprint"] else None,
        )
        if other == key:
            raise DuplicateFingerprint("This device fingerprint is already assigned")


def reserve_identity(connection: Any, profile: Any) -> None:
    """Atomically claim a new profile's identity before publishing its row."""
    assert_unique(connection, profile)
    key = profile_identity_key(profile)
    if key is not None:
        connection.execute(
            "INSERT INTO profile_fingerprint_allocations(identity_key,profile_id) VALUES(?,?)",
            (key, profile.id),
        )


def remember_identity(connection: Any, profile: Any) -> None:
    """Retain the identity of creations and rotations that need no uniqueness check."""
    key = profile_identity_key(profile)
    if key is not None:
        connection.execute(
            "INSERT OR IGNORE INTO profile_fingerprint_allocations(identity_key,profile_id) VALUES(?,?)",
            (key, profile.id),
        )


def backfill_identity_allocations(connection: Any) -> None:
    rows = connection.execute("SELECT id,browser_settings,fpgen_sample,fingerprint FROM profiles")
    for row in rows:
        key = _identity_key(
            json.loads(row["browser_settings"]),
            json.loads(row["fpgen_sample"]) if row["fpgen_sample"] else None,
            json.loads(row["fingerprint"]) if row["fingerprint"] else None,
        )
        if key is not None:
            connection.execute(
                "INSERT OR IGNORE INTO profile_fingerprint_allocations(identity_key,profile_id) VALUES(?,?)",
                (key, row["id"]),
            )


def latest_gpu(connection: Any) -> str | None:
    """Return the most recently created profile's or account's GPU for cross-restart variation."""
    queries = [
        "SELECT fpgen_sample,fingerprint FROM profiles ORDER BY created_at DESC,rowid DESC LIMIT 20",
    ]
    if connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='account_library'"
    ).fetchone():
        queries.insert(
            0,
            "SELECT fpgen_sample,fingerprint FROM account_library ORDER BY seq DESC LIMIT 20",
        )
    for query in queries:
        rows = connection.execute(query)
        for sample_text, pin_text in rows:
            sample = json.loads(sample_text) if sample_text else None
            pin = json.loads(pin_text) if pin_text else None
            gpu = (sample or {}).get("gpu") or {}
            renderer = gpu.get("renderer") or (pin or {}).get("webGl:renderer")
            if isinstance(renderer, str) and renderer:
                return renderer
    return None


def used_preset_ids(connection: Any) -> set[str]:
    rows = connection.execute(
        "SELECT browser_settings FROM profiles WHERE browser_settings IS NOT NULL"
    )
    used = set()
    for row in rows:
        settings = json.loads(row[0])
        if settings.get("fingerprint_source") == "preset" and settings.get("fingerprint_preset_id"):
            used.add(settings["fingerprint_preset_id"])
    return used


# --- Real device presets -----------------------------------------------------
#
# Camoufox ships fingerprints captured from actual machines. A generated
# fingerprint is internally consistent but is still an assembly of parts; a
# preset is a combination that genuinely exists in the wild.


def _catalogue_version() -> Any:
    """The Firefox version Camoufox should pick its preset catalogue for.

    Camoufox falls back to a much smaller, older catalogue when it is not told
    which version to use. That version normally comes from the installed browser
    — but the presets themselves ship inside the Python package, so the catalogue
    must not disappear just because the browser has not been fetched yet.
    """
    from camoufox.fingerprints import PRESETS_V150_MIN_FF

    try:
        from camoufox.pkgman import installed_verstr

        return installed_verstr()
    except Exception:  # noqa: BLE001 - the browser may not be installed yet
        return PRESETS_V150_MIN_FF


@lru_cache(maxsize=4)
def _presets_for(version: Any) -> dict[str, list[dict[str, Any]]]:
    """Load the bundled presets for a Firefox version, keyed by operating system."""
    try:
        from camoufox.fingerprints import load_presets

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
        from camoufox.pkgman import installed_verstr

        match = re.match(r"(\d+)", installed_verstr())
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
        from camoufox.pkgman import installed_verstr

        return bool(installed_verstr())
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
    source: str | None = None,
    preset_id: str | None = None,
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
    installed = installed_major()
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
        "browser_outdated": is_outdated(fingerprint, installed),
        "pinned_os": pinned,
        "settings_os": settings_os,
        "os_mismatch": bool(pinned and settings_os and pinned != settings_os),
        "source": source,
        "preset_id": preset_id,
    }

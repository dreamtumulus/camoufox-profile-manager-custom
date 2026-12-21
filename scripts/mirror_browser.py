#!/usr/bin/env python3
"""Install the pinned browser from fixed release assets when discovery is unavailable.

The installed library selects the browser build. This module carries the exact
asset digests for that build and refuses anything that does not match them. The
browser was renamed Camoucat upstream; the Camoufox compatibility package and
this project's public naming remain unchanged.

Only the desktop build uses this: a shipped installer carries the browser, so
the fixed release assets are a build-time dependency, not something an installed
app needs.
"""

import json
import platform
import shutil
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

# Fixed assets from the release paired with camoufox 0.5.11.
RELEASE_REPOSITORY = "daijro/camoucat"
RELEASE_TAG = "v159.0-beta.47"
RELEASE_BASE = f"https://github.com/{RELEASE_REPOSITORY}/releases/download/{RELEASE_TAG}"

# Digests published by the release API, with the corresponding asset sizes.
BROWSER_ASSETS = {
    "lin.arm64": (
        "634f6943d4992cff6f92075cf3518b47535c9fa051d177619ac930ce95abe44d",
        1305573208,
    ),
    "lin.x86_64": (
        "f359e01ce62354b83a8a6f78c44eebd01ccb563a95186c1babe84260453a0940",
        1313077463,
    ),
    "mac.arm64": (
        "97a1df3e03d45fa9f5d4210dbaecdc3b5e2db0316e0444af483978a94c7ee39b",
        1303273847,
    ),
    "mac.x86_64": (
        "c45c980b4a9afd31c2f79ed01529aad0510b902eb6fe3b3476cc1f62d16d1ce0",
        1311316760,
    ),
    "win.i686": (
        "b7c1563462b883683428e80cb205a8ed37e317ac8173f519c65b4f4bf79ba446",
        1310965893,
    ),
    "win.x86_64": (
        "11aa92ad4febae5d8bfcc0675d129684e72b93db8fbb65f1d9b8a2e754765604",
        1328086239,
    ),
}

# The default source (daijro/geoip-all-in-one) went away with the repository.
# The library's other source is still published, and it is taken whole: the
# name, the download addresses and the field paths all come from its one entry
# in the library's repos.yml, so the file on disk always has the layout its
# source describes and later refreshes fetch the same thing.
#
# Do not store another publisher's database under this name. The source reads a
# flat record (`country_code`); MaxMind's own GeoLite2-City nests the same value
# (`country.iso_code`), opens without complaint and then places every address in
# the country "NONE".
GEOIP_SOURCE_NAME = "MaxMind GeoLite2"


def platform_key() -> str:
    """The archive suffix this interpreter's browser would come from."""
    if sys.platform.startswith("linux"):
        name = "lin"
    elif sys.platform == "darwin":
        name = "mac"
    elif sys.platform == "win32":
        name = "win"
    else:
        raise SystemExit(f"No mirrored browser for {sys.platform}")
    arch = {"amd64": "x86_64", "x86_64": "x86_64", "arm64": "arm64", "aarch64": "arm64"}.get(
        platform.machine().lower(), platform.machine().lower()
    )
    return f"{name}.{arch}"


def _download(url: str, destination: Path) -> None:
    print(f"Downloading {url}", file=sys.stderr)
    with urllib.request.urlopen(url, timeout=120) as response, destination.open("wb") as output:
        shutil.copyfileobj(response, output)


def _sha256(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def seed_browser() -> Path:
    """Install the pinned browser build into the SDK cache and mark it active."""
    from camoufox import multiversion
    from camoufox.browser_pin import load_pin

    pin = load_pin()
    if pin is None:
        raise SystemExit("This library carries no pinned browser; nothing to mirror")

    key = platform_key()
    if key not in BROWSER_ASSETS:
        raise SystemExit(f"No mirrored browser asset for {key}")
    expected, size = BROWSER_ASSETS[key]

    folder = f"{pin.version}-{pin.build}"
    repo_dir = multiversion.BROWSERS_DIR / pin.repo_name
    target = repo_dir / folder
    if (target / "version.json").is_file():
        print(f"The mirrored browser is already installed: {target}", file=sys.stderr)
        _activate(target, pin)
        return target

    name = f"camoucat-{pin.version}-{pin.build}-{key}.zip"
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".cpm-mirror-") as workspace:
        archive = Path(workspace) / name
        _download(f"{RELEASE_BASE}/{name}", archive)
        downloaded = archive.stat().st_size
        if downloaded != size:
            raise SystemExit(f"{name} is {downloaded} bytes; the pinned size is {size}")
        digest = _sha256(archive)
        if digest != expected:
            raise SystemExit(f"{name} does not match the recorded digest: {digest}")
        staging = Path(workspace) / "browser"
        with zipfile.ZipFile(archive) as source:
            source.extractall(staging)
        (staging / "version.json").write_text(
            json.dumps(
                {
                    "version": pin.version,
                    "build": pin.build,
                    "prerelease": True,
                    "sha256": expected,
                    "interface": 1,
                }
            ),
            encoding="utf-8",
        )
        if target.exists():
            shutil.rmtree(target)
        shutil.move(str(staging), str(target))

    if sys.platform != "win32":
        for path in target.rglob("*"):
            path.chmod(0o755 if path.is_dir() else 0o755)
    _activate(target, pin)
    print(f"Installed the mirrored browser at {target}", file=sys.stderr)
    return target


def _activate(target: Path, pin) -> None:
    from camoufox import multiversion

    multiversion.COMPAT_FLAG.touch()
    config = multiversion.load_config()
    config["active_version"] = target.relative_to(multiversion.INSTALL_DIR).as_posix()
    multiversion.save_config(config)


def seed_geoip() -> None:
    """Select the location source that is still published and install its database."""
    from camoucore import geolocation

    from camoufox_pm.core.browser_install import geoip_lookup_works

    selected = geolocation.load_geoip_config().get("name") == GEOIP_SOURCE_NAME
    if selected and geoip_lookup_works():
        print("The location database is already installed", file=sys.stderr)
    else:
        # Naming the source makes it the explicit choice. That matters: the
        # built-in default is gone, and a cache that still names it would go
        # back to it on every launch and fail the download.
        geolocation.download_mmdb(GEOIP_SOURCE_NAME)
    if not geoip_lookup_works():
        raise SystemExit(
            f"The location database installed as {GEOIP_SOURCE_NAME} cannot place a known "
            "address through that source's field paths; refusing to build with it"
        )
    print(f"Selected location database: {GEOIP_SOURCE_NAME}", file=sys.stderr)

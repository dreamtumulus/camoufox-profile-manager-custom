# PyInstaller spec for the Camoufox Profile Manager desktop app.
#
# Build (after `python scripts/build_webui.py`):
#   pyinstaller packaging/camoufox-pm.spec --noconfirm --clean
#
# Produces dist/camoufox-pm/ (a standalone bundle) and, on macOS, a .app.
# The Camoucat browser binary is NOT bundled — it is fetched at first run.
import os
import sys
from importlib.metadata import version
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules, copy_metadata
from browserforge import Dataset
from camoucore.browserforge_model import ensure_browserforge_data

# Verify the packaged BrowserForge dataset before PyInstaller collects its data.
ensure_browserforge_data()

BROWSERFORGE_DATA_FILES = (
    "fingerprint.json.gz",
    "headers.json.gz",
    "headers-order.json",
    "manifest.json",
)


def verify_packaged_browserforge_model(directory):
    """Verify the packaged BrowserForge dataset loads cleanly from a read-only bundle."""
    directory = Path(directory)
    for name in BROWSERFORGE_DATA_FILES:
        path = directory / name
        if not path.is_file() or path.stat().st_size == 0:
            raise RuntimeError(f"The packaged fingerprint dataset is incomplete: {path}")
    Dataset.load(directory)


# SPECPATH is this file's directory (packaging/); ROOT is the repository root.
ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
sys.path.insert(0, SPECPATH)
from build_version import write_runtime_version_hook

# In-place upgrades can retain older versioned dist-info directories. Embed the
# selected build version in the executable so metadata discovery cannot pick one.
version_hook = Path(ROOT) / "build" / "camoufox_pm_version_hook.py"
write_runtime_version_hook(version_hook, version("camoufox-profile-manager"))

datas = [(os.path.join(ROOT, "src", "camoufox_pm", "webui"), "camoufox_pm/webui")]
datas += [(os.path.join(ROOT, "src", "camoufox_pm", "core", "action_capture_extension"),
           "camoufox_pm/core/action_capture_extension")]
datas += [(os.path.join(SPECPATH, "camoufox-pm.svg"), ".")]
datas += copy_metadata("camoufox-profile-manager")
datas += copy_metadata("playwright")
datas += copy_metadata("camoucore")
datas += copy_metadata("camoucat")
datas += copy_metadata("browserforge")
# The wrapper redirects imports to the shared launcher. Its version, defaults,
# model pins and UI automation libraries look up files at runtime.
datas += collect_data_files("camoucore", excludes=["camouwolf/**"])
datas += collect_data_files("myuri")
datas += collect_data_files("cursory")
binaries = []
hiddenimports = collect_submodules("uvicorn")
hiddenimports += collect_submodules("camoucore.camoucat")
hiddenimports += collect_submodules("keyring.backends")
datas += copy_metadata("keyring")
if sys.platform.startswith("linux"):
    hiddenimports += ["webview.platforms.qt", "PyQt6.QtWebEngineWidgets", "PyQt6.QtWebEngineCore"]

# These packages ship data files (fingerprint datapoints, language tags, …) that
# PyInstaller does not pick up automatically.
for _pkg in (
    "camoucat",
    "camoucat_pin",  # Wrapper release pin selected via importlib.resources.
    "browserforge",
    "language_tags",
    "ua_parser",
):
    _d, _b, _h = collect_all(_pkg)
    datas += _d
    binaries += _b
    hiddenimports += _h

a = Analysis(
    [os.path.join(SPECPATH, "launch.py")],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    runtime_hooks=[str(version_hook)],
    noarchive=False,
)
if sys.platform == "darwin":
    from PyInstaller.depend.bindepend import get_imports
    sys.path.insert(0, SPECPATH)
    from openssl_bundle import select_openssl_pair
    a.binaries = select_openssl_pair(a.binaries, get_imports)

pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="camoufox-pm",
    icon=os.path.join(SPECPATH, "camoufox-pm.ico") if sys.platform == "win32" else None,
    # Desktop entry point redirects absent streams to the writable data folder.
    console=False,
)
# Native Messaging needs its own console executable for binary stdin/stdout
# on Windows. It shares the bundle's Python runtime, but has a small module
# graph and never imports or starts the manager or its HTTP server.
capture = Analysis(
    [os.path.join(ROOT, "scripts", "action_capture_probe_entry.py")],
    pathex=[os.path.join(ROOT, "src")],
    noarchive=False,
)
capture_exe = EXE(
    PYZ(capture.pure),
    capture.scripts,
    [],
    exclude_binaries=True,
    name="cpm-capture-host",
    console=True,
)
collect_tocs = (a.binaries, a.datas, capture.binaries, capture.datas)
if sys.platform.startswith("linux"):
    from linux_graphics_bundle import use_host_graphics_runtime

    # Both executables share _internal, so filter dependencies from both analyses.
    linux_binaries = use_host_graphics_runtime(a.binaries + capture.binaries)
    collect_tocs = (linux_binaries, a.datas, capture.datas)
coll = COLLECT(
    exe,
    capture_exe,
    *collect_tocs,
    name="camoufox-pm",
)
app = BUNDLE(
    coll,
    name="Camoufox Profile Manager.app",
    icon=os.path.join(SPECPATH, "camoufox-pm.icns"),
    bundle_identifier="com.github.polyackiy.camoufox-pm",
    info_plist={
        "NSHighResolutionCapable": True,
        "CFBundleShortVersionString": version("camoufox-profile-manager"),
    },
)

verify_packaged_browserforge_model(Path(coll.name) / "_internal" / "browserforge" / "data")
if sys.platform == "darwin":
    verify_packaged_browserforge_model(
        Path(app.name) / "Contents" / "Resources" / "browserforge" / "data"
    )

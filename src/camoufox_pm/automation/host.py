"""Engine host process entry points.

``--engine-host``  is the HTTP engine (the vendored panel) started by
:class:`camoufox_pm.automation.engine.EngineManager`.
``--engine-launch`` is the per-profile browser launcher the engine spawns for
each identity; in a frozen build ``sys.executable`` is this app, so the engine's
``spawn.launcher_command`` hands the work back here.
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
import time
from pathlib import Path


def _prepare(root: str) -> Path:
    target = Path(root).expanduser().resolve()
    if not (target / "panel.py").is_file():
        raise SystemExit(f"引擎目录不完整：{target}")
    os.environ["ZLS_ENGINE_ROOT"] = str(target)
    os.chdir(target)
    if str(target) not in sys.path:
        sys.path.insert(0, str(target))
    return target


def _watch_parent() -> None:
    """Exit when the app that started this engine is gone.

    A forced quit (or a crash) skips the app's shutdown path; without this the
    engine would keep its HTTP port and browser queue alive with no window.
    """
    try:
        parent = int(os.environ.get("ZLS_PARENT_PID") or "0")
    except ValueError:
        parent = 0
    if parent <= 0:
        return
    try:
        import psutil
    except ImportError:  # pragma: no cover - psutil is a dependency of the app
        psutil = None

    def alive(pid: int) -> bool:
        if psutil is not None:
            return psutil.pid_exists(pid)
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False

    while True:
        time.sleep(5)
        try:
            if not alive(parent):
                os._exit(0)
        except Exception:  # noqa: BLE001 - never let the watchdog itself fail
            return


def host_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Zhao Lusi automation engine host")
    parser.add_argument("--root", required=True)
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args(argv)
    _prepare(args.root)
    threading.Thread(target=_watch_parent, daemon=True, name="parent-watch").start()
    import panel  # noqa: PLC0415  (engine module, path added above)

    sys.argv = ["panel.py", "--port", str(args.port), "--no-open"]
    panel.main()
    return 0


def launch_main(name: str) -> int:
    root = os.environ.get("ZLS_ENGINE_ROOT") or ""
    if not root:
        raise SystemExit("缺少 ZLS_ENGINE_ROOT，无法启动身份浏览器")
    _prepare(root)
    import launch_identity  # noqa: PLC0415

    sys.argv = ["launch_identity.py", str(name)]
    launch_identity.main()
    return 0


def main(argv: list[str] | None = None) -> int:
    return host_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())

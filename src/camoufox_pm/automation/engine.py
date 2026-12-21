"""Automation engine: the panel that does the Claude work, run beside this app.

The engine is the panel from ``browser-node-panel-source`` (register, open team,
rotate, platform onboarding), vendored under ``automation/engine``. It is copied
into the data directory on first run so its ``__file__``-relative paths
(``identities/``, ``config/``, ``logs/``) stay writable, and it is started as a
child process: the engine keeps its own HTTP API and its own browser processes,
and this app never imports it into its own server.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import httpx

from camoufox_pm.config import get_settings

ENGINE_DIRNAME = "automation"
CODE_DIRNAME = "engine"
PRESERVE = {"identities", "config", "logs", "host_gpu.json", "cache_seed", ".engine-version"}
START_TIMEOUT = 120.0
REQUEST_TIMEOUT = 60.0


def _resource_root() -> Path:
    """Where the packaged engine template lives (read-only next to the app)."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parents[3]


def template_dir() -> Path:
    candidate = _resource_root() / "automation" / "engine"
    if not candidate.is_dir():
        raise RuntimeError(f"引擎模板缺失：{candidate}")
    return candidate


def engine_root() -> Path:
    return Path(get_settings().db_path).expanduser().resolve().parent / ENGINE_DIRNAME / CODE_DIRNAME


def free_port() -> int:
    """A loopback port the engine child can bind.

    Windows reserves ranges (Hyper-V, ``netsh int ipv4 show excludedportrange``)
    and an ephemeral port handed out by ``bind(0)`` may fall inside one, leaving
    the child with WinError 10013. Pick from a plain range and verify.
    """
    for candidate in range(20000, 39000):
        port = 20000 + (candidate * 7919 + os.getpid() * 31) % 19000
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("127.0.0.1", port))
            except OSError:
                continue
        return port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _tree_fingerprint(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if relative.parts and relative.parts[0] in {"identities", "logs", "__pycache__"}:
            continue
        if path.is_dir():
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        digest.update(f"{relative}|{stat.st_size}|{int(stat.st_mtime)}".encode())
    return digest.hexdigest()


class EngineManager:
    """One engine per data directory, started on demand."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._process: subprocess.Popen | None = None
        self._client: httpx.Client | None = None
        self._port = 0
        self._error = ""
        self._starting = False
        self._last_start = 0.0

    # ---- files

    @property
    def root(self) -> Path:
        return engine_root()

    def deploy(self, force: bool = False) -> dict:
        """Copy the template into the data directory, keeping user data."""
        with self._lock:
            root = self.root
            source = template_dir()
            fingerprint = _tree_fingerprint(source)
            stamp = root / ".engine-version"
            current = ""
            try:
                current = stamp.read_text("utf-8").strip()
            except OSError:
                pass
            copied = 0
            if force or current != fingerprint:
                root.mkdir(parents=True, exist_ok=True)
                for path in sorted(source.rglob("*")):
                    relative = path.relative_to(source)
                    if not relative.parts or relative.parts[0] == "__pycache__":
                        continue
                    if relative.parts[0] in PRESERVE:
                        continue
                    target = root / relative
                    if path.is_dir():
                        target.mkdir(parents=True, exist_ok=True)
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, target)
                    copied += 1
                # config 只补示例，不覆盖用户已有的
                example_src = source / "config"
                example_dst = root / "config"
                example_dst.mkdir(parents=True, exist_ok=True)
                if example_src.is_dir():
                    for path in example_src.glob("*.example.json"):
                        target = example_dst / path.name
                        if not target.exists():
                            shutil.copy2(path, target)
                stamp.write_text(fingerprint, "utf-8")
            return {"root": str(root), "copied": copied, "fingerprint": fingerprint[:12]}

    def _engine_env(self) -> dict:
        env = dict(os.environ)
        env["ZLS_ENGINE_ROOT"] = str(self.root)
        env["ZLS_PARENT_PID"] = str(os.getpid())
        # 引擎拉起的浏览器一律无头：窗口初始化在有头模式下会卡住（见 panel.run_script_on 的注释）
        env["ZLS_HEADLESS"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUNBUFFERED"] = "1"
        return env

    def _command(self) -> list[str]:
        if getattr(sys, "frozen", False):
            return [sys.executable, "--engine-host", "--root", str(self.root)]
        return [sys.executable, "-m", "camoufox_pm.automation.host", "--root", str(self.root)]

    # ---- process

    @property
    def port(self) -> int:
        return self._port

    @property
    def running(self) -> bool:
        process = self._process
        return bool(process and process.poll() is None)

    def base_url(self) -> str:
        return f"http://127.0.0.1:{self._port}"

    def start(self) -> dict:
        if sys.platform != "win32":
            raise RuntimeError("自动化引擎只能在 Windows 上运行（浏览器启动和窗口管理依赖 Win32 接口）")
        with self._lock:
            if self.running:
                return self.status()
            self.deploy()
            self._port = free_port()
            log_dir = self.root / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            log_path = log_dir / "engine.log"
            try:
                if log_path.stat().st_size > 8 * 1024 * 1024:
                    log_path.replace(log_path.with_suffix(".log.1"))
            except OSError:
                pass
            command = self._command() + ["--port", str(self._port)]
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            try:
                log = open(log_path, "a", encoding="utf-8", buffering=1)
                log.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} 启动引擎 {command} =====\n")
                self._process = subprocess.Popen(
                    command,
                    cwd=str(self.root),
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    env=self._engine_env(),
                    creationflags=creationflags,
                )
            except Exception as exc:  # noqa: BLE001
                self._error = f"引擎启动失败：{exc}"
                raise
            self._error = ""
            self._last_start = time.time()
        deadline = time.monotonic() + START_TIMEOUT
        while time.monotonic() < deadline:
            if not self.running:
                break
            if self._probe():
                return self.status()
            time.sleep(0.4)
        message = self._error or "引擎没有响应"
        tail = self._log_tail()
        if tail:
            message += f"；最后几行：{tail}"
        self.stop()
        raise RuntimeError(message)

    def _http(self) -> httpx.Client:
        """One client for every call to the engine.

        Building an ``httpx.Client`` loads the certificate store and, with ``trust_env``, the system
        proxy settings: measured at 0.5-3.7 s per call on Windows while the engine itself answers in
        2 ms, which made every page that polls the engine crawl. The engine is on loopback, so no
        proxy ever applies; connections are not kept alive, so an engine restart cannot leave a dead
        one in the pool.
        """
        with self._lock:
            if self._client is None:
                self._client = httpx.Client(
                    trust_env=False,
                    timeout=REQUEST_TIMEOUT,
                    limits=httpx.Limits(max_keepalive_connections=0),
                )
            return self._client

    def _probe(self) -> bool:
        try:
            response = self._http().get(f"{self.base_url()}/api/scripts", timeout=3.0)
            return response.status_code == 200
        except Exception:  # noqa: BLE001
            return False

    def _log_tail(self, lines: int = 6) -> str:
        try:
            data = (self.root / "logs" / "engine.log").read_text("utf-8", errors="replace").splitlines()
        except OSError:
            return ""
        return " | ".join(data[-lines:])[-600:]

    def stop(self) -> dict:
        with self._lock:
            process, self._process = self._process, None
            if process and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
            return self.status()

    def ensure(self) -> dict:
        if self.running and self._probe():
            return self.status()
        return self.start()

    def restart(self) -> dict:
        self.stop()
        return self.start()

    def status(self) -> dict:
        return {
            "running": self.running,
            "port": self._port,
            "root": str(self.root),
            "pid": self._process.pid if self._process and self.running else None,
            "error": self._error,
        }

    # ---- API

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json_body: Any = None,
        timeout: float = REQUEST_TIMEOUT,
    ) -> Any:
        self.ensure()
        url = self.base_url() + path
        response = self._http().request(method, url, params=params, json=json_body, timeout=timeout)
        if response.status_code >= 400:
            detail = ""
            try:
                detail = str(response.json().get("error") or "")
            except ValueError:
                detail = response.text[:200]
            raise RuntimeError(f"引擎 {path} → HTTP {response.status_code} {detail}")
        if not response.content:
            return None
        return response.json()

    def task_status(self, script: str, instance: str = "") -> dict | None:
        return self.request("GET", "/api/task/global", params={"script": script, "instance": instance})

    def instances(self, script: str) -> list:
        return self.request("GET", "/api/task/instances", params={"script": script}) or []

    def flow_log(self, script: str, instance: str, offset: int = 0) -> dict:
        return self.request(
            "GET", "/api/flow/log", params={"script": script, "instance": instance, "offset": str(offset)}
        )

    def identities(self) -> list:
        return self.request("GET", "/api/identities", timeout=120.0) or []

    def scripts(self) -> list:
        return self.request("GET", "/api/scripts") or []

    def platforms(self) -> list:
        return self.request("GET", "/api/platforms") or []


engine = EngineManager()


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return default

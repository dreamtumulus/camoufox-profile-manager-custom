"""起浏览器子进程的命令。

源码运行时（开发/面板单独跑）：同一份 python + launch_identity.py；
装包运行时（PyInstaller 冻结）：交回 App 自己的 --engine-launch 入口，
由 App 在引擎根目录里 import launch_identity 再 main()。
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def launcher_command(name: str) -> list:
    if getattr(sys, "frozen", False):
        return [sys.executable, "--engine-launch", str(name)]
    return [sys.executable, str(HERE / "launch_identity.py"), str(name)]

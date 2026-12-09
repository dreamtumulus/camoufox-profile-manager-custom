"""读 Firefox 的会话文件（.jsonlz4 = "mozLz40\\0" + 4 字节原长 + LZ4 块），纯 Python，不依赖 lz4 包。

launch_identity 启动前用它数"这次会恢复几个标签页"，好在恢复完后把 Playwright 多开的空白窗口关掉。
"""

import json
import struct
from pathlib import Path


def _lz4_block(src: bytes, size: int) -> bytes:
    out = bytearray()
    i = 0
    while i < len(src):
        token = src[i]
        i += 1
        lit = token >> 4
        if lit == 15:
            while True:
                b = src[i]
                i += 1
                lit += b
                if b != 255:
                    break
        out += src[i:i + lit]
        i += lit
        if i >= len(src):
            break
        off = src[i] | (src[i + 1] << 8)
        i += 2
        ml = token & 15
        if ml == 15:
            while True:
                b = src[i]
                i += 1
                ml += b
                if b != 255:
                    break
        ml += 4
        start = len(out) - off
        for k in range(ml):
            out.append(out[start + k])
    return bytes(out[:size])


def load(path) -> dict:
    b = Path(path).read_bytes()
    if b[:8] != b"mozLz40\0":
        raise ValueError(f"{path} 不是 mozlz4 文件")
    return json.loads(_lz4_block(b[12:], struct.unpack("<I", b[8:12])[0]))


def restored_tab_count(profile) -> int:
    """下次启动会恢复的标签页数。正常关闭留下 sessionstore.jsonlz4，崩溃/被杀留下 sessionstore-backups/recovery.jsonlz4，
    Firefox 也是这个优先顺序。没有会话、读不了都返回 0"""
    profile = Path(profile)
    for f in (profile / "sessionstore.jsonlz4", profile / "sessionstore-backups" / "recovery.jsonlz4"):
        if f.exists():
            try:
                return sum(len(w.get("tabs") or []) for w in load(f).get("windows") or [])
            except (OSError, ValueError, IndexError, struct.error):
                return 0
    return 0

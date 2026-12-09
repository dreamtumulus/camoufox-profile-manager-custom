"""读取 config/secrets.ini 里的机密配置（NoCaptcha 密钥等）。不把密钥写进代码。

成员机上（多机，NODE_MODE=1）不读磁盘：用成员机程序从面板现拉、放在启动器环境变量 NODE_SECRETS 里的那几节
（平台账号、打码密钥、取信接口；卡号、地址、子域名接口面板根本不给，见 node_hub.secrets_bundle）。"""

import configparser
import json
import os
from pathlib import Path

_PATH = Path(__file__).resolve().parent / "config" / "secrets.ini"


def _read() -> configparser.ConfigParser:
    if os.environ.get("NODE_MODE") == "1":
        cp = configparser.ConfigParser()
        try:
            cp.read_dict((json.loads(os.environ.get("NODE_SECRETS") or "{}") or {}).get("ini") or {})
        except (ValueError, configparser.Error, AttributeError):
            pass
        return cp
    cp = configparser.ConfigParser()
    try:
        cp.read(_PATH, encoding="utf-8")
    except (OSError, configparser.Error):
        pass
    return cp


def get(section: str, key: str, default: str = "") -> str:
    return _read().get(section, key, fallback=default).strip()


def sections(prefix: str) -> dict[str, dict]:
    """名字以 prefix 开头的所有节：{去掉前缀的名字: {键: 值}}，比如 [platform.ccmax] → {"ccmax": {...}}"""
    cp = _read()
    return {s[len(prefix):]: {k: v.strip() for k, v in cp[s].items()} for s in cp.sections() if s.startswith(prefix)}


def nocaptcha_token() -> str:
    return get("nocaptcha", "user_token")

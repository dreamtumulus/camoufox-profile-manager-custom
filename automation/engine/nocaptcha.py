"""NoCaptcha 打码客户端：claude.ai 的 hCaptcha 出 token。密钥从 config/secrets.ini 读。

- auth（send/verify_magic_link）的 sitekey 是企业版，走 enterprise 端点；join 是标准版走 universal。
- claude.ai 禁止给 hCaptcha 传自定义代理，所以不传 proxy。
- api.nocaptcha.io 是国内服务，直连、不走系统代理。
"""

import threading
import time

import requests

from secrets_store import nocaptcha_token

HC_UNIVERSAL = "http://api.nocaptcha.io/api/wanda/hcaptcha/universal"
HC_ENTERPRISE = "http://api.nocaptcha.io/api/wanda/hcaptcha/enterprise"

# 抓包+实测确认的 claude.ai hCaptcha sitekey（都是企业版，走 enterprise）
SITEKEY_SEND = "f1b21a9c-9100-4022-a928-8d5c29de2e6a"   # send_magic_link（实测只认这个）
SITEKEY_VERIFY = "a8086506-2036-46f4-ae50-00d8be805efa"  # verify_magic_link
SITEKEY_JOIN = "300a5abe-0a52-4a14-be4c-aa642f90281a"   # join_via_link（标准版 universal）

_sess = requests.Session()
_sess.trust_env = False   # 不走 v2rayN 系统代理


def _post_json(url, payload, headers, timeout, out):
    """在子线程里发请求：requests 的 read 超时只管两次收字节的间隔，NoCaptcha 偶尔把连接挂着
    慢慢回字节就不触发、能无限挂。所以外面用线程 join 做硬超时，这里把结果塞进 out。"""
    try:
        out["json"] = _sess.post(url, json=payload, headers=headers, timeout=timeout).json()
    except Exception as e:
        out["err"] = e


def _twocaptcha_key() -> str:
    import secrets_store

    return secrets_store.get("twocaptcha", "api_key").strip()


def twocaptcha(sitekey: str, referer: str, enterprise: bool = True, sleep=None,
               total_budget: int = 200) -> str:
    """用 2captcha 解 hCaptcha（[twocaptcha] api_key，和面板以前那张卡一样）。返回 token。"""
    key = _twocaptcha_key()
    if not key:
        raise RuntimeError("没配 2captcha 密钥（config/secrets.ini [twocaptcha] api_key）")
    payload = {"key": key, "method": "hcaptcha", "sitekey": sitekey, "pageurl": referer,
               "json": 1, "invisible": 1}
    if enterprise:
        payload["enterprise"] = 1
    try:
        data = _sess.post("https://2captcha.com/in.php", data=payload, timeout=30).json()
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"2captcha 提交失败：{type(e).__name__}") from e
    if data.get("status") != 1:
        raise RuntimeError(f"2captcha 拒绝任务：{data.get('request')}")
    task_id = data["request"]
    deadline = time.monotonic() + total_budget
    while time.monotonic() < deadline:
        if sleep:
            sleep(5)
        else:
            time.sleep(5)
        try:
            res = _sess.get("https://2captcha.com/res.php",
                            params={"key": key, "action": "get", "id": task_id, "json": 1}, timeout=30).json()
        except Exception:  # noqa: BLE001
            continue
        if res.get("status") == 1:
            return res["request"]
        if res.get("request") not in ("CAPCHA_NOT_READY", "CAPTCHA_NOT_READY"):
            raise RuntimeError(f"2captcha 失败：{res.get('request')}")
    raise RuntimeError(f"2captcha {total_budget}s 没解出来")


def hcaptcha(sitekey: str, referer: str, enterprise: bool = True, retries: int = 4,
             timeout: int = 75, total_budget: int = 160, sleep=None) -> str:
    """解一个 hCaptcha，返回 P1_ token。失败抛 RuntimeError。

    每次请求放子线程里跑，join 到点（timeout+15s）还没回就放弃这次、重试——防止 requests
    的 read 超时被 NoCaptcha 的慢速连接绕过导致无限挂。整个函数最多花 total_budget 秒，
    到点就报失败，保证不会卡死 TaskRunner。被放弃的线程是守护线程，不挡进程退出。
    sleep：脚本里传 lambda s: ctx.sleep(s, s)，等码时每 0.5 秒醒一次，点了取消 / 停止批量能马上退出
    （不传就是一直 join 等，最多一分多钟不响应取消）。只能在跑脚本的那个线程里传。
    """
    if _twocaptcha_key():
        return twocaptcha(sitekey, referer, enterprise=enterprise, sleep=sleep)
    user = nocaptcha_token()
    if not user:
        raise RuntimeError("没配打码密钥（config/secrets.ini 的 [twocaptcha] api_key 或 [nocaptcha] user_token）")
    url = HC_ENTERPRISE if enterprise else HC_UNIVERSAL
    payload = {"sitekey": sitekey, "referer": referer, "invisible": True}
    headers = {"User-Token": user, "Content-Type": "application/json"}
    last = None
    deadline = time.monotonic() + total_budget
    for _ in range(retries):
        left = deadline - time.monotonic()
        if left <= 0:
            last = {"msg": f"总用时超过 {total_budget}s，放弃"}
            break
        out = {}
        th = threading.Thread(target=_post_json, args=(url, payload, headers, (15, timeout), out), daemon=True)
        th.start()
        if sleep:
            end = time.monotonic() + min(timeout + 15, left)
            while th.is_alive() and time.monotonic() < end:
                sleep(0.5)   # 取消时这里抛 TaskCancelled
        else:
            th.join(min(timeout + 15, left))
        if th.is_alive():
            last = {"msg": f"打码请求 {timeout}s 没返回（硬超时，放弃这次）"}
            continue
        if "err" in out:
            last = {"msg": f"{type(out['err']).__name__}"}
            continue
        j = out.get("json") or {}
        if j.get("status") == 1:
            return j["data"]["generated_pass_UUID"]
        last = j
        # universal 要求改企业版时自动切换
        if not enterprise and "enterprise" in (str(j.get("msg", "")) + str(j.get("en_msg", ""))):
            url, enterprise = HC_ENTERPRISE, True
    raise RuntimeError(f"NoCaptcha hCaptcha 失败：{last.get('msg') if last else '未知'}")

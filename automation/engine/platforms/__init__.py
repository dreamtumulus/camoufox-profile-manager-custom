"""外部平台：按 config/secrets.ini 的 [platform.<名>] 建实例。约定见 base.py，各平台接口见 docs/platforms/。

加一个新平台：写 platforms/<type>.py（继承 Platform），在 TYPES 里登记，secrets.ini 加一节，
再照 scripts/ccmax_onboard.py、ccmax_relogin.py 写两个脚本（参数各平台不一样，所以一个平台一对脚本）。
"""

import importlib

import secrets_store

from .base import AccountStatus, Platform, PlatformError

TYPES = {"ccmax": ("platforms.ccmax", "Ccmax"), "aka": ("platforms.aka", "Aka"),
         "citywind": ("platforms.citywind", "Citywind"), "ccmax2": ("platforms.ccmax2", "Ccmax2"),
         "f2": ("platforms.f2", "F2"), "distill5": ("platforms.distill5", "Distill5"),
         "suphive": ("platforms.suphive", "Suphive"), "luban": ("platforms.luban", "Luban"),
         "p8098": ("platforms.p8098", "P8098"), "ccone": ("platforms.ccone", "Ccone"),
         "ccgateways": ("platforms.ccgateways", "Ccgateways"), "tmdapi": ("platforms.tmdapi", "Tmdapi")}


def configured() -> dict:
    """{名: Platform 实例}，跳过 enabled = false 的和不认识的类型"""
    out = {}
    for name, conf in secrets_store.sections("platform.").items():
        if (conf.get("enabled") or "true").lower() in ("0", "false", "no", "off"):
            continue
        kind = ((conf.get("type") or "").split() or [name])[0]   # ini 不认行尾注释，「ccmax2 #备注」只取第一段
        if kind not in TYPES:
            print(f"平台「{name}」的类型 {kind} 不认识，跳过（platforms/__init__.py 的 TYPES 里没有）", flush=True)
            continue
        module, cls = TYPES[kind]
        out[name] = getattr(importlib.import_module(module), cls)(name, conf)
    return out


def get(name: str) -> Platform:
    p = configured().get(name)
    if not p:
        raise PlatformError(f"没配置平台「{name}」：在 config/secrets.ini 加 [platform.{name}]")
    return p


def _email(ctx) -> str:
    email = (ctx.email or ctx.name).strip()
    if "@" not in email:
        raise PlatformError("这个身份没有邮箱，先在面板里设邮箱")
    return email


def onboard(ctx, name: str, opts: dict) -> str:
    """「上架」脚本：已经在平台上就跳过（平台允许同一个号上架多次的，SKIP_EXISTING = False，照样上架），否则上架。
    opts["skip_existing"] 盖过 SKIP_EXISTING：一键上架给 aka 传 True——只要有一个号占位，已经在 aka 上（任何方案）就跳过
    （10-30 用户："一键上架是必须要有一个 占位置"）；上满所有方案用「aka 批量上架」（fill）。
    opts["force"]（强制上架，一键上架的 ccmax 勾选项，10-30 用户要求）：已经在平台上的不跳过，不管什么状态都走重新上架
    （平台的重新登录 / 重新授权，必须是原账号），重新授权后状态不是正常就算失败"""
    p = get(name)
    p.ctx = ctx
    email = _email(ctx)
    acc = p.find_account(email)
    if acc and opts.get("force"):
        ctx.log(f"{p.label} 上已经有 {email}（账号 {acc.account_id}，{acc.label}{'，已归档' if acc.archived else ''}），"
                f"勾了强制上架，走重新上架（重新授权）")
        new = p.relogin(ctx, acc)
        if new.level != "ok":
            raise PlatformError(f"重新上架提交成功，但{p.label}上状态是「{new.label}」" + (f"：{new.detail}" if new.detail else ""))
        return f"已重新上架到{p.label}（账号 {new.account_id}，状态 {new.label}）"
    if acc and opts.get("skip_existing", p.SKIP_EXISTING):
        return f"已经在{p.label}{acc.tag}上（{acc.label}{'，已归档' if acc.archived else ''}），跳过"
    if acc:
        ctx.log(f"{p.label} 上已经有 {email}（账号 {acc.account_id}，{acc.label}），{p.label} 允许多次上架，照样再上架一次")
    else:
        ctx.log(f"{p.label} 上没有 {email}，开始上架")
    acc = p.onboard(ctx, email, opts)
    if acc.level == "bad":
        raise PlatformError(f"已加到{p.label}，但被标成「{acc.label}」：{acc.detail}")
    return f"已上架到{p.label}（账号 {acc.account_id}，状态 {acc.label}）"


def fill(ctx, name: str, opts: dict) -> str:
    """「上满」：平台上每个类型各上一个（现在只有 aka：每个方案各上一次，见 Aka.fill）"""
    p = get(name)
    p.ctx = ctx
    return p.fill(ctx, _email(ctx), opts)


def relogin(ctx, name: str) -> str:
    """「重新登录」脚本：只处理已在平台上、状态需要重新登录（异常、待登录）的号；不在平台上的不会自动上架"""
    p = get(name)
    p.ctx = ctx
    email = _email(ctx)
    acc = p.find_account(email)
    if not acc:
        return f"不在{p.label}上，跳过（要上架请用「{p.label} 上架」）"
    if not acc.can_relogin:
        return f"{p.label}上状态是「{acc.label}」，不需要重新登录，跳过"
    ctx.log(f"{p.label} 上是「{acc.label}」{('：' + acc.detail) if acc.detail else ''}，开始重新登录")
    new = p.relogin(ctx, acc)
    if new.level != "ok":
        raise PlatformError(f"重新登录提交成功，但{p.label}上状态还是「{new.label}」：{new.detail}")
    return f"重新登录成功，{p.label}上状态：{new.label}"


__all__ = ["AccountStatus", "Platform", "PlatformError", "TYPES", "configured", "fill", "get", "onboard", "relogin"]

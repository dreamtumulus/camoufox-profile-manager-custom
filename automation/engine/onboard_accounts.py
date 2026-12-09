"""订阅流程里「上架到 ccmax S1」可以选哪些供应商账号。

S1（https://www.ccmax.club）可以配多个供应商账号（2026-12-01 用户：「让S1支持多账号」，选的做法是「每个账号各勾选」）：
config/secrets.ini 里每个账号一节，type = ccmax、base_url 指向 ccmax.club，比如

    [platform.ccmax]            ← 原来那个，勾选框参数名还是 ccmax_s1
    type = ccmax
    base_url = https://www.ccmax.club
    email = …
    password = …

    [platform.s1b]              ← 再加一个账号：节名随便起，面板上显示成「ccmax S1（s1b）」（写了 label 就显示 label）
    type = ccmax
    base_url = https://www.ccmax.club
    email = …
    password = …

每个账号在流程弹框里各有一个勾选框，可以同时勾几个：同一个成员会依次上架到勾中的每个账号（各授权一次）。
同一个平台不让两个号用同一条代理，所以同一个成员在第 2、3… 个 S1 账号上用另外的子域名（见 scripts/team_member_proxy.py）。
脚本的 PARAMS 是静态读的（task_runner.script_info 不执行脚本），所以在 PARAMS 里只写一个带 "per_account": "s1" 的模板，
由 task_runner 按这里的账号列表展开成几个勾选框。
"""

import secrets_store

S1_HOST = "ccmax.club"
MAIN = "ccmax"            # 原来那一节：参数名保持 ccmax_s1，以前记住的勾选状态、命令行写法都不变
MAIN_PARAM = "ccmax_s1"


def s1_accounts() -> list:
    """配置里启用着的 S1 账号：[{"section": 配置节名, "param": 勾选框参数名, "label": 显示名}]，原来那一节排第一"""
    out = []
    for name, conf in secrets_store.sections("platform.").items():
        kind = ((conf.get("type") or "").split() or [name])[0]
        if kind != "ccmax" or S1_HOST not in (conf.get("base_url") or "").lower():
            continue
        if (conf.get("enabled") or "true").lower() in ("0", "false", "no", "off"):
            continue
        out.append({"section": name, "param": MAIN_PARAM if name == MAIN else f"{MAIN_PARAM}__{name}",
                    "label": (conf.get("label") or name).strip()})
    out.sort(key=lambda a: (a["section"] != MAIN, a["section"]))
    many = len(out) > 1
    for a in out:
        a["label"] = f"ccmax S1（{a['label']}）" if many else "ccmax S1"
    return out


def expand_params(params: list) -> list:
    """把带 "per_account": "s1" 的参数模板展开成每个 S1 账号一个（名字、显示名换成各账号的）；别的参数原样"""
    out = []
    for p in params:
        if p.get("per_account") != "s1":
            out.append(p)
            continue
        accounts = s1_accounts() or [{"param": p["name"], "label": "ccmax S1"}]
        for a in accounts:
            out.append({**{k: v for k, v in p.items() if k != "per_account"}, "name": a["param"],
                        "label": str(p.get("label") or "").replace("ccmax S1", a["label"])})
    return out

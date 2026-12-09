"""命令行：管理员中途失败、后来用「指定管理员 + 从第几步开始」续跑完的队伍，补上收尾。

用法：
    uv run tools/finish_team.py <域名>
订阅流程里管理员某一步失败时，这一队记成 failed、停在第几步；续跑模式（domain_fill 的 admin + start）只做管理员剩下的步骤，
不做收尾。这个工具把收尾补上：
    - 核对：这个域名最近一支队伍是 failed，管理员账号配置里有组织和邀请链接（订阅之后「保存邀请链接」那一步才会写）；
    - 队伍记录改成 subscribed，写上组织、邀请链接；管理员备注改成「管理员·已完成」；管理员窗口开着就关掉；
      这一队的成员代理还在池里的话取走（续跑模式不会自己取）。
之后接着执行两个全局脚本：team_member_proxy（成员代理）、team_members_join（成员加入）。
"""

import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "scripts"))

import step  # noqa: E402
from identity_store import is_running, load_account, set_note  # noqa: E402

RECORD = ROOT / "config" / "domain_flow.json"
ADMIN_DONE_NOTE = "管理员·已完成"


def main():
    domain = sys.argv[1].strip().lower()
    data = json.loads(RECORD.read_text("utf-8"))
    teams = (data.get(domain) or {}).get("teams") or []
    if not teams:
        raise SystemExit(f"{domain} 没有队伍记录")
    team = teams[-1]
    stopped = str(team.get("stopped_at") or "")
    if team.get("status") != "failed":
        raise SystemExit(f"{domain} 最近一支队伍是 {team.get('status')}，不是「管理员中途失败」的情况，没有动")
    name = team["admin"]
    account = load_account(name)
    # 管理员续跑到「保存邀请链接」那一步（订阅之后）才会有这两项：没有就说明还没订阅 / 还没续跑完
    if not (account.get("team_org") and account.get("team_invite_link")):
        raise SystemExit(f"管理员 {name} 的账号配置里没有组织 / 邀请链接：管理员剩下的步骤还没续跑完，没有动")
    team.update(org=account["team_org"], invite_link=account["team_invite_link"],
                invite_expires=account.get("team_invite_expires") or "", status="subscribed",
                resumed=f"停在「{stopped}」，续跑完后 {time.strftime('%Y-%m-%d %H:%M:%S')} 补的收尾")
    team.pop("stopped_at", None)
    tmp = RECORD.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
    os.replace(tmp, RECORD)
    set_note(name, ADMIN_DONE_NOTE)
    # 这一队的成员代理：正常流程是订阅成功时从池里取走的，续跑模式不会取——在这里补上，免得下一队又拿到同一条
    proxy = team.get("member_source_proxy")
    if proxy:
        import member_proxies
        key = member_proxies._key(proxy)
        if any(member_proxies._key(line) == key for line in member_proxies.pool()):
            member_proxies.take(proxy, domain)
            print(f"这一队的成员代理已从池里取走（池里还剩 {len(member_proxies.pool())} 条）", flush=True)
    print(f"已记录：{domain} 最近一队 → subscribed，组织 {team['org']}，席位 {team.get('seats')}，成员 {len(team.get('members') or [])} 个；"
          f"管理员 {name} 备注改成「{ADMIN_DONE_NOTE}」", flush=True)
    if is_running(name):
        try:
            step.run(name, "close_browser", {}, limit=60)
        except SystemExit as e:
            print(f"管理员窗口没关掉：{e}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""按邮箱域名统计身份数，列出身份数超过阈值的域名，并和上次运行的结果对比。

邮箱以每个身份的 account.json 为准，读不到时用目录名兜底。只读身份，不改。
每次运行把全部域名和邮箱存到 logs/domain_count_last.json，下次运行和它对比：
新进名单的域名、掉出名单的域名、名单内身份数有变化的域名（列出新增 / 消失的邮箱）。

用法：
    uv run tools/domain_count.py            # 默认列出超过 8 个身份的域名，并和上次对比
    uv run tools/domain_count.py -n 5       # 超过 5 个
    uv run tools/domain_count.py -e         # 同时列出每个域名下的邮箱
    uv run tools/domain_count.py -o out.txt # 另存一份域名列表（一行一个）
    uv run tools/domain_count.py --no-save  # 只对比，不覆盖上次记录
"""

import argparse
import json
from collections import defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IDENTITIES = ROOT / "identities"
SNAPSHOT = ROOT / "logs" / "domain_count_last.json"


def load_email(d: Path) -> str:
    try:
        email = json.loads((d / "account.json").read_text(encoding="utf-8-sig")).get("email")
        if email:
            return email
    except (OSError, ValueError):
        pass
    return d.name


def scan(root: Path) -> tuple[int, dict[str, list[str]]]:
    dirs = [d for d in root.iterdir() if d.is_dir()]
    by_domain = defaultdict(list)
    for d in dirs:
        email = load_email(d)
        if "@" in email:
            by_domain[email.rsplit("@", 1)[1].lower()].append(email)
    return len(dirs), {k: sorted(v) for k, v in by_domain.items()}


def load_snapshot() -> dict | None:
    try:
        return json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def compare(prev: dict, total: int, by_domain: dict[str, list[str]], n: int):
    old = prev["domains"]
    old_hit = {k for k, v in old.items() if len(v) > n}
    new_hit = {k for k, v in by_domain.items() if len(v) > n}

    print(f"\n===== 和上次对比（上次 {prev['time']}）=====")
    print(f"身份总数: {prev['total']} → {total}（{total - prev['total']:+d}）  "
          f"总域名: {len(old)} → {len(by_domain)}（{len(by_domain) - len(old):+d}）  "
          f">{n} 域名数: {len(old_hit)} → {len(new_hit)}")

    def show_diff(domain):
        before, after = set(old.get(domain, [])), set(by_domain.get(domain, []))
        for e in sorted(after - before):
            print(f"\t+ {e}")
        for e in sorted(before - after):
            print(f"\t- {e}")

    entered = sorted(new_hit - old_hit, key=lambda k: (-len(by_domain[k]), k))
    print(f"\n新进名单（{len(entered)}）:")
    for k in entered:
        print(f"{len(old.get(k, []))} → {len(by_domain[k])}\t{k}")
        show_diff(k)

    left = sorted(old_hit - new_hit)
    print(f"\n掉出名单（{len(left)}）:")
    for k in left:
        print(f"{len(old[k])} → {len(by_domain.get(k, []))}\t{k}")
        show_diff(k)

    changed = sorted((k for k in old_hit & new_hit if old[k] != by_domain[k]),
                     key=lambda k: (-len(by_domain[k]), k))
    print(f"\n名单内有变化（{len(changed)}）:")
    for k in changed:
        print(f"{len(old[k])} → {len(by_domain[k])}\t{k}")
        show_diff(k)


def main():
    ap = argparse.ArgumentParser(description="按邮箱域名统计身份数，并和上次对比")
    ap.add_argument("-n", type=int, default=8, help="列出身份数大于 N 的域名（默认 8）")
    ap.add_argument("-e", "--emails", action="store_true", help="同时列出每个域名下的邮箱")
    ap.add_argument("-o", "--out", help="把域名列表另存到文件")
    ap.add_argument("--no-save", action="store_true", help="只对比，不覆盖上次记录")
    ap.add_argument("--dir", default=str(IDENTITIES), help="身份目录")
    args = ap.parse_args()

    total, by_domain = scan(Path(args.dir))
    hit = sorted(((k, v) for k, v in by_domain.items() if len(v) > args.n),
                 key=lambda kv: (-len(kv[1]), kv[0]))
    print(f"身份总数: {total}  总域名: {len(by_domain)}  "
          f">{args.n} 域名数: {len(hit)}  身份合计: {sum(len(v) for _, v in hit)}")
    for domain, emails in hit:
        print(f"{len(emails)}\t{domain}")
        if args.emails:
            for e in emails:
                print(f"\t{e}")

    prev = load_snapshot()
    if prev:
        compare(prev, total, by_domain, args.n)
    else:
        print("\n没有上次记录，本次结果作为基准保存，下次运行开始对比。")

    if args.out:
        Path(args.out).write_text("".join(f"{k}\n" for k, _ in hit), encoding="utf-8")
        print(f"已写入 {args.out}")

    if not args.no_save:
        SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
        SNAPSHOT.write_text(json.dumps({
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "total": total,
            "domains": by_domain,
        }, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()

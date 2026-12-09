"""生成/更新浏览器磁盘缓存种子 cache_seed/cache2。

思路：注册成功的账号 profile 里已经缓存了 claude.ai 的静态 JS。取**多个账号共有**的那批缓存条目
（Firefox cache2 的 entries 文件名 = 缓存键哈希，跨账号相同 = 同一个 URL+分区的静态资源，与账号无关）
做种子。新身份首次启动时 launch_identity.py 把它拷进 profile，这些 JS 就从本地读、不走代理。

纯文件操作，不开浏览器、不耗代理额度。claude.ai 换构建后，等几个新号注册成功（会缓存新 chunk），重跑本脚本即可。

    uv run warm_cache.py                  # 用共有阈值自动挑，写入种子
    uv run warm_cache.py --min-accounts 4 # 至少出现在 4 个账号里才收进种子
"""

import argparse
import math
import shutil
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
IDENTITIES = HERE / "identities"
SEED = HERE / "cache_seed" / "cache2"
MIN_ENTRIES = 200   # 一个 profile 至少有这么多缓存条目，才算"跑到过 app"、拿来当来源


def sources():
    """可用来源：缓存条目够多的 profile。返回 [(name, entries目录)]。"""
    out = []
    for d in sorted(IDENTITIES.iterdir()):
        entries = d / "profile" / "cache2" / "entries"
        if entries.is_dir():
            n = sum(1 for _ in entries.iterdir())
            if n >= MIN_ENTRIES:
                out.append((d.name, entries, n))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--min-accounts", type=int, default=0, help="至少出现在几个账号里才收进种子（默认按 80% 自动定）")
    ap.add_argument("--max-sources", type=int, default=12, help="最多采样几个账号")
    args = ap.parse_args()

    srcs = sources()[: args.max_sources]
    if len(srcs) < 2:
        print(f"可用来源不足（{len(srcs)} 个，需 ≥2）。先跑成功几个注册，profile 里有缓存了再来。", file=sys.stderr)
        return 1
    print(f"采样 {len(srcs)} 个账号的缓存：")
    for name, _, n in srcs:
        print(f"  {name:<28} {n} 条")

    # 统计每个缓存文件名在多少个账号里出现；大小取各处最大值
    freq = Counter()
    size = {}
    src_of = {}
    for name, entries, _ in srcs:
        for f in entries.iterdir():
            fn = f.name
            freq[fn] += 1
            sz = f.stat().st_size
            if sz >= size.get(fn, 0):
                size[fn] = sz
                src_of[fn] = f   # 从哪个账号拷这份

    n = len(srcs)
    threshold = args.min_accounts or max(2, math.ceil(n * 0.8))
    print(f"\n共有阈值：出现在 ≥{threshold}/{n} 个账号的缓存条目收进种子")
    for k in range(n, 0, -1):
        common = [fn for fn, c in freq.items() if c >= k]
        tot = sum(size[fn] for fn in common)
        mark = "  <= 选这个" if k == threshold else ""
        print(f"  ≥{k}: {len(common):>5} 条, {tot/1024/1024:.1f}MB{mark}")

    keep = [fn for fn, c in freq.items() if c >= threshold]
    if not keep:
        print("没有满足阈值的公共条目，放弃", file=sys.stderr)
        return 1

    # 写种子：只放 entries + 空 doomed，不放 index（Firefox 启动时按需重建；查找是按键哈希直接找文件，不依赖 index）
    if SEED.exists():
        shutil.rmtree(SEED, ignore_errors=True)
    (SEED / "entries").mkdir(parents=True)
    (SEED / "doomed").mkdir(parents=True)
    total = 0
    for fn in keep:
        shutil.copy2(src_of[fn], SEED / "entries" / fn)
        total += size[fn]
    print(f"\n已写入种子 {SEED}")
    print(f"  {len(keep)} 条缓存，{total/1024/1024:.1f}MB —— 每个新身份首次启动拷进去，这批静态 JS 不再走代理下载")
    return 0


if __name__ == "__main__":
    sys.exit(main())

# -*- coding: utf-8 -*-
"""指纹唯一性索引（临时层，不改动 Camoufox 启动 / WebGL 行为）。

索引文件（本机运行时数据，已在 .gitignore）：
    F:\\project\\browser\\config\\fingerprint_index.json

键：SHA256(identities/<name>/fingerprint.json 的原始字节)。
值：使用该哈希的身份名列表。用于创建后查重、以及把已撞车的指纹重抽到不重复为止。

用法（在项目根目录，用项目 .venv 的 Python）：
    python tools/fingerprint_index.py rebuild
    python tools/fingerprint_index.py duplicates
    python tools/fingerprint_index.py regenerate <身份名>
    python tools/fingerprint_index.py check <身份名>

regenerate 只改该身份的 fingerprint.json，不碰 identity.json、group.txt、代理或其他身份。
抽指纹的方式与面板新建身份相同：
    camoufox.fingerprints.generate_fingerprint(os="windows", screen=get_screen_cons(headless=False))
最多重试 10 次，直到新文件哈希不在索引中、也不与其他 fingerprint.json 相同。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Optional

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))

INDEX_PATH = PROJECT / "config" / "fingerprint_index.json"
IDENTITIES_DIR = PROJECT / "identities"
INDEX_VERSION = 1
MAX_RETRIES = 10
DELETING_PREFIX = ".deleting-"


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def iter_identity_dirs():
    if not IDENTITIES_DIR.is_dir():
        return
    for d in IDENTITIES_DIR.iterdir():
        if not d.is_dir():
            continue
        if d.name.startswith(DELETING_PREFIX):
            continue
        yield d


def build_index(progress: bool = True) -> dict:
    by_hash = defaultdict(list)
    by_name = {}
    missing = []
    scanned = 0
    for d in iter_identity_dirs():
        scanned += 1
        fp = d / "fingerprint.json"
        if not fp.is_file():
            missing.append(d.name)
            continue
        digest = sha256_file(fp)
        by_name[d.name] = digest
        by_hash[digest].append(d.name)
        if progress and scanned % 500 == 0:
            print(f"indexed {scanned} dirs...", flush=True)
    index = {
        "version": INDEX_VERSION,
        "algorithm": "sha256",
        "source": "identities/<name>/fingerprint.json raw bytes",
        "index_path": str(INDEX_PATH),
        "updated_at": _now(),
        "identity_dirs_scanned": scanned,
        "fingerprint_count": len(by_name),
        "unique_hash_count": len(by_hash),
        "missing_fingerprint": sorted(missing),
        "by_name": by_name,
        "by_hash": {h: names for h, names in by_hash.items()},
    }
    return index


def duplicate_groups(index: dict) -> list:
    groups = []
    for digest, names in index.get("by_hash", {}).items():
        if len(names) > 1:
            groups.append({"sha256": digest, "names": list(names), "count": len(names)})
    groups.sort(key=lambda g: (-g["count"], g["sha256"]))
    return groups


def save_index(index: dict) -> None:
    INDEX_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = INDEX_PATH.with_suffix(f".{time.time_ns()}.tmp")
    tmp.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(INDEX_PATH)


def load_index() -> dict:
    return json.loads(INDEX_PATH.read_text(encoding="utf-8"))


def occupied_hashes(index: dict, exclude_name: Optional[str] = None) -> set:
    occupied = set()
    for digest, names in index.get("by_hash", {}).items():
        others = [n for n in names if n != exclude_name]
        if others:
            occupied.add(digest)
    return occupied


def regenerate_until_unique(name: str, max_retries: int = MAX_RETRIES, index: Optional[dict] = None) -> dict:
    from camoufox.fingerprints import generate_fingerprint
    from camoufox.utils import get_screen_cons
    from identity_store import OS, _write_json, identity_dir, load_meta, validate_name

    name = validate_name(name)
    load_meta(name)  # 确认身份存在，不改元数据
    d = identity_dir(name)
    target = d / "fingerprint.json"
    if not target.is_file():
        raise FileNotFoundError(f"身份「{name}」没有 fingerprint.json")

    if index is None:
        if INDEX_PATH.is_file():
            index = load_index()
        else:
            index = build_index()

    old_hash = sha256_file(target)
    occupied = occupied_hashes(index, exclude_name=name)
    attempts = []
    last_hash = None

    for i in range(1, max_retries + 1):
        fingerprint = generate_fingerprint(os=OS, screen=get_screen_cons(headless=False))
        tmp = target.with_name(f"fingerprint.{time.time_ns()}.tmp.json")
        try:
            _write_json(tmp, fingerprint)
            new_hash = sha256_file(tmp)
        except Exception:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
            raise
        last_hash = new_hash
        attempts.append({"attempt": i, "sha256": new_hash, "unique": new_hash not in occupied})
        if new_hash in occupied:
            tmp.unlink(missing_ok=True)
            print(f"attempt {i}/{max_retries}: hash already in index, retrying", flush=True)
            continue
        # 唯一：原子替换 fingerprint.json（不碰目录里其它文件）
        target_tmp = target.with_name(f"fingerprint.{time.time_ns()}.replace")
        try:
            tmp.replace(target_tmp)
            target_tmp.replace(target)
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
            if target_tmp.exists() and target_tmp != target:
                # replace 失败时不要留下临时文件；成功则 target_tmp 已不存在
                if target_tmp.exists():
                    target_tmp.unlink(missing_ok=True)
        confirmed = sha256_file(target)
        if confirmed != new_hash:
            raise RuntimeError("写入后哈希与临时文件不一致，已中止")
        # 更新索引中该身份的条目
        by_name = index.setdefault("by_name", {})
        by_hash = index.setdefault("by_hash", {})
        prev = by_name.get(name)
        if prev and prev in by_hash:
            by_hash[prev] = [n for n in by_hash[prev] if n != name]
            if not by_hash[prev]:
                del by_hash[prev]
        by_name[name] = confirmed
        by_hash.setdefault(confirmed, [])
        if name not in by_hash[confirmed]:
            by_hash[confirmed].append(name)
        index["updated_at"] = _now()
        index["fingerprint_count"] = len(by_name)
        index["unique_hash_count"] = len(by_hash)
        save_index(index)
        return {
            "ok": True,
            "name": name,
            "old_sha256": old_hash,
            "new_sha256": confirmed,
            "retries_used": i,
            "max_retries": max_retries,
            "changed": confirmed != old_hash,
            "attempts": attempts,
            "index_path": str(INDEX_PATH),
        }

    raise RuntimeError(
        f"重试 {max_retries} 次后仍未得到唯一指纹（最后一次 {last_hash}），已保留原文件"
    )


def cmd_rebuild(args) -> int:
    index = build_index(progress=not args.quiet)
    save_index(index)
    dups = duplicate_groups(index)
    print(
        json.dumps(
            {
                "index_path": str(INDEX_PATH),
                "updated_at": index["updated_at"],
                "identity_dirs_scanned": index["identity_dirs_scanned"],
                "fingerprint_count": index["fingerprint_count"],
                "unique_hash_count": index["unique_hash_count"],
                "missing_fingerprint_count": len(index["missing_fingerprint"]),
                "duplicate_group_count": len(dups),
                "duplicate_extra_count": sum(g["count"] - 1 for g in dups),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_duplicates(args) -> int:
    index = load_index() if INDEX_PATH.is_file() and not args.rebuild else build_index()
    if args.rebuild:
        save_index(index)
    dups = duplicate_groups(index)
    out = {
        "index_path": str(INDEX_PATH),
        "fingerprint_count": index.get("fingerprint_count"),
        "unique_hash_count": index.get("unique_hash_count"),
        "duplicate_group_count": len(dups),
        "groups": [{"sha256": g["sha256"], "count": g["count"], "names": g["names"]} for g in dups],
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if not dups else 1


def cmd_regenerate(args) -> int:
    index = None
    if INDEX_PATH.is_file() and not args.rebuild_first:
        index = load_index()
    else:
        print("rebuilding index first...", flush=True)
        index = build_index()
        save_index(index)
    result = regenerate_until_unique(args.name, max_retries=args.retries, index=index)
    # 不打印完整 attempts 哈希以外的指纹内容
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cmd_check(args) -> int:
    name = args.name
    d = IDENTITIES_DIR / name
    fp = d / "fingerprint.json"
    if not fp.is_file():
        print(json.dumps({"name": name, "ok": False, "error": "missing fingerprint.json"}, ensure_ascii=False))
        return 1
    digest = sha256_file(fp)
    index = load_index() if INDEX_PATH.is_file() else None
    names = []
    if index:
        names = list(index.get("by_hash", {}).get(digest, []))
        if name not in names:
            # 索引可能过期，以现场扫描同哈希为准
            names = [name]
            for other in iter_identity_dirs():
                if other.name == name:
                    continue
                other_fp = other / "fingerprint.json"
                if other_fp.is_file() and sha256_file(other_fp) == digest:
                    names.append(other.name)
    print(
        json.dumps(
            {
                "name": name,
                "sha256": digest,
                "unique": len(names) <= 1,
                "same_hash_names": names,
                "index_path": str(INDEX_PATH),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if len(names) <= 1 else 1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="指纹唯一性索引（临时层）")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_rebuild = sub.add_parser("rebuild", help="扫描全部身份并写入索引")
    p_rebuild.add_argument("--quiet", action="store_true")
    p_rebuild.set_defaults(func=cmd_rebuild)

    p_dup = sub.add_parser("duplicates", help="列出全文哈希完全重复的组")
    p_dup.add_argument("--rebuild", action="store_true", help="先全量重建再查")
    p_dup.set_defaults(func=cmd_duplicates)

    p_regen = sub.add_parser("regenerate", help="重抽某个身份的 fingerprint.json 直到哈希唯一")
    p_regen.add_argument("name")
    p_regen.add_argument("--retries", type=int, default=MAX_RETRIES)
    p_regen.add_argument("--rebuild-first", action="store_true")
    p_regen.set_defaults(func=cmd_regenerate)

    p_check = sub.add_parser("check", help="查看某身份指纹哈希是否与别人撞车")
    p_check.add_argument("name")
    p_check.set_defaults(func=cmd_check)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as e:
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False), file=sys.stderr)
        raise

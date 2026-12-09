"""卡号管理：订阅流程付款用的卡。面板上能加卡 / 删卡 / 开关 / 改卡信息和余额，流程用的时候自动取一张。

2026-12-01 用户：「弄个卡号管理 可以增减卡 开启关闭 维护卡信息和余额信息 使用时自动获取」。
在这之前卡只有一张，写在 config/secrets.ini 的 [team_billing]（card_number / card_exp / card_cvc），换卡要手改文件。

存在 config/cards.json（.gitignore 里有，不进仓库）。**卡号、CVC 不进日志、不回给页面**：日志只写末 4 位，
页面拿到的是 public() 那一份（没有完整卡号和 CVC），改卡时卡号 / CVC 留空 = 不改。

一张卡：
    id          随机编号（流程、脚本之间传的就是它，不传卡号）
    label       备注（哪张卡、谁的，随便写）
    number / exp / cvc   卡号（纯数字）/ 有效期 MM/YY / 安全码
    enabled     开着才会被取用
    balance     余额（美元）；None = 没填，不按余额挑
    spent / used / last_used / history   流程扣款成功后记的：累计花了多少、用了几次、最后一次、最近 50 笔

取卡（pick）：按列表里的顺序，第一张「开着、没过期、余额够这次要付的（没填余额的不看余额）」的。
扣款成功后调 charge：余额减掉实付的（没填余额的不减），记一笔。余额是自己记的账，不是从发卡方查的，要对一下再填。

卡号管理里一张卡都没有时（managed() 是 False），付款页照旧用 [team_billing] 里那张，行为和以前完全一样。
姓名、账单地址还是在 [team_billing] 里，所有卡共用。
"""

import json
import os
import re
import threading
import time
import uuid
from pathlib import Path

FILE = Path(__file__).resolve().parent / "config" / "cards.json"
HISTORY_KEEP = 50
_lock = threading.RLock()


class CardError(ValueError):
    pass


def _load() -> list:
    try:
        data = json.loads(FILE.read_text("utf-8"))
    except (OSError, ValueError):
        return []
    return [c for c in data if isinstance(c, dict) and c.get("id")] if isinstance(data, list) else []


def _save(cards: list) -> None:
    FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(f".{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(json.dumps(cards, ensure_ascii=False, indent=1), "utf-8")
    for _ in range(20):                      # Windows 上别的进程正在读时 replace 偶尔被拒绝，重试几次
        try:
            os.replace(tmp, FILE)
            return
        except PermissionError:
            time.sleep(0.05)
    os.replace(tmp, FILE)


def _digits(value) -> str:
    return re.sub(r"\D", "", str(value or ""))


def _clean_number(value) -> str:
    number = _digits(value)
    if not 12 <= len(number) <= 19:
        raise CardError("卡号要 12~19 位数字")
    return number


def _clean_exp(value) -> str:
    """有效期统一成 MM/YY。各家给卡的写法不一样，常见的都认（12-01 用户：「有效期那里需要优化一下」）：
    08/29、8/29、0829、829、08/2029、082029、2029/08、2029-8、202908、08|2029、「08 月 29 年」这种中间夹字的也行"""
    bad = CardError("有效期认不出来：写成 月/年 就行，例如 08/29、8/2029、2029-08")
    parts = re.findall(r"\d+", str(value or ""))
    if len(parts) == 1:
        d = parts[0]
        if len(d) == 3:                                   # 829
            month, year = d[:1], d[1:]
        elif len(d) == 4:                                 # 0829
            month, year = d[:2], d[2:]
        elif len(d) == 5:                                 # 82029
            month, year = d[:1], d[1:]
        elif len(d) == 6:                                 # 082029 或 202908：先按 月在前 读，月份不对再按 年在前
            month, year = (d[:2], d[2:]) if 1 <= int(d[:2]) <= 12 else (d[4:], d[:4])
        else:
            raise bad
    elif len(parts) >= 2:
        year_at = next((i for i, p in enumerate(parts) if len(p) == 4), None)
        if year_at == 0:                                  # 2029/08、2029-08-31
            year, month = parts[0], parts[1]
        elif year_at is not None:                         # 08/2029、08/31/2029
            month, year = parts[0], parts[year_at]
        else:                                             # 08/29
            month, year = parts[0], parts[1]
    else:
        raise bad
    if not (1 <= len(month) <= 2 and len(year) in (2, 4) and 1 <= int(month) <= 12):
        raise bad
    return f"{int(month):02d}/{year[-2:]}"


def _clean_cvc(value) -> str:
    cvc = _digits(value)
    if len(cvc) not in (3, 4):
        raise CardError("安全码（CVC）要 3 或 4 位数字")
    return cvc


def _clean_balance(value):
    """余额：空着 = None（不按余额挑）；否则是不小于 0 的数"""
    if value is None or str(value).strip() == "":
        return None
    try:
        amount = round(float(str(value).replace(",", "").replace("$", "").strip()), 2)
    except ValueError:
        raise CardError("余额要填数字（美元），不知道就留空") from None
    if amount < 0:
        raise CardError("余额不能是负数")
    return amount


def expired(card: dict, now=None) -> bool:
    """有效期那个月过完了才算过期"""
    d = _digits(card.get("exp"))
    if len(d) != 4:
        return False
    t = time.localtime(now)
    return (2000 + int(d[2:]), int(d[:2])) < (t.tm_year, t.tm_mon)


def expiring(card: dict, now=None) -> bool:
    """这个月或者下个月到期（还没过期）：面板上提醒一下"""
    d = _digits(card.get("exp"))
    if len(d) != 4 or expired(card, now):
        return False
    t = time.localtime(now)
    return (2000 + int(d[2:])) * 12 + int(d[:2]) - (t.tm_year * 12 + t.tm_mon) <= 1


def last4(card: dict) -> str:
    return _digits(card.get("number"))[-4:]


def describe(card: dict) -> str:
    """日志里怎么称呼这张卡：备注 + 末 4 位（不带完整卡号）"""
    label = (card.get("label") or "").strip()
    return (f"{label}（末 4 位 {last4(card)}）" if label else f"末 4 位 {last4(card)}")


def public(card: dict) -> dict:
    """给页面看的：没有完整卡号、没有 CVC"""
    return {"id": card["id"], "label": card.get("label") or "", "last4": last4(card), "digits": len(_digits(card.get("number"))),
            "exp": card.get("exp") or "", "has_cvc": bool(card.get("cvc")), "enabled": bool(card.get("enabled", True)),
            "expired": expired(card), "expiring": expiring(card), "balance": card.get("balance"), "spent": round(float(card.get("spent") or 0), 2),
            "used": int(card.get("used") or 0), "last_used": card.get("last_used") or "",
            "history": list(card.get("history") or [])[-HISTORY_KEEP:], "created": card.get("created") or "",
            "problem": card.get("problem") or "", "today": paid_today(card), "daily_max": DAILY_MAX, "free_at": free_at(card)}


def list_public() -> list:
    with _lock:
        close_empty()          # 12-07 门槛从 0 改成 LOW_BALANCE 之前就开着的低余额卡，面板一看就关上
        return [public(c) for c in _load()]


def managed() -> bool:
    """卡号管理里有没有卡。一张都没有 = 没在用这个功能，付款页照旧用 config/secrets.ini 的 [team_billing]"""
    with _lock:
        return bool(_load())


def get(card_id: str):
    """完整的一张卡（带卡号和 CVC，只给填卡的脚本用，别打印）；没有返回 None"""
    with _lock:
        return next((dict(c) for c in _load() if c["id"] == card_id), None)


def add(data: dict) -> dict:
    card = {"id": uuid.uuid4().hex[:10], "label": str(data.get("label") or "").strip()[:60],
            "number": _clean_number(data.get("number")), "exp": _clean_exp(data.get("exp")), "cvc": _clean_cvc(data.get("cvc")),
            "enabled": bool(data.get("enabled", True)), "balance": _clean_balance(data.get("balance")),
            "spent": 0.0, "used": 0, "last_used": "", "history": [], "created": time.strftime("%Y-%m-%d %H:%M:%S")}
    with _lock:
        cards = _load()
        if any(c.get("number") == card["number"] for c in cards):
            raise CardError(f"这张卡已经有了（末 4 位 {card['number'][-4:]}）")
        _close_if_empty(card)          # 余额一开始就不到 LOW_BALANCE：加进来就是关着的
        cards.append(card)
        _save(cards)
    return public(card)


LINE_SPLIT = re.compile(r"\s*[|｜,，;；\t]\s*")      # 一行里各项之间的分隔：竖线（半角 / 全角）、逗号、分号、Tab


def parse_line(line: str) -> dict:
    """批量添加的一行 → {"number", "exp", "cvc"}，认不出来抛 CardError。
    12-05 用户给的格式是「卡号｜MM/YY｜CVC」（全角竖线）；也认「卡号|月|年|CVC」（月、年分开两项）、逗号 / Tab 分隔，
    都没有分隔符时按空格分。规则：第一项是卡号，最后一项是 CVC，中间的合起来当有效期"""
    text = line.strip()
    parts = [p for p in LINE_SPLIT.split(text) if p.strip()]
    if len(parts) < 3:
        parts = text.split()
    if not 3 <= len(parts) <= 4:
        raise CardError("认不出来：一行写成 卡号｜有效期｜安全码")
    return {"number": _clean_number(parts[0]), "exp": _clean_exp("/".join(parts[1:-1])), "cvc": _clean_cvc(parts[-1])}


def add_many(text: str, label: str = "", balance=None, enabled: bool = True) -> dict:
    """批量加卡：一行一张（格式见 parse_line），空行跳过。备注、余额每张都用同一个。
    能加的都加上，认不出来的、已经有了的跳过并报出来（只报第几行和末 4 位，不带完整卡号）。
    返回 {"added": [public…], "skipped": [{"line": 行号, "last4": 末4位或'', "why": 原因}]}"""
    balance = _clean_balance(balance)
    added, skipped, fresh = [], [], []
    with _lock:
        cards = _load()
        have = {c.get("number") for c in cards}
        for no, line in enumerate(str(text or "").splitlines(), 1):
            if not line.strip():
                continue
            try:
                got = parse_line(line)
            except CardError as e:
                digits = _digits((LINE_SPLIT.split(line.strip()) or [""])[0])
                skipped.append({"line": no, "last4": digits[-4:] if len(digits) >= 12 else "", "why": str(e)})
                continue
            if got["number"] in have:
                skipped.append({"line": no, "last4": got["number"][-4:], "why": "这张卡已经有了"})
                continue
            have.add(got["number"])
            card = {"id": uuid.uuid4().hex[:10], "label": str(label or "").strip()[:60], **got, "enabled": bool(enabled),
                    "balance": balance, "spent": 0.0, "used": 0, "last_used": "", "history": [],
                    "created": time.strftime("%Y-%m-%d %H:%M:%S")}
            _close_if_empty(card)
            fresh.append(card)
            added.append(public(card))
        if fresh:
            _save(cards + fresh)
    return {"added": added, "skipped": skipped}


def update(card_id: str, data: dict) -> dict:
    """改一张卡。只改 data 里给了的；卡号、CVC 给的是空的 = 不改（页面上不回显这两项）"""
    with _lock:
        cards = _load()
        card = next((c for c in cards if c["id"] == card_id), None)
        if card is None:
            raise CardError("没有这张卡（可能已经删了）")
        if "label" in data:
            card["label"] = str(data.get("label") or "").strip()[:60]
        if str(data.get("number") or "").strip():
            number = _clean_number(data["number"])
            if any(c.get("number") == number and c["id"] != card_id for c in cards):
                raise CardError(f"另一张卡已经是这个卡号了（末 4 位 {number[-4:]}）")
            card["number"] = number
        if "exp" in data and str(data.get("exp") or "").strip():
            card["exp"] = _clean_exp(data["exp"])
        if str(data.get("cvc") or "").strip():
            card["cvc"] = _clean_cvc(data["cvc"])
        if "balance" in data:
            card["balance"] = _clean_balance(data.get("balance"))
            if low_closed(card) and (card["balance"] is None or card["balance"] >= LOW_BALANCE):
                # 因为余额不足被自动关掉的卡，把余额改到 LOW_BALANCE 以上了（或者清空不按余额算）：自动重新开起来
                card["enabled"] = True
                card.pop("problem", None)
            elif "enabled" not in data:
                _close_if_empty(card)          # 手动把余额改到 LOW_BALANCE 以下：也关掉
        if "enabled" in data:
            want = bool(data.get("enabled"))
            balance = card.get("balance")
            if want and balance is not None and float(balance) < LOW_BALANCE:
                raise CardError(f"这张卡余额 ${float(balance):.2f}，不到 ${LOW_BALANCE}，不能开（先把余额改对）")
            card["enabled"] = want
            if card["enabled"]:
                card.pop("problem", None)          # 重新开起来 = 问题处理过了，把「拒付」的标记去掉
        _save(cards)
        return public(card)


def delete(card_id: str) -> bool:
    with _lock:
        cards = _load()
        left = [c for c in cards if c["id"] != card_id]
        if len(left) == len(cards):
            return False
        _save(left)
        return True


def move(card_id: str, step: int) -> None:
    """往前（step = -1）/ 往后（+1）挪一位。取卡是按列表顺序来的，排前面的先用"""
    with _lock:
        cards = _load()
        i = next((k for k, c in enumerate(cards) if c["id"] == card_id), None)
        if i is None:
            raise CardError("没有这张卡（可能已经删了）")
        j = max(0, min(len(cards) - 1, i + int(step)))
        cards.insert(j, cards.pop(i))
        _save(cards)


DAILY_MAX = 16    # 每张卡滚动 24 小时内最多付成这么多笔（12-07 用户：「把卡使用限制从8改成16」；原来是 7，
                  # 12-02 用户定的「滚动的7笔 24小时周期」，起因：9546、5542、4790 三张都是正好付成 8 笔后第 9 笔被拒，隔多久都一样）
DAILY_WINDOW = 24 * 3600


def _paid_times(card: dict, now=None) -> list:
    """这张卡最近 24 小时里付成的每一笔的时间（秒），从早到晚"""
    now = time.time() if now is None else now
    out = []
    for h in card.get("history") or []:
        if float(h.get("amount") or 0) <= 0:
            continue
        try:
            at = time.mktime(time.strptime(str(h.get("at") or ""), "%Y-%m-%d %H:%M:%S"))
        except ValueError:
            continue
        if now - DAILY_WINDOW < at <= now + 60:
            out.append(at)
    return sorted(out)


def paid_today(card: dict, now=None) -> int:
    """这张卡最近 24 小时（滚动，不是按自然日）已经付成了几笔"""
    return len(_paid_times(card, now))


def free_at(card: dict, now=None) -> str:
    """到上限的卡什么时候能再付一笔：最近 DAILY_MAX 笔里最早那笔满 24 小时的时刻；没到上限返回 ''"""
    times = _paid_times(card, now)
    if len(times) < DAILY_MAX:
        return ""
    return time.strftime("%m-%d %H:%M", time.localtime(times[-DAILY_MAX] + DAILY_WINDOW))


def usable(card: dict, amount: float = 0, pending: int = 0) -> str:
    """这张卡现在能不能用来付 amount 美元。能用返回 ''，不能用返回原因。
    pending = 别的队已经占着这张卡、还没付完的笔数（算进当天的笔数里）"""
    if not card.get("enabled", True):
        problem = card.get("problem") or ""
        return f"关着（余额不到 ${LOW_BALANCE}）" if low_closed(card) else "关着（被拒付过）" if problem else "关着"
    if expired(card):
        return f"过期了（{card.get('exp')}）"
    if not (card.get("number") and card.get("exp") and card.get("cvc")):
        return "卡的信息没填全"
    today = paid_today(card)
    if today + max(0, int(pending)) >= DAILY_MAX:
        when = free_at(card)
        return (f"最近 24 小时已经付了 {today} 笔" + (f"、还有 {pending} 笔正在付" if pending else "")
                + f"，到 24 小时 {DAILY_MAX} 笔的上限了" + (f"（{when} 之后能再付）" if when else ""))
    balance = card.get("balance")
    if balance is not None and amount and float(balance) + 1e-9 < float(amount):
        return f"余额 ${float(balance):.2f} 不够付 ${float(amount):.2f}"
    return ""


def pick(amount: float = 0, held: dict = None):
    """取一张能付 amount 美元的卡（完整的，带卡号）：按列表顺序第一张能用的；没有返回 None。
    held = {卡的编号: 别的队已经占着、还没扣的钱}：几队同时做时，余额要先把这些扣出去再看够不够"""
    held = held or {}

    def left(c):
        if c.get("balance") is None or not held.get(c["id"]):
            return c
        return {**c, "balance": round(float(c["balance"]) - float(held[c["id"]]), 2)}

    def pending(c):
        # 占着的钱折成笔数：每一队占的就是这次要付的金额（占着的不是整数倍时往上取）
        money = float(held.get(c["id"]) or 0)
        return 0 if money <= 0 else (1 if not amount else int(-(-money // float(amount))))

    with _lock:
        close_empty()
        return next((dict(c) for c in _load() if not usable(left(c), amount, pending(c))), None)


def why_none(amount: float = 0) -> str:
    """pick 取不到卡时给人看的原因：每张卡为什么不能用"""
    with _lock:
        cards = _load()
    if not cards:
        return "卡号管理里一张卡都没有"
    return "；".join(f"{describe(c)}：{usable(c, amount)}" for c in cards)


def decline(card_id: str, reason: str) -> dict:
    """付款时这张卡被拒了（余额 / 额度不够、发卡方拒绝…）：关掉它、记下原因，流程接着换下一张
    （12-01 第一次真用就碰上：末 4 位 3507 那张填的余额 $2000，实际已经刷不出来了）。
    余额不动——这里记的本来就对不上了，等人核对后改。在面板上把它重新开起来时原因会清掉。返回 public 的那一份"""
    with _lock:
        cards = _load()
        card = next((c for c in cards if c["id"] == card_id), None)
        if card is None:
            return {}
        card["enabled"] = False
        card["problem"] = f"{time.strftime('%m-%d %H:%M')} 被拒付，已自动关掉：{str(reason or '')[:160]}"
        _save(cards)
        return public(card)


def afford(amount: float, times: int) -> tuple:
    """开始之前自检用（12-01 用户：「参数设置后需要自检 席位和数量 对开启的卡的余额是否满足」）：
    每次付 amount 美元、连着付 times 次，现在这些卡够付几次。和真跑时一样的取法（每次从上往下取第一张能用的、
    付完余额减掉），只是在这里算，不动文件。返回 (够付几次, 每张卡的说明)"""
    with _lock:
        cards = _load()
    left = {c["id"]: c.get("balance") for c in cards}
    paid = {c["id"]: 0 for c in cards}
    done = 0
    for _ in range(max(0, int(times))):
        hit = next((c for c in cards if not usable({**c, "balance": left[c["id"]]}, amount, paid[c["id"]])), None)
        if hit is None:
            break
        if left[hit["id"]] is not None:
            left[hit["id"]] = round(float(left[hit["id"]]) - float(amount), 2)
        paid[hit["id"]] += 1
        done += 1
    lines = []
    for c in cards:
        off = usable(c, 0, paid[c["id"]] - 1 if paid[c["id"]] else 0)    # 关着 / 过期 / 信息不全 / 今天笔数到上限
        if off:
            lines.append(f"{describe(c)}：{off}，不算")
        elif c.get("balance") is None:
            lines.append(f"{describe(c)}：余额没填，不按余额算" + (f"，付 {paid[c['id']]} 次" if paid[c["id"]] else ""))
        else:
            lines.append(f"{describe(c)}：余额 ${float(c['balance']):.2f}，付 {paid[c['id']]} 次"
                         + (f"后剩 ${left[c['id']]:.2f}" if paid[c["id"]] else ""))
    return done, lines


def charge(card_id: str, amount: float, note: str = "") -> dict:
    """扣款成功后记账：余额减掉 amount（没填余额的不减，减到 0 为止不记负数），累计、次数、最近一笔都记上。
    返回 public 的那一份；这张卡已经不在了返回 {}"""
    amount = round(float(amount or 0), 2)
    with _lock:
        cards = _load()
        card = next((c for c in cards if c["id"] == card_id), None)
        if card is None:
            return {}
        if card.get("balance") is not None:
            card["balance"] = round(max(0.0, float(card["balance"]) - amount), 2)
        card["spent"] = round(float(card.get("spent") or 0) + amount, 2)
        card["used"] = int(card.get("used") or 0) + 1
        card["last_used"] = time.strftime("%Y-%m-%d %H:%M:%S")
        card["history"] = (list(card.get("history") or [])
                           + [{"at": card["last_used"], "amount": amount, "note": str(note or "")[:120],
                               "balance": card.get("balance")}])[-HISTORY_KEEP:]
        _close_if_empty(card)
        _save(cards)
        return public(card)


# 余额低于这个数（美元）就自动关卡。12-01 是记到 0 才关（用户：「刚刚3184用完了 余额为0 没有自动关闭」）；
# 12-07 用户改成：「卡管理 当余额小于25时 就关闭」
LOW_BALANCE = 25
EMPTY_MARK = "余额不足"
_OLD_EMPTY_MARK = "余额用完"          # 12-07 之前自动关掉的卡 problem 里写的是这个


def low_closed(card: dict) -> bool:
    """是不是因为余额不足被自动关掉的（不是拒付、不是手动关的）"""
    problem = card.get("problem") or ""
    return EMPTY_MARK in problem or _OLD_EMPTY_MARK in problem


def _close_if_empty(card: dict) -> bool:
    """余额记到 LOW_BALANCE 以下了：自动关掉。没填余额的不管。返回这次关没关。
    之后在面板上把余额改到 LOW_BALANCE 以上，会自动重新开起来（见 update）"""
    balance = card.get("balance")
    if balance is None or float(balance) >= LOW_BALANCE or not card.get("enabled", True):
        return False
    card["enabled"] = False
    card["problem"] = f"{time.strftime('%m-%d %H:%M')} {EMPTY_MARK}（余额 ${float(balance):.2f}，不到 ${LOW_BALANCE}），已自动关掉"
    return True


def close_empty() -> list:
    """把现在余额已经不到 LOW_BALANCE、还开着的卡都关掉，返回关掉的那些的说明"""
    with _lock:
        cards = _load()
        closed = [describe(c) for c in cards if _close_if_empty(c)]
        if closed:
            _save(cards)
        return closed


# ---------------- 扣款总账（12-01 用户：「总的卡扣款信息做好记录 哪个账号 消费多少」） ----------------
# 每一次订阅付款（成功的、被拒的）记一行，存在 config/card_ledger.jsonl（一行一条 JSON，只往后加）。
# 和上面每张卡自己的 history 不一样：这里是总账，不管用的是卡号管理里的卡还是 [team_billing] 里那张都记，
# 卡删了记录也还在。只记末 4 位，不记完整卡号。
#   at 时间 / last4 卡末 4 位 / label 卡的备注 / card_id 卡号管理里的编号（没有是空）
#   account 付款的账号（管理员邮箱）/ domain 域名 / org 组织 / seats 席位说明
#   amount 扣了多少美元（被拒的是 0）/ status paid 或 declined / note 备注（被拒的原因、补录的来源）
LEDGER = Path(__file__).resolve().parent / "config" / "card_ledger.jsonl"
_ledger_lock = threading.Lock()


def record_payment(entry: dict) -> dict:
    """往总账里加一行。出错不抛（记账不能影响流程），返回写进去的那一行"""
    row = {"at": entry.get("at") or time.strftime("%Y-%m-%d %H:%M:%S"),
           "last4": str(entry.get("last4") or "")[-4:], "label": str(entry.get("label") or "")[:60],
           "card_id": str(entry.get("card_id") or ""), "account": str(entry.get("account") or ""),
           "domain": str(entry.get("domain") or ""), "org": str(entry.get("org") or ""),
           "seats": str(entry.get("seats") or ""), "amount": round(float(entry.get("amount") or 0), 2),
           "status": entry.get("status") or "paid", "note": str(entry.get("note") or "")[:200]}
    try:
        with _ledger_lock:
            LEDGER.parent.mkdir(parents=True, exist_ok=True)
            with LEDGER.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass
    return row


def ledger() -> list:
    """总账里所有的行，按时间从早到晚"""
    rows = []
    try:
        with _ledger_lock:
            text = LEDGER.read_text("utf-8")
    except OSError:
        return rows
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("at"):
            rows.append(row)
    rows.sort(key=lambda r: r["at"])
    return rows


def ledger_summary(rows: list) -> list:
    """按卡汇总：[{last4, label, paid 成功几笔, amount 合计, declined 被拒几次, first, last}]，按第一次用的时间排"""
    cards = {}
    for r in rows:
        c = cards.setdefault(r.get("last4") or "?", {"last4": r.get("last4") or "?", "label": "", "paid": 0, "amount": 0.0,
                                                    "declined": 0, "first": r["at"], "last": r["at"]})
        c["label"] = r.get("label") or c["label"]
        c["last"] = max(c["last"], r["at"])
        if r.get("status") == "paid":
            c["paid"] += 1
            c["amount"] = round(c["amount"] + float(r.get("amount") or 0), 2)
        else:
            c["declined"] += 1
    return sorted(cards.values(), key=lambda c: c["first"])

"""用户名、域名生成：身份名就是邮箱（随机用户名@随机域名），面板随机生成、批量注册、手动补域名都用这里。

- 域名来自 config/domains.txt（一行一个，# 注释），改完即时生效。
- 用户名用常见英文名 + 10 种格式等概率组合（john.smith / jsmith / john_smith88 …），尽量像真人邮箱。
"""

import random
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
DOMAINS_FILE = HERE / "config" / "domains.txt"
DEFAULT_DOMAIN = "qzft1q.shop"

# 域名"不放回"抽取：把所有域名打乱放进池子，每次取走一个；池子空了再从文件重新加载。
# 这样几百个域名能均匀轮到、短期不重复，重新加载时也会读到文件里新加的域名。
_pool = []
_pool_lock = threading.Lock()

# 常见英文名，批量注册时随机组合，别太扎眼
FIRST_NAMES = (
    "james john robert michael william david richard joseph thomas charles daniel matthew anthony mark donald "
    "steven paul andrew joshua kevin brian george timothy ronald jason edward jeffrey ryan jacob gary nicholas "
    "eric jonathan stephen larry justin scott brandon frank benjamin gregory samuel raymond patrick alexander jack "
    "mary patricia jennifer linda elizabeth barbara susan jessica sarah karen nancy lisa margaret betty sandra "
    "ashley kimberly emily donna michelle carol amanda dorothy melissa deborah stephanie rebecca laura sharon cynthia "
    "emma olivia ava sophia isabella mia amelia harper evelyn abigail ella grace chloe lily hannah nora lucas henry "
    "owen ethan mason logan aiden lucy noah liam elijah oliver"
).split()

LAST_NAMES = (
    "smith johnson williams brown jones garcia miller davis rodriguez martinez hernandez lopez gonzalez wilson "
    "anderson thomas taylor moore jackson martin lee perez thompson white harris sanchez clark ramirez lewis "
    "robinson walker young allen king wright scott torres nguyen hill flores green adams nelson baker hall rivera "
    "campbell mitchell carter roberts gomez phillips evans turner diaz parker cruz edwards collins reyes stewart "
    "morris morales murphy cook rogers gutierrez ortiz morgan cooper peterson bailey reed kelly howard ramos price "
    "bennett wood barnes ross henderson coleman jenkins perry powell long patterson hughes washington butler foster"
).split()


def domains() -> list[str]:
    """域名文件里的所有域名；读不到或为空时退回默认域名。"""
    try:
        lines = DOMAINS_FILE.read_text("utf-8").splitlines()
    except OSError:
        return [DEFAULT_DOMAIN]
    out = [line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")]
    return out or [DEFAULT_DOMAIN]


def random_domain() -> str:
    """随机取一个域名，不放回：取走一个，直到取完才重新加载文件。多线程安全。"""
    with _pool_lock:
        if not _pool:
            _pool.extend(domains())      # 池子空了，重新读文件（会读到新加的域名）
            random.shuffle(_pool)
        return _pool.pop()


def random_email() -> str:
    """随机邮箱 = 随机用户名@随机域名。身份名就是它（用户名就是邮箱，邮箱就是用户名）。"""
    return f"{random_username()}@{random_domain()}"


def random_username() -> str:
    """随机一个像真人的用户名：10 种格式等概率（每种 1/10）。都是小写字母/数字/点/下划线，可当邮箱本地部分。"""
    f = random.choice(FIRST_NAMES)
    l = random.choice(LAST_NAMES)
    n2 = random.randint(1, 99)
    n3 = random.randint(1, 999)
    yy = random.randint(70, 99)        # 像出生年份
    formats = [
        f"{f}.{l}",
        f"{f}{l}",
        f"{f}_{l}",
        f"{f}.{l}{n2}",
        f"{f}{l}{n3}",
        f"{f[0]}{l}",                  # 首字母 + 姓
        f"{f}.{l[0]}",                 # 名 + 姓首字母
        f"{f}{n2}",
        f"{f}.{l}{yy}",
        f"{f}_{l}{n2}",
    ]
    return random.choice(formats)

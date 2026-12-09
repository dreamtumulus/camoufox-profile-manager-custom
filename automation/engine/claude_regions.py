"""Claude supported locations, checked 2026-11-02.
Source: https://support.claude.com/en/articles/8461763-where-can-i-access-claude
Article dated March 16, 2026. Do not use the Nov 12 policy before its effective date.
Herzegovina is an alias of Bosnia and Herzegovina; Mariana Islands maps to MP.
ISO GB is sent as UK to the existing proxy provider.
"""
import random
import re
from urllib.parse import quote, unquote, urlsplit

from identity_store import normalize_proxy

SOURCE_URL = "https://support.claude.com/en/articles/8461763-where-can-i-access-claude"
CHECKED_ON = "2026-11-02"
SUPPORTED_COUNTRIES = frozenset("""
AL DZ AD AO AG AR AM AU AT AZ BS BH BD BB BE BZ BJ BT BO BA BW BR BN BG BF BI
KH CM CA CV TD CL CO KM CG CR HR CZ DK DJ DM DO TL EC EG SV GQ EE SZ FJ FI FR
GA GM GE DE GH GR GD GT GN GW GY HT HN HU IS IN ID IQ IE IL IT CI JM JP JO KZ
KE KI KW KG LA LV LB LS LR LI LT LU MG MW MY MV MT MP MH MR MU MX FM MD MC MN
ME MA MZ NA NR NP NL NZ NE NG MK NO OM PK PW PS PA PG PY PE PH PL PT QA CY RO
RW KN LC VC WS SM ST SA SN RS SC SL SG SK SI SB ZA KR ES LK SR SE CH TW TJ TZ
TH TG TO TT TN TR TM TV UG UA AE GB US UY UZ VU VA VN ZM ZW
""".split())
# miyaip 用 g-US / sid-123（下划线分隔）；starryproxy 用 area-us / sessID-xxx（连字符分隔，国家小写）
_G = re.compile(r"(^|[_-])(g-|area-)([A-Za-z]{2}|\{country\})(?=$|[_-])", re.I)
_SID = re.compile(r"(^|[_-])(sid-|sessID-)([A-Za-z0-9]+)(?=$|[_-])", re.I)
# 新身份代理：国家写死 US，as.miyaip.online 网关换成固定 IP（端口、凭据不变）
FIXED_COUNTRY = "US"
HOST_REPLACE = {"as.miyaip.online": "179.253.232.20"}


def supported_region(region):
    code = (region or "").upper()
    return ("GB" if code == "UK" else code) in SUPPORTED_COUNTRIES


def random_proxy(template, rotate_country=True):
    """只改凭据里的 g/sid（或 area/sessID）：sid 随机，国家固定为 FIXED_COUNTRY（US）；host 按 HOST_REPLACE 换。
    模板没有 g 参数时保留原路由；也支持 {country}/{rand} 占位符。
    """
    if not template:
        return ""
    sid = str(random.randint(100000, 999999))
    country = FIXED_COUNTRY
    value = template.replace("{rand}", sid).replace("{country}", country)
    # host:port:user:password 中密码可能含 @，先辨别该格式，避免误判成 user:password@host。
    if "://" not in value and re.match(r"^[^:@/]+:\d+:[^:]+:", value):
        host, port, user, password = value.split(":", 3)
        value = f"http://{quote(user, safe='')}:{quote(password, safe='')}@{host}:{port}"
    normalized = normalize_proxy(value)
    parts = urlsplit(normalized)
    credentials = []
    for encoded in (parts.username, parts.password):
        text = unquote(encoded or "")
        text = _SID.sub(lambda m: m[1] + m[2] + sid, text)
        if rotate_country:
            text = _G.sub(lambda m: m[1] + m[2] + (country.lower() if m[2].lower() == "area-" else country), text)
        credentials.append(quote(text, safe=""))
    auth = credentials[0] + ":" + credentials[1] + "@" if parts.username else ""
    host = HOST_REPLACE.get(parts.hostname, parts.hostname)
    return f"{parts.scheme}://{auth}{host}:{parts.port}"

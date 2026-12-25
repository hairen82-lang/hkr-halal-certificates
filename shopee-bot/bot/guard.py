"""发送前的硬性检查。这里是代码规则，不靠 AI 判断。"""
import re
import unicodedata

# 讲价、退款、退货、投诉、改地址、取消：买家一提到就转人工，连 Claude 都不问。
# 宁可多转，不可漏转。
SENSITIVE = {
    "退款/退货": r"退款|退钱|退錢|退货|退貨|想退|要退|可以退|能退|换货|換貨|\brefund|\breturn(?:s|ed|ing)?\b"
                 r"|money back|\bpulang(?:kan)?\b|bayar balik|\btukar barang",
    "取消订单": r"取消|\bcancel|\bbatal",
    "改地址/改单": r"[改换換]\S{0,4}地址|地址\S{0,4}(?:错|錯|改|换|換)|改单|改單"
                   r"|(?:change|wrong|update|edit)\b.{0,20}\baddress|address.{0,12}wrong"
                   r"|(?:tukar|ubah|salah).{0,15}alamat|alamat.{0,12}salah|change.{0,12}order|tukar order",
    "投诉": r"投诉|投訴|举报|舉報|不满意|不滿意|骗|騙|差评|差評|\bcomplain|\bscam|\breport\b|bad review"
            r"|\badu(?:an)?\b|\btipu|tak puas hati",
    "讲价": r"便宜(?:一)?[点點些]|算便宜|便宜.{0,2}吗|减价|減價|讲价|講價|议价|\bnego|best price|cheaper|less price"
            r"|(?:boleh|blh|leh) kurang(?! manis)|kurang (?:sikit|harga)|murah (?:sikit|lagi)",
    "货损/少货": r"坏了|壞了|破了|漏了|少了|寄错|寄錯|送错|送錯|发错|發錯|\bdamaged?\b|\bbroken\b|\bmissing\b|wrong item"
                 r"|\brosak|\bpecah|\bbocor|barang kurang|tak cukup|salah barang",
}
_SENSITIVE = {k: re.compile(v, re.I) for k, v in SENSITIVE.items()}

_SHOPEE_LINK = re.compile(r"https?://(?:www\.)?shopee\.com\.my(?=[/?\s]|$)\S*", re.I)
_OFF_PLATFORM = [
    ("外部链接", re.compile(
        r"https?://|www\.|\b[a-z0-9-]+\.(?:com|net|org|my|sg|me|co|io|ly|link|shop|store|site|online|app|biz|info|cc)\b", re.I)),
    ("站外联系方式", re.compile(
        r"whats\s*app|what'?s\s*app|\bwasap|\bws\s?app|wa\.me|we\s*chat|微信|telegram|facebook|\bfb\b|instagram|\big\b"
        r"|messenger|e-?mail|邮箱|郵箱|电邮|電郵|\bemel\b|@", re.I)),
    ("电话", re.compile(
        r"打电话|打電話|致电|致電|电话|電話|手机号|\bcall (?:us|me)\b|\bphone\b|\btelefon|\bhotline"
        r"|(?<!\d)(?:\+?6[05][\s-]?|0)\d(?:[\s-]?\d){6,9}(?!\d)", re.I)),
    ("站外付款", re.compile(r"银行户口|銀行戶口|转账|轉賬|bank (?:transfer|account|in)|akaun bank|touch ?n ?go|duitnow", re.I)),
]

_ZH = {c: i for i, c in enumerate("零一二三四五六七八九十")} | {"两": 2, "兩": 2, "半": 0.5}
_WORDS = {w: i for i, w in enumerate(
    "two three four five six seven eight nine ten eleven twelve".split(), 2)}
_WORDS |= {w: i for i, w in enumerate(
    "dua tiga empat lima enam tujuh lapan sembilan sepuluh".split(), 2)}
_WORDS |= {"twenty": 20, "thirty": 30, "fifty": 50, "hundred": 100, "seminggu": 7, "sebulan": 30, "half": 0.5}
_ZH_NUM = re.compile(
    r"([零一二两兩三四五六七八九十半]+)(?=\s*(?:个|個)?(?:天|日|包|箱|公斤|斤|千克|克|杯|月|年|元|块|塊|令吉|小时|小時|周|星期|折|盒|瓶|桶|袋))")


def sensitive_topic(text: str) -> str | None:
    text = unicodedata.normalize("NFKC", text)
    return next((name for name, rx in _SENSITIVE.items() if rx.search(text)), None)


def off_platform(text: str) -> str | None:
    text = _SHOPEE_LINK.sub(" ", unicodedata.normalize("NFKC", text))
    return next((name for name, rx in _OFF_PLATFORM if rx.search(text)), None)


def _numbers(text: str) -> set[str]:
    text = unicodedata.normalize("NFKC", text).lower()
    found = {f"{float(n.replace(',', '')):g}" for n in re.findall(r"\d+(?:,\d{3})*(?:\.\d+)?", text)}
    for word, value in _WORDS.items():
        if re.search(rf"\b{word}\b", text):
            found.add(f"{value:g}")
    for run in _ZH_NUM.findall(text):
        found.add(f"{_zh_value(run):g}")
    return found


def _zh_value(run: str) -> float:
    if "十" in run and len(run) > 1:
        left, _, right = run.partition("十")
        return (_ZH.get(left, 1) if left else 1) * 10 + (_ZH.get(right, 0) if right else 0)
    return _ZH.get(run[0], 0)


def check_reply(reply: str, source: str) -> str | None:
    """回复可以发就返回 None，不可以就返回原因。"""
    if not reply.strip():
        return "回复是空的"
    if len(reply) > 1000:
        return "回复太长"
    if reason := off_platform(reply):
        return f"回复含有{reason}"
    if extra := _numbers(reply) - _numbers(source):
        return f"回复出现问答表没有的数字：{', '.join(sorted(extra))}"
    return None

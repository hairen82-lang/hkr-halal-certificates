import csv
import hashlib
import hmac
import json
import time

import anthropic
import httpx2
import pytest

from bot import faq, guard
from bot.brain import Brain, BrainUnavailable, Verdict
from bot.config import ROOT, Config
from bot.runner import Runner
from bot.shopee import Shopee, ShopeeError
from bot.store import Store

SHOP, BUYER = 900, "555"
HALAL = "我们的产品都有 Halal 认证。"
PACK = "每包 1 公斤，一箱 20 包。"


def verdict(action="reply", **kw):
    return Verdict(**({"action": action, "language": "zh", "faq_ids": [], "not_received": False, "reply": "", "reason": "r"} | kw))


class FakeBrain:
    def __init__(self): self.next, self.calls = verdict("handoff"), []
    def decide(self, faq_, history, new):
        self.calls.append((history, new))
        if isinstance(self.next, Exception): raise self.next
        return self.next


class FakeResponse:
    def __init__(self, data): self.data = data
    def json(self): return self.data


class FakeHttp:
    """假的 Shopee 服务器，会验证签名。"""
    def __init__(self):
        self.msgs, self.orders, self.sent, self.posts, self.token, self.fail_send = [], [], [], [], "tok", False
        self.convs = None

    def say(self, text="", who=BUYER, age=60, kind="text", **content):
        m = {"message_id": str(1000 + len(self.msgs)), "message_type": kind, "from_id": int(who) if who == BUYER else 1,
             "from_shop_id": 0 if who == BUYER else SHOP, "created_timestamp": int(time.time() - age), "content": {"text": text} | content}
        self.msgs.append(m)
        return m

    def request(self, method, url, params, json=None, timeout=None):
        path = url.replace("https://partner.shopeemobile.com", "")
        base = f"7{path}{params['timestamp']}"
        if "/auth/" in path:
            assert json["partner_id"] == 7 and json["shop_id"] == SHOP
        else:
            base += f"{params['access_token']}{SHOP}"
            assert params["access_token"] == self.token
        assert params["sign"] == hmac.new(b"key", base.encode(), hashlib.sha256).hexdigest()
        return FakeResponse(self.route(method, path, params, json))

    def route(self, method, path, params, body):
        name = path.rsplit("/", 1)[1]
        if "/auth/" in path:
            assert body.get("code") == "c" or body["refresh_token"] == "r1"
            self.token = "tok2"
            return {"error": "", "access_token": "tok2", "refresh_token": "r2", "expire_in": 14400}
        if method == "POST":
            self.posts.append(name)
        if name == "get_conversation_list":
            return {"response": self.convs(params)}
        if name == "get_message":
            return {"response": {"messages": list(reversed(self.msgs))}}
        if name == "send_message":
            if self.fail_send: return {"error": "error_server", "message": "x"}
            m = self.say(body["content"]["text"], who="shop", age=0)
            self.sent.append((body["to_id"], body["content"]["text"]))
            return {"response": {"message_id": m["message_id"]}}
        if name == "get_order_list":
            assert params["time_to"] - params["time_from"] < 15 * 86400
            return {"response": {"more": False, "order_list": [{"order_sn": o["order_sn"]} for o in self.orders]}}
        if name == "get_order_detail":
            want = params["order_sn_list"].split(",")
            return {"response": {"order_list": [o for o in self.orders if o["order_sn"] in want]}}
        if name == "get_tracking_number":
            return {"response": {"tracking_number": "SPXMY0123456789"}}
        return {"response": {}}


def write_faq(path, answers=None, modes=None):
    with open(ROOT / "faq.csv", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        if r["顾客问题"] in (answers or {}): r["你的答案（请填）"] = answers[r["顾客问题"]]
        elif not r["顾客问题"].startswith("看不懂"): r["你的答案（请填）"] = ""
        if r["顾客问题"] in (modes or {}): r["处理方式"] = modes[r["顾客问题"]]
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, rows[0].keys()); w.writeheader(); w.writerows(rows)


@pytest.fixture
def bot(tmp_path):
    path = tmp_path / "faq.csv"
    write_faq(path, {"产品有 Halal 吗？": HALAL, "包装规格多大？一箱几包？": PACK})
    cfg = Config(partner_id=7, partner_key="key", shop_id=SHOP, mode="live", send_handoff_notice=False, faq_path=path, data_dir=tmp_path / "d")
    store = Store(cfg.data_dir)
    store.set("token", json.dumps({"access_token": "tok", "refresh_token": "r1", "expires": time.time() + 9999}))
    shopee = Shopee(cfg, store)
    shopee.http = FakeHttp()
    r = Runner(cfg, store, shopee, FakeBrain())
    r.http = shopee.http
    r.go = lambda: r.process({"conversation_id": "42", "to_id": int(BUYER)})
    r.row = lambda q: next(x.id for x in r.faq.rows.values() if x.question.startswith(q))
    return r


def order(sn="251220ABCDEFGH", status="SHIPPED", buyer=BUYER, **kw):
    return {"order_sn": sn, "order_status": status, "buyer_user_id": int(buyer), "shipping_carrier": "SPX Express",
            "ship_by_date": int(time.time() + 86400), "pickup_done_time": int(time.time() - 86400)} | kw


# ---- 只照问答表回答 ----
def test_chinese_answer_is_sent_word_for_word(bot):
    bot.http.say("有 halal 吗")
    bot.brain.next = verdict(faq_ids=[bot.row("产品有 Halal")], reply="有的，JAKIM 认证，放心！")
    bot.go()
    assert bot.http.sent == [(555, HALAL)]
    bot.go()
    assert len(bot.http.sent) == 1  # 不会重复回


def test_translation_is_sent_when_faithful(bot):
    bot.http.say("pack size?")
    bot.brain.next = verdict(language="en", faq_ids=[bot.row("包装")], reply="1 kg per pack, 20 packs per carton.")
    bot.go()
    assert bot.http.sent[0][1].startswith("1 kg")


@pytest.mark.parametrize("reply", [
    "1 kg per pack, 24 packs per carton.", "1kg, 20 packs, RM35 each", "20 packs, ships in three days",
    "1 kg, 20 packs. WhatsApp us", "20 packs, see www.tys.com", "20 packs, call us 012-345 6789", ""])
def test_unfaithful_reply_is_blocked(bot, reply):
    bot.http.say("pack size?")
    bot.brain.next = verdict(language="en", faq_ids=[bot.row("包装")], reply=reply)
    assert bot.go().action == "handoff"
    assert not bot.http.sent


def test_rows_without_answer_or_for_human_never_reply(bot):
    for q in ("保质期", "有现货吗", "退款要多久"):
        bot.http.say("x")
        bot.brain.next = verdict(faq_ids=[bot.row(q)], reply="可以的")
        assert bot.decide([], bot.http.msgs[-1:], BUYER).action == "handoff"
    bot.brain.next = verdict(faq_ids=[], reply="可以的")
    assert bot.decide([], bot.http.msgs[-1:], BUYER).action == "handoff"
    bot.brain.next = verdict(faq_ids=[999], reply="可以的")
    assert bot.decide([], bot.http.msgs[-1:], BUYER).action == "handoff"


def test_bad_table_answers_are_disabled(tmp_path):
    p = tmp_path / "f.csv"
    write_faq(p, {"几时发货？": "请 WhatsApp 我们", "有没有大包装或整箱卖？": "有：https://shopee.com.my/product/1/2",
                  "可以货到付款（COD）吗？": "看 https://shopee.com.my.evil.co/x", "可以退货吗？": "可以"})
    kinds = {r.question: r.kind for r in faq.load(p).rows.values()}
    assert kinds["几时发货？"] == "human" and kinds["可以货到付款（COD）吗？"] == "human"
    assert kinds["可以退货吗？"] == "human" and kinds["有没有大包装或整箱卖？"] == "answer"
    assert not any("WhatsApp" == r.category for r in faq.load(p).rows.values())


# ---- 敏感问题一律转人工，不问 Claude ----
@pytest.mark.parametrize("text", [
    "我要退款", "Can I get a REFUND", "boleh pulangkan barang?", "取消订单", "nak batal order", "can cancel?",
    "地址写错了", "wrong address la", "nak tukar alamat", "便宜一点可以吗", "boleh kurang sikit?", "nego?", "我要投诉", "barang rosak",
    "有 halal 吗？还有我要退款"])
def test_sensitive_goes_to_human(bot, text):
    bot.http.say(text)
    bot.brain.next = verdict(faq_ids=[bot.row("产品有 Halal")])
    assert bot.go().action == "handoff"
    assert not bot.http.sent and not bot.brain.calls
    assert bot.http.posts == ["pin_conversation", "unread_conversation"]


def test_normal_questions_are_not_flagged_sensitive():
    for q in ("boleh kurang manis?", "有没有优惠券", "几时发货", "halal?", "how many cups per pack"):
        assert guard.sensitive_topic(q) is None


def test_muted_after_handoff_and_when_human_is_replying(bot):
    bot.http.say("我要退款"); bot.go()
    bot.http.say("有 halal 吗"); assert bot.go() is None
    assert not bot.brain.calls


def test_quiet_when_colleague_replied(bot):
    bot.http.say("hi", age=900); bot.http.say("您好，我是同事", who="shop", age=800); bot.http.say("有 halal 吗")
    assert bot.go() is None and not bot.http.sent


def test_handoff_notice_is_sent_once(bot):
    bot.cfg.send_handoff_notice = Config().send_handoff_notice  # 默认开启
    bot.http.say("我要退款", age=200); bot.go()
    bot.http.msgs[-1]["created_timestamp"] -= 100
    bot.http.say("在吗？退款"); bot.go()
    assert [t for _, t in bot.http.sent] == ["谢谢您的讯息！这个问题我请同事确认后尽快回复您。"]
    assert bot.http.posts == ["send_message", "pin_conversation", "unread_conversation"]


def test_handoff_notice_is_not_sent_in_dry_run(bot):
    bot.cfg.send_handoff_notice, bot.cfg.mode = True, "dry_run"
    bot.http.say("我要退款"); bot.go()
    assert not bot.http.posts


def test_gaps_lists_unanswered_but_not_sensitive(bot, capsys):
    from bot.__main__ import cmd_gaps
    bot.cfg.mode = "dry_run"
    bot.http.say("我要退款", age=200); bot.go()
    bot.http.msgs.clear(); bot.http.msgs.append({}); bot.http.say("保质期多久"); bot.http.msgs.pop(0); bot.go()
    cmd_gaps(bot.cfg, None)
    out = capsys.readouterr().out
    assert "保质期多久" in out and "退款" not in out and "共 1 笔" in out


def test_image_goes_to_human(bot):
    bot.http.say(kind="image"); assert bot.go().action == "handoff"


# ---- 订单 ----
def ask_order(bot, text="我的货到哪了", **kw):
    bot.http.say(text)
    bot.brain.next = verdict("order_status", **kw)
    return bot.go()


def test_order_shipped(bot):
    bot.http.orders = [order(), order("251220ZZZZZZZZ", buyer="777")]
    d = ask_order(bot)
    assert "251220ABCDEFGH" in d.reply and "SPXMY0123456789" in d.reply and "ZZZZ" not in d.reply


def test_order_to_ship_in_malay(bot):
    bot.http.orders = [order(status="READY_TO_SHIP")]
    assert "sedang disediakan" in ask_order(bot, "bila pos", language="ms").reply


@pytest.mark.parametrize("o,kw", [
    (order(buyer="777"), {}),                                                 # 别人的订单号
    (order(status="READY_TO_SHIP", ship_by_date=int(time.time() - 1)), {}),   # 超过发货日期
    (order(pickup_done_time=int(time.time() - 9 * 86400)), {}),               # 寄出太久
    (order(pickup_done_time=None), {"not_received": True}),
    (order(status="IN_CANCEL"), {}), (order(status="COMPLETED"), {}),
    (order(package_list=[{}, {}]), {})])
def test_order_problems_go_to_human(bot, o, kw):
    bot.http.orders = [o]
    d = ask_order(bot, "251220ABCDEFGH 到哪了", **kw)
    assert d.action == "handoff" and not bot.http.sent


def test_order_row_can_be_switched_off(bot):
    write_faq(bot.cfg.faq_path, modes={"我的订单到哪了？": "转人工", "为什么还没收到？": "转人工"})
    bot._mtime = None; bot.reload_faq()
    bot.http.orders = [order()]
    assert ask_order(bot).action == "handoff"


# ---- 不会乱发 ----
@pytest.mark.parametrize("mode", ["dry_run", "test"])
def test_no_writes_outside_live(bot, mode):
    bot.cfg.mode = mode
    bot.brain.next = verdict(faq_ids=[bot.row("产品有 Halal")])
    bot.http.say("halal?"); assert bot.go().reply == HALAL
    bot.http.say("退款"); assert bot.go().action == "handoff"
    assert bot.http.posts == [] and Config().mode == "dry_run"


def test_test_mode_sends_to_listed_buyer_only(bot):
    bot.cfg.mode, bot.cfg.test_buyer_ids = "test", {BUYER}
    bot.brain.next = verdict(faq_ids=[bot.row("产品有 Halal")])
    bot.http.say("halal?"); bot.go()
    assert len(bot.http.sent) == 1


def test_live_needs_owner_approval(tmp_path):
    from bot.__main__ import cmd_run
    with pytest.raises(SystemExit, match="approve-live"):
        cmd_run(Config(mode="live", data_dir=tmp_path), None)


def test_buyer_or_colleague_speaks_while_thinking(bot):
    bot.http.say("halal?")
    def decide(*a):
        bot.http.say("我来回答", who="shop", age=0)
        return verdict(faq_ids=[bot.row("产品有 Halal")])
    bot.brain.decide = decide
    assert bot.go() is None and not bot.http.sent


def test_send_failure_hands_off_without_retry(bot):
    bot.http.fail_send = True
    bot.brain.next = verdict(faq_ids=[bot.row("产品有 Halal")])
    bot.http.say("halal?"); bot.go()
    assert bot.http.posts == ["send_message", "pin_conversation", "unread_conversation"]
    assert bot.go() is None


def test_claude_down_retries_then_hands_off(bot):
    bot.brain.next = BrainUnavailable("x")
    m = bot.http.say("halal?"); assert bot.go() is None
    m["created_timestamp"] -= 3600; assert bot.go().action == "handoff"


def test_daily_cap(bot):
    bot.cfg.max_replies_per_day = 1
    bot.brain.next = verdict(faq_ids=[bot.row("产品有 Halal")])
    bot.http.say("halal?", age=200); bot.go()
    bot.http.msgs[-1]["created_timestamp"] -= 100
    bot.http.say("halal??"); assert bot.go().action == "handoff"
    assert len(bot.http.sent) == 1


def test_old_and_too_fresh_messages_wait(bot):
    bot.http.say("halal?", age=2); assert bot.go() is None
    bot.http.msgs.clear(); bot.http.say("halal?", age=3 * 86400); assert bot.go() is None
    assert not bot.brain.calls


# ---- Shopee 接口 ----
def test_token_refresh_saves_new_refresh_token(bot):
    bot.store.set("token", json.dumps({"access_token": "old", "refresh_token": "r1", "expires": 0}))
    bot.shopee.messages("42")
    assert json.loads(bot.store.get("token"))["refresh_token"] == "r2"


def test_conversation_paging_and_age_limit(bot):
    now = time.time_ns()
    pages = [{"conversations": [{"conversation_id": 1, "last_message_timestamp": now}],
              "page_result": {"more": True, "next_cursor": {"next_message_time_nano": str(now - 10)}}},
             {"conversations": [{"conversation_id": 2, "last_message_timestamp": now - 11},
                                {"conversation_id": 3, "last_message_timestamp": now - 9 * 86400 * 10**9}], "page_result": {"more": False}}]
    bot.http.convs = lambda p: pages.pop(0)
    assert [c["conversation_id"] for c in bot.shopee.recent_conversations(time.time() - 86400)] == [1, 2]


def test_errors_do_not_leak_token(bot):
    import requests
    def boom(*a, **k): raise requests.ConnectionError("url?access_token=tok")
    bot.http.request = boom
    with pytest.raises(ShopeeError) as e: bot.shopee.messages("42")
    assert "tok" not in str(e.value).replace("token", "")


# ---- 真的 Anthropic SDK，假的网络 ----
def sdk_brain(status, body, seen):
    def handler(req):
        seen.append(json.loads(req.content)); return httpx2.Response(status, json=body)
    client = anthropic.Anthropic(api_key="k", max_retries=0,
                                 http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler)))
    return Brain("claude-opus-5-6", client)


def reply_body(text, stop="end_turn"):
    return {"id": "m", "type": "message", "role": "assistant", "model": "claude-opus-5-6", "stop_reason": stop, "stop_sequence": None,
            "content": [{"type": "text", "text": text}] if text else [], "usage": {"input_tokens": 1, "output_tokens": 1}}


def test_sdk_request_and_parse(bot):
    seen = []
    b = sdk_brain(200, reply_body(verdict(faq_ids=[6]).model_dump_json()), seen)
    assert b.decide(bot.faq, [], ["halal?"]).faq_ids == [6]
    assert seen[0]["output_config"]["effort"] == "low" and seen[0]["output_config"]["format"]["type"] == "json_schema"
    system = seen[0]["system"][0]["text"]
    assert HALAL in system and "WhatsApp" not in system.split("<ANSWERS>")[1]


@pytest.mark.parametrize("body", [reply_body("", "refusal"), reply_body('{"action"', "max_tokens"), reply_body("", "schema_enforcement_failed")])
def test_unusable_claude_output_goes_to_human(bot, body):
    bot.brain = sdk_brain(200, body, [])
    bot.http.say("halal?"); assert bot.go().action == "handoff"


def test_api_error_is_retryable(bot):
    err = {"type": "error", "error": {"type": "overloaded_error", "message": "x"}}
    with pytest.raises(BrainUnavailable): sdk_brain(529, err, []).decide(bot.faq, [], ["x"])

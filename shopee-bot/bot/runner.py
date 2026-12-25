import logging
import time
from dataclasses import dataclass

from . import faq as faq_mod
from . import guard, orders
from .brain import BrainUnavailable, BrainUnusable
from .shopee import ShopeeError, to_seconds

log = logging.getLogger("bot")
RETRY_SECONDS = 600


@dataclass
class Decision:
    action: str  # reply / handoff / ignore
    reply: str = ""
    reason: str = ""


def _text(m: dict) -> str:
    return ((m.get("content") or {}).get("text") or "").strip()


def _describe(m: dict) -> str:
    return _text(m) or f"[{m.get('message_type')}]"


class Runner:
    def __init__(self, cfg, store, shopee, brain):
        self.cfg, self.store, self.shopee, self.brain = cfg, store, shopee, brain
        self.faq, self._mtime = None, None
        self.reload_faq()

    def reload_faq(self) -> None:
        mtime = self.cfg.faq_path.stat().st_mtime
        if mtime == self._mtime:
            return
        try:
            self.faq = faq_mod.load(self.cfg.faq_path)
        except (ValueError, UnicodeDecodeError) as e:
            if self.faq is None:
                raise
            log.error("新的问答表读不到，继续用旧的：%s", e)
        self._mtime = mtime

    # ---- 决定怎样回（不会发送任何东西）----
    def decide(self, history: list[dict], pending: list[dict], buyer_id: str) -> Decision:
        texts, sns = [], []
        for m in pending:
            kind, content = m.get("message_type"), m.get("content") or {}
            if kind == "text":
                texts.append(_text(m))
            elif kind == "order" and content.get("order_sn"):
                sns.append(content["order_sn"])
                texts.append("[buyer attached an order card]")
            elif kind == "item":
                texts.append("[buyer attached a product card; the product is unknown to you]")
            elif kind != "sticker":
                return Decision("handoff", reason=f"买家发了 {kind}，机器人看不懂")
            if source_sn := (m.get("source_content") or {}).get("order_sn"):
                sns.append(source_sn)
        joined = "\n".join(texts)
        if not joined.strip():
            return Decision("ignore", reason="只有贴图")
        if topic := guard.sensitive_topic(joined):
            return Decision("handoff", reason=f"敏感问题：{topic}")

        try:
            v = self.brain.decide(self.faq, history, texts)
        except BrainUnusable as e:
            return Decision("handoff", reason=str(e))
        if v.action in ("ignore", "handoff"):
            return Decision(v.action, reason=v.reason)
        if v.language == "other":
            return Decision("handoff", reason="不是中文、英文或马来文")
        if v.action == "order_status":
            if not self.faq.of("order"):
                return Decision("handoff", reason="问答表没有开启订单查询")
            sns = list(dict.fromkeys(sns + orders.ORDER_SN.findall(joined.upper())))
            try:
                reply = orders.answer(self.shopee, buyer_id, sns, v.language, v.not_received, self.cfg.delivery_alert_days)
            except (orders.NeedHuman, ShopeeError) as e:
                return Decision("handoff", reason=str(e))
            return Decision("reply", reply, f"订单查询：{v.reason}")

        rows = [self.faq.rows.get(i) for i in dict.fromkeys(v.faq_ids)]
        if not rows or len(rows) > 3 or any(r is None or r.kind != "answer" for r in rows):
            return Decision("handoff", reason="Claude 选的问题不能自动回答")
        answers = "\n".join(r.answer for r in rows)
        # 语言一样就一字不改照发；不一样才用 Claude 的翻译。
        same = v.language == "zh" and all(faq_mod.is_chinese(r.answer) for r in rows)
        reply = answers if same else v.reply.strip()
        if problem := guard.check_reply(reply, answers):
            return Decision("handoff", reason=f"已拦截：{problem}")
        return Decision("reply", reply, "问答表：" + "、".join(r.question for r in rows))

    # ---- 处理一个聊天 ----
    def process(self, conv: dict) -> Decision | None:
        cid, buyer = str(conv["conversation_id"]), str(conv["to_id"])
        history, pending = self._split(self.shopee.messages(cid), buyer)
        if not pending:
            return None
        last = pending[-1]
        mid, age = str(last["message_id"]), time.time() - to_seconds(last.get("created_timestamp"))
        if self.store.handled(mid) or age < self.cfg.debounce_seconds or age > self.cfg.max_age_hours * 3600:
            return None
        sending = self.cfg.may_send(buyer)
        said = "\n".join(_describe(m) for m in pending)

        if sending and (why := self._human_has_it(cid, history)):
            self.store.record(mid, cid, buyer, self.cfg.mode, said, "left_to_human", "", why)
            return None

        context = [{"from": "buyer" if str(m.get("from_id")) == buyer else "shop", "text": _describe(m)} for m in history[-10:]]
        try:
            d = self.decide(context, pending, buyer)
        except BrainUnavailable as e:
            if age < RETRY_SECONDS:
                log.warning("Claude 暂时连不上，稍后再试：%s", e)
                return None
            d = Decision("handoff", reason="Claude 连不上")
        if d.action == "reply" and sending and self.store.sent_last_day(cid) >= self.cfg.max_replies_per_day:
            d = Decision("handoff", reason="这个聊天今天自动回复太多次")

        if sending:
            # Claude 思考的时候，买家可能又说话，或同事已经回了。
            now_messages = self.shopee.messages(cid)
            if not now_messages or str(now_messages[-1]["message_id"]) != mid:
                return None
        # 先记录再发送：万一中途当机，最多漏回，不会重复发。
        self.store.record(mid, cid, buyer, self.cfg.mode, said, d.action, d.reply, d.reason)
        log.info("%s聊天 %s → %s（%s）", "" if sending else "[只记录] ", cid, d.action, d.reason)
        if sending:
            self._act(cid, buyer, mid, d)
        return d

    @staticmethod
    def _split(messages: list[dict], buyer: str) -> tuple[list[dict], list[dict]]:
        i = len(messages)
        while i and str(messages[i - 1].get("from_id")) == buyer:
            i -= 1
        return messages[:i], messages[i:]

    def _human_has_it(self, cid: str, history: list[dict]) -> str | None:
        if self.store.muted(cid):
            return "已转人工，机器人暂停"
        for m in history:
            recent = time.time() - to_seconds(m.get("created_timestamp")) < self.cfg.human_quiet_hours * 3600
            from_shop = str(m.get("from_shop_id")) == str(self.cfg.shop_id)
            if recent and from_shop and not self.store.is_ours(str(m["message_id"])):
                return "同事正在处理"
        return None

    def _act(self, cid: str, buyer: str, mid: str, d: Decision) -> None:
        if d.action == "reply":
            try:
                self.store.mark_sent(mid, self.shopee.send_text(buyer, d.reply), cid)
            except ShopeeError as e:
                log.error("发送失败，转人工：%s", e)
                d = Decision("handoff", reason="发送失败")
            else:
                self._try(self.shopee.mark_read, cid, mid)
                return
        if d.action == "handoff":
            self.store.mute(cid, self.cfg.handoff_mute_hours)
            if self.cfg.send_handoff_notice and self.faq.handoff_notice and d.reason != "发送失败":
                self._try(lambda: self.store.mark_sent(None, self.shopee.send_text(buyer, self.faq.handoff_notice), cid))
            self._try(self.shopee.flag_for_human, cid)

    @staticmethod
    def _try(fn, *args) -> None:
        try:
            fn(*args)
        except ShopeeError as e:
            log.error("%s", e)

    def tick(self) -> None:
        self.reload_faq()
        for conv in self.shopee.recent_conversations(time.time() - self.cfg.max_age_hours * 3600):
            try:
                self.process(conv)
            except ShopeeError as e:
                log.error("聊天 %s：%s", conv.get("conversation_id"), e)
            except Exception:
                log.exception("聊天 %s 处理出错", conv.get("conversation_id"))

    def run(self) -> None:
        log.info("启动，模式 %s，可自动回答 %d 题", self.cfg.mode, len(self.faq.of("answer")))
        pruned = 0.0
        while True:
            try:
                self.tick()
            except Exception as e:
                log.error("这一轮失败，稍后再试：%s", e)
            if time.time() - pruned > 86400:
                self.store.prune()
                pruned = time.time()
            time.sleep(self.cfg.poll_seconds)

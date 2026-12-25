"""Shopee Open Platform v2 接口。"""
import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import requests

from .config import Config
from .store import Store


class ShopeeError(Exception):
    pass


def to_seconds(ts) -> float:
    ts = float(ts or 0)
    while ts > 1e11:  # 毫秒 / 微秒 / 纳秒
        ts /= 1000
    return ts


class Shopee:
    def __init__(self, cfg: Config, store: Store):
        if not (cfg.partner_id and cfg.partner_key and cfg.shop_id):
            raise SystemExit("请先在 .env 填好 SHOPEE_PARTNER_ID / SHOPEE_PARTNER_KEY / SHOPEE_SHOP_ID")
        self.cfg, self.store = cfg, store
        self.http = requests.Session()

    # ---- 签名与授权 ----
    def _sign(self, path: str, ts: int, *extra) -> str:
        base = f"{self.cfg.partner_id}{path}{ts}" + "".join(str(x) for x in extra)
        return hmac.new(self.cfg.partner_key.encode(), base.encode(), hashlib.sha256).hexdigest()

    def auth_url(self) -> str:
        path, ts = "/api/v2/shop/auth_partner", int(time.time())
        query = {"partner_id": self.cfg.partner_id, "timestamp": ts, "sign": self._sign(path, ts),
                 "redirect": self.cfg.redirect_url}
        return f"{self.cfg.host}{path}?{urlencode(query)}"

    def exchange_code(self, code: str) -> None:
        self._token_call("/api/v2/auth/token/get", {"code": code})

    def _refresh(self) -> None:
        token = json.loads(self.store.get("token") or "null")
        if not token:
            raise ShopeeError("还没授权店铺，请先运行 python -m bot auth-url")
        self._token_call("/api/v2/auth/access_token/get", {"refresh_token": token["refresh_token"]})

    def _token_call(self, path: str, body: dict) -> None:
        ts = int(time.time())
        data = self._http("POST", path, {"partner_id": self.cfg.partner_id, "timestamp": ts, "sign": self._sign(path, ts)},
                          body | {"partner_id": self.cfg.partner_id, "shop_id": self.cfg.shop_id})
        # refresh_token 只能用一次，拿到新的要马上存。
        self.store.set("token", json.dumps({
            "access_token": data["access_token"], "refresh_token": data["refresh_token"],
            "expires": time.time() + int(data["expire_in"])}))

    def _access_token(self) -> str:
        token = json.loads(self.store.get("token") or "null")
        if not token or token["expires"] - time.time() < 600:
            self._refresh()
            token = json.loads(self.store.get("token"))
        return token["access_token"]

    def _http(self, method: str, path: str, params: dict, body: dict | None = None) -> dict:
        try:
            r = self.http.request(method, self.cfg.host + path, params=params, json=body, timeout=20)
            data = r.json()
        except (requests.RequestException, ValueError) as e:
            # 不带出网址，因为网址里有 access_token。
            raise ShopeeError(f"{path} 连线失败：{type(e).__name__}") from None
        if data.get("error"):
            raise ShopeeError(f"{path} {data['error']}: {data.get('message', '')} (request_id {data.get('request_id')})")
        return data

    def call(self, method: str, path: str, params: dict | None = None, body: dict | None = None) -> dict:
        token, ts = self._access_token(), int(time.time())
        common = {"partner_id": self.cfg.partner_id, "timestamp": ts, "access_token": token,
                  "shop_id": self.cfg.shop_id, "sign": self._sign(path, ts, token, self.cfg.shop_id)}
        return self._http(method, path, common | (params or {}), body).get("response") or {}

    # ---- 聊天 ----
    def recent_conversations(self, since: float, max_pages: int = 10) -> list[dict]:
        """从现在往回翻，拿 since 之后有新消息的未读聊天。"""
        cursor, seen = time.time_ns(), {}
        for _ in range(max_pages):
            data = self.call("GET", "/api/v2/sellerchat/get_conversation_list", {
                "direction": "older", "type": "unread", "page_size": 50, "next_timestamp_nano": cursor})
            page = data.get("conversations") or []
            for c in page:
                if to_seconds(c.get("last_message_timestamp")) >= since:
                    seen[str(c["conversation_id"])] = c
            info = data.get("page_result") or {}
            nxt = int((info.get("next_cursor") or {}).get("next_message_time_nano") or 0)
            if not page or not info.get("more") or not nxt or nxt >= cursor or to_seconds(nxt) < since:
                break
            cursor = nxt
        return list(seen.values())

    def messages(self, conversation_id: str) -> list[dict]:
        data = self.call("GET", "/api/v2/sellerchat/get_message",
                         {"conversation_id": conversation_id, "page_size": 25})
        return sorted(data.get("messages") or [], key=lambda m: (to_seconds(m.get("created_timestamp")), int(m["message_id"])))

    def send_text(self, buyer_id: str, text: str) -> str:
        data = self.call("POST", "/api/v2/sellerchat/send_message", body={
            "to_id": int(buyer_id), "message_type": "text", "content": {"text": text}})
        return str(data["message_id"])

    def mark_read(self, conversation_id: str, message_id: str) -> None:
        self.call("POST", "/api/v2/sellerchat/read_conversation",
                  body={"conversation_id": int(conversation_id), "last_read_message_id": str(message_id)})

    def flag_for_human(self, conversation_id: str) -> None:
        """置顶并保持未读，让同事在 Seller Centre 一眼看到。"""
        for action in ("pin_conversation", "unread_conversation"):
            self.call("POST", f"/api/v2/sellerchat/{action}", body={"conversation_id": int(conversation_id)})

    # ---- 订单 ----
    def orders(self, order_sns: list[str]) -> list[dict]:
        out = []
        for i in range(0, len(order_sns), 50):
            data = self.call("GET", "/api/v2/order/get_order_detail", {
                "order_sn_list": ",".join(order_sns[i:i + 50]),
                "response_optional_fields": "buyer_user_id,package_list,pickup_done_time,shipping_carrier"})
            out += data.get("order_list") or []
        return out

    def recent_order_sns(self, days: int = 15, max_pages: int = 20) -> list[str]:
        now, cursor, sns = int(time.time()), "", []
        for _ in range(max_pages):
            data = self.call("GET", "/api/v2/order/get_order_list", {
                "time_range_field": "create_time", "time_from": now - days * 86400 + 60, "time_to": now,
                "page_size": 100, "cursor": cursor})
            sns += [o["order_sn"] for o in data.get("order_list") or []]
            cursor = data.get("next_cursor") or ""
            if not data.get("more") or not cursor:
                return sns
        raise ShopeeError("近 15 天订单太多，没办法确定是哪一张")

    def tracking_number(self, order_sn: str) -> str:
        return self.call("GET", "/api/v2/logistics/get_tracking_number", {"order_sn": order_sn}).get("tracking_number") or ""

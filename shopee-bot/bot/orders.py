"""订单状态回复。内容全部来自 Shopee 订单 API，用固定句子，不经过 AI。"""
import re
import time
from datetime import datetime, timedelta, timezone

MYT = timezone(timedelta(hours=8))
ORDER_SN = re.compile(r"(?<![A-Z0-9])\d{6}[A-Z0-9]{8}(?![A-Z0-9])")
OPEN = ("READY_TO_SHIP", "PROCESSED", "SHIPPED", "TO_CONFIRM_RECEIVE")

TEXT = {
    "to_ship": {
        "zh": "订单 {sn}：正在准备发货，最迟发货日期是 {date}。",
        "en": "Order {sn}: being prepared for shipment. It will be shipped by {date} at the latest.",
        "ms": "Pesanan {sn}: sedang disediakan untuk penghantaran. Tarikh akhir penghantaran keluar ialah {date}."},
    "shipped": {
        "zh": "订单 {sn}：已经寄出{carrier}{tracking}。您可以在 Shopee 的「我的购买」查看最新物流进度。",
        "en": "Order {sn}: already shipped{carrier}{tracking}. You can see the latest delivery progress under My Purchases in Shopee.",
        "ms": "Pesanan {sn}: sudah dihantar keluar{carrier}{tracking}. Anda boleh semak status terkini di Pembelian Saya dalam Shopee."},
}
CARRIER = {"zh": "，物流是 {}", "en": " via {}", "ms": " melalui {}"}
TRACKING = {"zh": "，追踪号 {}", "en": ", tracking number {}", "ms": ", nombor penjejakan {}"}


class NeedHuman(Exception):
    pass


def answer(shopee, buyer_id: str, hinted_sns: list[str], language: str, not_received: bool, alert_days: float) -> str:
    if hinted_sns:
        found = shopee.orders(hinted_sns)
        # 只回答这位买家自己的订单，别人的订单号不透露任何资料。
        mine = [o for o in found if str(o.get("buyer_user_id")) == buyer_id]
        if len(mine) != len(hinted_sns):
            raise NeedHuman("订单号查不到，或不是这位买家的订单")
    else:
        sns = shopee.recent_order_sns()
        mine = [o for o in shopee.orders(sns) if str(o.get("buyer_user_id")) == buyer_id and o["order_status"] in OPEN]
    if not mine:
        raise NeedHuman("找不到这位买家进行中的订单")
    if len(mine) > 3:
        raise NeedHuman("买家同时有超过 3 张进行中的订单")
    return "\n".join(_line(shopee, o, language, not_received, alert_days) for o in mine)


def _line(shopee, order: dict, lang: str, not_received: bool, alert_days: float) -> str:
    sn, status, now = order["order_sn"], order["order_status"], time.time()
    if len(order.get("package_list") or []) > 1:
        raise NeedHuman(f"订单 {sn} 分成多个包裹")
    if status in ("READY_TO_SHIP", "PROCESSED"):
        deadline = order.get("ship_by_date") or 0
        if deadline < now:
            raise NeedHuman(f"订单 {sn} 已超过最迟发货日期，或没有日期")
        date = datetime.fromtimestamp(deadline, MYT).strftime("%d/%m/%Y")
        return TEXT["to_ship"][lang].format(sn=sn, date=date)
    if status == "SHIPPED":
        picked = order.get("pickup_done_time") or 0
        if (not_received and not picked) or (picked and now - picked > alert_days * 86400):
            raise NeedHuman(f"订单 {sn} 寄出太久还没收到，或没有寄出时间")
        carrier, tracking = order.get("shipping_carrier") or "", shopee.tracking_number(sn)
        return TEXT["shipped"][lang].format(
            sn=sn, carrier=CARRIER[lang].format(carrier) if carrier else "",
            tracking=TRACKING[lang].format(tracking) if tracking else "")
    raise NeedHuman(f"订单 {sn} 状态是 {status}")

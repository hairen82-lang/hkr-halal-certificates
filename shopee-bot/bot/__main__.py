import argparse
import csv
import logging
import sys
import time
from datetime import datetime

from . import config, faq
from .brain import Brain, BrainUnavailable
from .config import ROOT
from .runner import Runner
from .shopee import Shopee, ShopeeError
from .store import Store

CONFIRM = "确认上线"


def cmd_check(cfg, args):
    f = faq.load(cfg.faq_path)
    print(f"自动回答 {len(f.of('answer'))} 题，订单查询 {len(f.of('order'))} 题，转人工 {len(f.of('human'))} 题")
    for p in f.problems:
        print(" -", p)


class NoShopee:
    """离线测试用：不连 Shopee，查订单一律当成查不到。"""
    def orders(self, sns): raise ShopeeError("离线测试，没有连 Shopee（正式时会查订单）")
    def recent_order_sns(self): raise ShopeeError("离线测试，没有连 Shopee（正式时会查订单）")


def _offline(cfg):
    return Runner(cfg, None, NoShopee(), Brain(cfg.model))


def _ask(runner, text):
    return runner.decide([], [{"message_type": "text", "content": {"text": text}}], "0")


def cmd_ask(cfg, args):
    d = _ask(_offline(cfg), args.text)
    print(f"结果：{d.action}\n原因：{d.reason}\n回复：{d.reply or '（没有）'}")


def cmd_evaluate(cfg, args):
    """跑 tests/cases.csv 的真实问句。会用到 Claude API（收费）。"""
    runner, wrong = _offline(cfg), 0
    with open(ROOT / "tests" / "cases.csv", encoding="utf-8-sig", newline="") as fh:
        cases = list(csv.DictReader(fh))
    for c in cases:
        d = _ask(runner, c["买家说"])
        got = "订单查询" if "没有连 Shopee" in d.reason else {"reply": "回答", "handoff": "转人工", "ignore": "不用回"}[d.action]
        # 问答表还没填答案的题目，转人工才是对的。
        row = next((r for r in runner.faq.rows.values() if r.question == c["对应问题"]), None)
        want = "转人工" if c["应该"] == "回答" and (row is None or row.kind != "answer") else c["应该"]
        ok = got == want and (got != "回答" or c["对应问题"] in d.reason)
        wrong += not ok
        print(f"{'✓' if ok else '✗'} {c['买家说']} → {got}（应该 {want}）{d.reason} {d.reply}")
    print(f"\n{len(cases) - wrong}/{len(cases)} 正确")
    sys.exit(1 if wrong else 0)


def cmd_auth_url(cfg, args):
    print("用店铺主账号打开这个网址授权（5 分钟内有效）：\n" + Shopee(cfg, Store(cfg.data_dir)).auth_url())


def cmd_auth(cfg, args):
    Shopee(cfg, Store(cfg.data_dir)).exchange_code(args.code)
    print("授权成功，之后程序会自动续期。")


def cmd_probe(cfg, args):
    """只读检查：聊天和订单接口有没有权限。"""
    s = Shopee(cfg, Store(cfg.data_dir))
    for name, fn in [("聊天", lambda: s.recent_conversations(time.time() - 86400, 1)),
                     ("订单", lambda: s.recent_order_sns(1))]:
        try:
            print(f"✓ {name}接口可用，近 24 小时 {len(fn())} 笔")
        except ShopeeError as e:
            print(f"✗ {name}接口：{e}")


def cmd_report(cfg, args):
    path = cfg.data_dir / f"report-{datetime.now():%Y%m%d-%H%M}.csv"
    rows = Store(cfg.data_dir).db.execute(
        "SELECT datetime(at,'unixepoch','+8 hours'),mode,buyer_text,action,reply,reason,sent FROM log ORDER BY at").fetchall()

    def safe(v):  # 买家的字以 = 开头时，别让 Excel 当公式执行
        return "'" + v if isinstance(v, str) and v[:1] in "=+-@\t\r" else v
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["时间", "模式", "买家说", "决定", "回复", "原因", "已发送"])
        w.writerows([safe(v) for v in r] for r in rows)
    print(f"{len(rows)} 笔 → {path}")


def cmd_gaps(cfg, args):
    """顾客问了、但问答表答不到的问题，用来决定下一批要补什么答案。"""
    rows = Store(cfg.data_dir).db.execute(
        "SELECT datetime(at,'unixepoch','+8 hours'),buyer_text,reason FROM log "
        "WHERE action='handoff' AND reason NOT LIKE '敏感问题%' ORDER BY at DESC LIMIT 200").fetchall()
    for at, text, reason in rows:
        print(f"{at[:16]}  {' / '.join(text.splitlines())}\n    {reason}")
    print(f"共 {len(rows)} 笔")


def cmd_approve_live(cfg, args):
    if input(f"正式开启后会自动发消息给所有买家。要开启请输入「{CONFIRM}」：").strip() != CONFIRM:
        raise SystemExit("没有开启。")
    Store(cfg.data_dir).set("live_approved", datetime.now().isoformat())
    print("已确认。把 .env 的 BOT_MODE 改成 live 后重启程序就会生效。")


def cmd_run(cfg, args):
    store = Store(cfg.data_dir)
    if cfg.mode == "live" and not store.get("live_approved"):
        raise SystemExit("还没确认上线。请先运行 python -m bot approve-live")
    Runner(cfg, store, Shopee(cfg, store), Brain(cfg.model)).run()


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    for noisy in ("httpx", "httpx2"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    p = argparse.ArgumentParser(prog="python -m bot")
    sub = p.add_subparsers(required=True)
    for name, fn, help_ in [
        ("check", cmd_check, "检查问答表"), ("ask", cmd_ask, "离线试问一句"),
        ("evaluate", cmd_evaluate, "跑全部测试问句"), ("auth-url", cmd_auth_url, "拿 Shopee 授权网址"),
        ("auth", cmd_auth, "输入授权 code"), ("probe", cmd_probe, "检查 Shopee 接口权限"),
        ("run", cmd_run, "启动机器人"), ("report", cmd_report, "导出记录"),
        ("gaps", cmd_gaps, "列出顾客问了但答不到的问题"),
        ("approve-live", cmd_approve_live, "确认正式上线")]:
        s = sub.add_parser(name, help=help_)
        s.set_defaults(fn=fn)
        if name == "ask":
            s.add_argument("text")
        if name == "auth":
            s.add_argument("code")
    args = p.parse_args()
    try:
        args.fn(config.from_env(), args)
    except (ShopeeError, BrainUnavailable, ValueError) as e:
        raise SystemExit(f"出错：{e}")


if __name__ == "__main__":
    main()

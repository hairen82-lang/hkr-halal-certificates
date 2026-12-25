"""读取问答表。faq.csv 的栏位和 Claude Sheet 一样，可以直接用下载的 CSV 覆盖。"""
import csv
import re
from dataclasses import dataclass
from pathlib import Path

from . import guard

COLUMNS = ["类别", "顾客问题", "你的答案（请填）", "处理方式", "适用平台", "顾客可能这样问", "备注"]
ORDER_QUESTIONS = {"我的订单到哪了？", "为什么还没收到？"}  # 用订单 API 回答，不用填答案
FALLBACK_PREFIX = "看不懂"


@dataclass(frozen=True)
class Row:
    id: int
    category: str
    question: str
    answer: str
    examples: str
    kind: str  # answer / order / human


@dataclass(frozen=True)
class Faq:
    rows: dict[int, Row]
    handoff_notice: str
    problems: list[str]

    def of(self, kind: str) -> list[Row]:
        return [r for r in self.rows.values() if r.kind == kind]


def load(path: Path) -> Faq:
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if missing := [c for c in COLUMNS[:6] if c not in (reader.fieldnames or [])]:
            raise ValueError(f"问答表缺少栏位：{missing}")
        raw = list(reader)
    rows, problems, notice = {}, [], ""
    for item in raw:
        cell = {k: (item.get(k) or "").strip() for k in COLUMNS}
        question, answer = cell["顾客问题"], cell["你的答案（请填）"]
        if not question or cell["适用平台"] not in ("Shopee", "都适用"):
            continue
        blocked = guard.off_platform(answer) if answer else None
        if question.startswith(FALLBACK_PREFIX):
            if blocked:
                problems.append(f"「{question}」的文字含有{blocked}，不会发送")
            else:
                notice = answer
            continue
        kind = "human"  # 不是清楚写着「自动回复」的，一律转人工
        if cell["处理方式"] == "自动回复":
            if question in ORDER_QUESTIONS:
                kind = "order"
            elif not answer:
                problems.append(f"「{question}」还没填答案，目前转人工")
            elif blocked:
                problems.append(f"「{question}」的答案含有{blocked}，目前转人工")
            else:
                kind = "answer"
        rid = len(rows) + 1
        rows[rid] = Row(rid, cell["类别"], question, answer, cell["顾客可能这样问"], kind)
    if not rows:
        raise ValueError("问答表没有任何适用 Shopee 的问题")
    return Faq(rows, notice, problems)


def is_chinese(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text))

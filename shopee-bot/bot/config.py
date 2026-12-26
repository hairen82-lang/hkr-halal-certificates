import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODES = ("dry_run", "test", "live")


def load_env_file(path: Path = ROOT / ".env") -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


@dataclass
class Config:
    partner_id: int = 0
    partner_key: str = ""
    shop_id: int = 0
    host: str = "https://partner.shopeemobile.com"
    redirect_url: str = ""
    model: str = "claude-opus-5-6"
    mode: str = "dry_run"
    test_buyer_ids: set[str] = field(default_factory=set)
    send_handoff_notice: bool = True
    handoff_mute_hours: float = 24
    human_quiet_hours: float = 12
    delivery_alert_days: float = 7
    max_replies_per_day: int = 8
    poll_seconds: float = 10
    debounce_seconds: float = 8
    max_age_hours: float = 24
    faq_path: Path = ROOT / "faq.csv"
    data_dir: Path = ROOT / "data"

    def may_send(self, buyer_id: str) -> bool:
        """唯一决定「能不能真的发出去」的地方。"""
        if self.mode == "live":
            return True
        return self.mode == "test" and str(buyer_id) in self.test_buyer_ids


def from_env() -> Config:
    load_env_file()
    env = os.environ.get
    # 空白或写错都当成 dry_run 以外的错误，直接停，不猜。
    mode = env("BOT_MODE") or "dry_run"
    if mode not in MODES:
        raise SystemExit(f"BOT_MODE 只能是 {' / '.join(MODES)}，现在是 {mode!r}")
    return Config(
        partner_id=int(env("SHOPEE_PARTNER_ID") or 0),
        partner_key=env("SHOPEE_PARTNER_KEY") or "",
        shop_id=int(env("SHOPEE_SHOP_ID") or 0),
        host=(env("SHOPEE_HOST") or Config.host).rstrip("/"),
        redirect_url=env("SHOPEE_REDIRECT_URL") or "",
        model=env("CLAUDE_MODEL") or Config.model,
        mode=mode,
        test_buyer_ids={x.strip() for x in (env("TEST_BUYER_IDS") or "").split(",") if x.strip()},
        send_handoff_notice=(env("SEND_HANDOFF_NOTICE") or "true").lower() in ("1", "true", "yes"),
        handoff_mute_hours=float(env("HANDOFF_MUTE_HOURS") or 24),
        human_quiet_hours=float(env("HUMAN_QUIET_HOURS") or 12),
        delivery_alert_days=float(env("DELIVERY_ALERT_DAYS") or 7),
        max_replies_per_day=int(env("MAX_REPLIES_PER_DAY") or 8),
    )

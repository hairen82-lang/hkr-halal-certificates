"""本机 SQLite：Shopee token、处理过的消息、发送记录。"""
import sqlite3
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS log (
  message_id TEXT PRIMARY KEY, at REAL, conversation_id TEXT, buyer_id TEXT, mode TEXT,
  buyer_text TEXT, action TEXT, reply TEXT, reason TEXT, sent INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS sent (message_id TEXT PRIMARY KEY, conversation_id TEXT, at REAL);
CREATE TABLE IF NOT EXISTS muted (conversation_id TEXT PRIMARY KEY, until REAL);
"""


class Store:
    def __init__(self, data_dir: Path):
        data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = data_dir / "bot.sqlite3"
        self.db = sqlite3.connect(path, isolation_level=None)
        path.chmod(0o600)
        self.db.executescript(SCHEMA)

    def get(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def set(self, key: str, value: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO kv VALUES (?,?)", (key, value))

    def handled(self, message_id: str) -> bool:
        return self.db.execute("SELECT 1 FROM log WHERE message_id=?", (message_id,)).fetchone() is not None

    def record(self, message_id, conversation_id, buyer_id, mode, text, action, reply, reason) -> None:
        self.db.execute("INSERT OR REPLACE INTO log VALUES (?,?,?,?,?,?,?,?,?,0)",
                        (message_id, time.time(), conversation_id, buyer_id, mode, text, action, reply, reason))

    def mark_sent(self, buyer_message_id: str | None, sent_id: str, conversation_id: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO sent VALUES (?,?,?)", (sent_id, conversation_id, time.time()))
        self.db.execute("UPDATE log SET sent=1 WHERE message_id=?", (buyer_message_id,))

    def is_ours(self, message_id: str) -> bool:
        return self.db.execute("SELECT 1 FROM sent WHERE message_id=?", (message_id,)).fetchone() is not None

    def sent_last_day(self, conversation_id: str) -> int:
        return self.db.execute("SELECT COUNT(*) FROM sent WHERE conversation_id=? AND at>?",
                               (conversation_id, time.time() - 86400)).fetchone()[0]

    def mute(self, conversation_id: str, hours: float) -> None:
        self.db.execute("INSERT OR REPLACE INTO muted VALUES (?,?)", (conversation_id, time.time() + hours * 3600))

    def muted(self, conversation_id: str) -> bool:
        return self.db.execute("SELECT 1 FROM muted WHERE conversation_id=? AND until>?",
                               (conversation_id, time.time())).fetchone() is not None

    def prune(self, days: int = 90) -> None:
        """聊天内容是买家个人资料，90 天后删除。"""
        old = time.time() - days * 86400
        for table in ("log", "sent"):
            self.db.execute(f"DELETE FROM {table} WHERE at<?", (old,))

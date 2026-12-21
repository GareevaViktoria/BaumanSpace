"""Журнал изменений и уведомления пользователей."""
from __future__ import annotations

from ..database import Database
from ..domain import User, fmt_dt


class Journal:
    def __init__(self, db: Database, clock):
        self.db = db
        self.clock = clock

    # --- журнал изменений -------------------------------------------------
    def write(self, user: User | None, entity: str, entity_id, action: str, details: str = "") -> None:
        self.db.con.execute(
            "INSERT INTO audit(ts, user_id, user_login, entity, entity_id, action, details) "
            "VALUES (?,?,?,?,?,?,?)",
            (fmt_dt(self.clock()) + self.clock().strftime(":%S"), user.id if user else None,
             user.login if user else "система", entity, entity_id, action, details))

    def entries(self, entity: str = "", entity_id=None, limit: int = 2000) -> list:
        sql = "SELECT * FROM audit WHERE 1=1"
        params: list = []
        if entity:
            sql += " AND entity = ?"
            params.append(entity)
        if entity_id is not None:
            sql += " AND entity_id = ?"
            params.append(entity_id)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        return self.db.query(sql, params)

    # --- уведомления -------------------------------------------------------
    def notify(self, user_id: int, text: str) -> None:
        self.db.con.execute("INSERT INTO notifications(user_id, text, created_at) VALUES (?,?,?)",
                            (user_id, text, fmt_dt(self.clock())))

    def notifications(self, user_id: int) -> list:
        return self.db.query("SELECT * FROM notifications WHERE user_id = ? ORDER BY id DESC", (user_id,))

    def unread_count(self, user_id: int) -> int:
        return self.db.scalar("SELECT COUNT(*) FROM notifications WHERE user_id = ? AND is_read = 0",
                              (user_id,)) or 0

    def mark_read(self, user_id: int) -> None:
        self.db.con.execute("UPDATE notifications SET is_read = 1 WHERE user_id = ?", (user_id,))

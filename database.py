"""Работа с локальной базой данных SQLite: схема, соединения, транзакции."""
from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager

SCHEMA_VERSION = 5

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    login TEXT NOT NULL UNIQUE COLLATE NOCASE,
    pwd_hash TEXT NOT NULL,
    salt TEXT NOT NULL,
    last_name TEXT NOT NULL,
    first_name TEXT NOT NULL,
    middle_name TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL CHECK (role IN ('student','teacher','admin')),
    is_active INTEGER NOT NULL DEFAULT 0,
    is_blocked INTEGER NOT NULL DEFAULT 0,
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS buildings (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,            -- краткое обозначение: ГЗ, УЛК, Э, СМ…
    name TEXT NOT NULL,
    address TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS room_types (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS equipment (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS event_types (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);

CREATE TABLE IF NOT EXISTS rooms (
    id INTEGER PRIMARY KEY,
    building TEXT NOT NULL,
    floor INTEGER NOT NULL CHECK (floor BETWEEN -1 AND 20),
    number TEXT NOT NULL,
    type_id INTEGER REFERENCES room_types(id) ON DELETE SET NULL,
    capacity INTEGER NOT NULL CHECK (capacity BETWEEN 1 AND 500),
    accessible INTEGER NOT NULL DEFAULT 0,
    department TEXT NOT NULL DEFAULT '',
    requires_approval INTEGER NOT NULL DEFAULT 0,
    UNIQUE (building, number)
);

CREATE TABLE IF NOT EXISTS room_equipment (
    room_id INTEGER NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    equipment_id INTEGER NOT NULL REFERENCES equipment(id) ON DELETE CASCADE,
    PRIMARY KEY (room_id, equipment_id)
);

CREATE TABLE IF NOT EXISTS bookings (
    id INTEGER PRIMARY KEY,
    room_id INTEGER NOT NULL REFERENCES rooms(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    start_dt TEXT NOT NULL,       -- начало брони
    end_dt TEXT NOT NULL,         -- окончание брони
    occ_start TEXT NOT NULL,      -- начало фактической занятости (с учётом подготовки)
    prep INTEGER NOT NULL DEFAULT 0,
    participants INTEGER NOT NULL,
    event_type_id INTEGER REFERENCES event_types(id) ON DELETE SET NULL,
    comment TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    reject_reason TEXT NOT NULL DEFAULT '',
    series_id TEXT,
    recurrence TEXT NOT NULL DEFAULT 'none',
    is_deleted INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_bookings_room ON bookings(room_id, occ_start, end_dt);
CREATE INDEX IF NOT EXISTS ix_bookings_user ON bookings(user_id, status);
CREATE INDEX IF NOT EXISTS ix_bookings_status ON bookings(status, start_dt);

CREATE TABLE IF NOT EXISTS schedule (
    id INTEGER PRIMARY KEY,
    room_id INTEGER NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    start_dt TEXT NOT NULL,
    end_dt TEXT NOT NULL,
    discipline TEXT NOT NULL DEFAULT '',
    teacher TEXT NOT NULL DEFAULT '',
    UNIQUE (room_id, start_dt, end_dt)
);
CREATE INDEX IF NOT EXISTS ix_schedule_room ON schedule(room_id, start_dt, end_dt);

CREATE TABLE IF NOT EXISTS blocks (
    id INTEGER PRIMARY KEY,
    room_id INTEGER NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    start_dt TEXT NOT NULL,
    end_dt TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_by INTEGER REFERENCES users(id)
);
CREATE INDEX IF NOT EXISTS ix_blocks_room ON blocks(room_id, start_dt, end_dt);

-- Заявки на предоставление оборудования к брони (если его нет в аудитории)
CREATE TABLE IF NOT EXISTS equipment_requests (
    id INTEGER PRIMARY KEY,
    booking_id INTEGER NOT NULL REFERENCES bookings(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    comment TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL CHECK (status IN ('pending','approved','rejected','cancelled')),
    answer TEXT NOT NULL DEFAULT '',
    handled_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_eqreq_booking ON equipment_requests(booking_id);
CREATE INDEX IF NOT EXISTS ix_eqreq_status ON equipment_requests(status);
CREATE TABLE IF NOT EXISTS equipment_request_items (
    request_id INTEGER NOT NULL REFERENCES equipment_requests(id) ON DELETE CASCADE,
    equipment_id INTEGER NOT NULL REFERENCES equipment(id),
    quantity INTEGER NOT NULL CHECK (quantity BETWEEN 1 AND 50),
    PRIMARY KEY (request_id, equipment_id)
);

-- Избранные аудитории пользователя
CREATE TABLE IF NOT EXISTS favorites (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    room_id INTEGER NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    PRIMARY KEY (user_id, room_id)
);

CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    text TEXT NOT NULL,
    created_at TEXT NOT NULL,
    is_read INTEGER NOT NULL DEFAULT 0
);

-- Журнал изменений: недоступен для редактирования через интерфейс
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    user_id INTEGER,
    user_login TEXT NOT NULL DEFAULT '',
    entity TEXT NOT NULL,
    entity_id INTEGER,
    action TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT ''
);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
BEGIN SELECT RAISE(ABORT, 'журнал изменений не редактируется'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
BEGIN SELECT RAISE(ABORT, 'журнал изменений не редактируется'); END;
"""

REQUIRED_TABLES = {"users", "rooms", "bookings", "schedule", "blocks", "audit"}


class Database:
    """Соединение с БД; для каждого потока создаётся своё соединение."""

    def __init__(self, path: str):
        self.path = path
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self._local = threading.local()
        self._shared = None
        if path == ":memory:":  # для тестов: одно соединение
            self._shared = self._connect()
        self.init_schema()

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.path, check_same_thread=self.path != ":memory:",
                              isolation_level=None, timeout=10)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys = ON")
        if self.path != ":memory:":
            con.execute("PRAGMA journal_mode = WAL")
        return con

    @property
    def con(self) -> sqlite3.Connection:
        if self._shared is not None:
            return self._shared
        c = getattr(self._local, "con", None)
        if c is None:
            c = self._connect()
            self._local.con = c
        return c

    def init_schema(self) -> None:
        self.con.executescript(SCHEMA)
        self._migrate_rooms()
        # переход с версии 1: корпуса, уже указанные в аудиториях, переносятся в справочник корпусов
        self.con.execute("INSERT OR IGNORE INTO buildings(code, name) SELECT DISTINCT building, building FROM rooms")
        self.con.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)",
                         (str(SCHEMA_VERSION),))

    def _migrate_rooms(self) -> None:
        """Переход с ранних версий: «подразделение» вместо «розеток» и «жалюзи», признак согласования."""
        cols = {r[1] for r in self.con.execute("PRAGMA table_info(rooms)")}
        if "department" not in cols:
            self.con.execute("ALTER TABLE rooms ADD COLUMN department TEXT NOT NULL DEFAULT ''")
        if "requires_approval" not in cols:  # версия 5: аудитории подразделений — по согласованию
            self.con.execute("ALTER TABLE rooms ADD COLUMN requires_approval INTEGER NOT NULL DEFAULT 0")
            self.con.execute("UPDATE rooms SET requires_approval = 1 WHERE department != '' "
                             "AND department NOT LIKE 'Учебное управление%'")
        for old in ("sockets", "blinds"):
            if old in cols:
                try:
                    self.con.execute(f"ALTER TABLE rooms DROP COLUMN {old}")
                except sqlite3.OperationalError:  # SQLite < 3.35: столбец остаётся, но не используется
                    pass

    @contextmanager
    def transaction(self):
        """Транзакция с откатом при ошибке (п. 4.2.3 ТЗ).

        Использование: with db.transaction() as con: ...
        @return соединение sqlite3.Connection внутри транзакции
        """
        con = self.con
        if con.in_transaction:  # вложенный вызов — используем внешнюю транзакцию
            yield con
            return
        con.execute("BEGIN IMMEDIATE")
        try:
            yield con
        except BaseException:
            con.execute("ROLLBACK")
            raise
        else:
            con.execute("COMMIT")

    def query(self, sql: str, params=()) -> list:
        return self.con.execute(sql, params).fetchall()

    def one(self, sql: str, params=()):
        return self.con.execute(sql, params).fetchone()

    def scalar(self, sql: str, params=()):
        row = self.con.execute(sql, params).fetchone()
        return row[0] if row else None

    def close(self) -> None:
        c = getattr(self._local, "con", None)
        if c is not None:
            c.close()
            self._local.con = None
        if self._shared is not None:
            self._shared.close()
            self._shared = None

    def reopen(self) -> None:
        """Закрыть соединение текущего потока и открыть заново (после восстановления)."""
        c = getattr(self._local, "con", None)
        if c is not None:
            c.close()
        self._local = threading.local()
        self.init_schema()

    def is_empty(self) -> bool:
        return (self.scalar("SELECT COUNT(*) FROM users") or 0) == 0

"""Резервное копирование и восстановление базы данных (п. 4.1.1.4, подпункт 8; п. 4.2.4)."""
from __future__ import annotations

import os
import sqlite3

from ..database import REQUIRED_TABLES, Database
from ..domain import AccessError, Role, User, ValidationError


class BackupService:
    def __init__(self, db: Database, journal):
        self.db = db
        self.journal = journal

    def create(self, actor: User, path: str) -> None:
        """Создать резервную копию рабочей БД (SQLite backup API, без остановки программы).

        @param actor администратор
        @param path файл копии
        """
        if actor.role != Role.ADMIN:
            raise AccessError("Резервное копирование доступно только администратору.")
        if os.path.abspath(path) == os.path.abspath(self.db.path):
            raise ValidationError("Нельзя сохранить копию поверх рабочей базы данных.")
        with self.db.transaction():
            self.journal.write(actor, "backup", None, "создание резервной копии", path)
        dst = sqlite3.connect(path)
        try:
            self.db.con.backup(dst)
        finally:
            dst.close()

    @staticmethod
    def check_file(path: str) -> None:
        try:
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            try:
                tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                ok = con.execute("PRAGMA integrity_check").fetchone()[0]
            finally:
                con.close()
        except sqlite3.DatabaseError:
            raise ValidationError("Файл не является базой данных SQLite.") from None
        if not REQUIRED_TABLES <= tables:
            raise ValidationError("Файл не является резервной копией BaumanSpace.")
        if ok != "ok":
            raise ValidationError("Резервная копия повреждена: " + ok)

    def restore(self, actor: User, path: str) -> None:
        """Заменить рабочую БД содержимым резервной копии. Текущая БД сохраняется рядом (*.before_restore).

        @param actor администратор
        @param path файл резервной копии
        @exception ValidationError файл не является корректной копией BaumanSpace
        """
        if actor.role != Role.ADMIN:
            raise AccessError("Восстановление доступно только администратору.")
        self.check_file(path)
        safety = self.db.path + ".before_restore"
        dst = sqlite3.connect(safety)
        try:
            self.db.con.backup(dst)
        finally:
            dst.close()
        src = sqlite3.connect(path)
        try:
            src.backup(self.db.con)
        finally:
            src.close()
        self.db.reopen()
        with self.db.transaction():
            self.journal.write(actor, "backup", None, "восстановление из резервной копии", path)

    def check_integrity(self) -> list:
        """Проверка целостности рабочей БД (п. 4.3.2 ТЗ). Пустой список — ошибок нет."""
        problems = [r[0] for r in self.db.query("PRAGMA integrity_check") if r[0] != "ok"]
        for r in self.db.query("PRAGMA foreign_key_check"):
            problems.append(f"нарушена ссылка: таблица {r[0]}, строка {r[1]} → {r[2]}")
        for r in self.db.query("SELECT id FROM bookings WHERE end_dt <= start_dt OR occ_start > start_dt"):
            problems.append(f"бронь №{r[0]}: некорректный интервал")
        return problems

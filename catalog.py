"""Справочники: аудитории, оборудование, типы аудиторий и мероприятий; временные блокировки."""
from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import datetime

from ..database import Database
from ..domain import AccessError, Role, Room, User, ValidationError, fmt_dt
from .journal import Journal

SIMPLE_TABLES = {
    "room_types": "тип аудитории",
    "equipment": "оборудование",
    "event_types": "тип мероприятия",
}


class CatalogService:
    def __init__(self, db: Database, journal: Journal, clock, letters=None, default_building: str = ""):
        """@param letters соответствие «буква в номере → код корпуса» (Config.number_letters)
        @param default_building корпус для номеров без буквы (Config.default_building)"""
        self.db = db
        self.journal = journal
        self.clock = clock
        self.letters = {k.lower(): v for k, v in (letters or {}).items()}
        # вызывается после установки блокировки: уведомление авторов пересекающихся броней
        self.on_block_added: Callable[[int, datetime, datetime, str], object] | None = None
        self.default_building = default_building

    @staticmethod
    def _require_admin(actor: User) -> None:
        if actor.role != Role.ADMIN:
            raise AccessError("Управление справочниками доступно только администратору.")

    # --- простые справочники ----------------------------------------------
    def items(self, table: str) -> list:
        assert table in SIMPLE_TABLES
        return self.db.query(f"SELECT id, name FROM {table} ORDER BY name")

    def add_item(self, actor: User, table: str, name: str) -> int:
        self._require_admin(actor)
        name = self._check_name(name)
        try:
            with self.db.transaction() as con:
                cur = con.execute(f"INSERT INTO {table}(name) VALUES (?)", (name,))
                self.journal.write(actor, table, cur.lastrowid, "добавление", name)
        except sqlite3.IntegrityError:
            raise ValidationError(f"Запись «{name}» уже существует.") from None
        return cur.lastrowid

    def rename_item(self, actor: User, table: str, item_id: int, name: str) -> None:
        self._require_admin(actor)
        name = self._check_name(name)
        try:
            with self.db.transaction() as con:
                con.execute(f"UPDATE {table} SET name = ? WHERE id = ?", (name, item_id))
                self.journal.write(actor, table, item_id, "редактирование", name)
        except sqlite3.IntegrityError:
            raise ValidationError(f"Запись «{name}» уже существует.") from None

    def delete_item(self, actor: User, table: str, item_id: int) -> None:
        self._require_admin(actor)
        with self.db.transaction() as con:
            name = self.db.scalar(f"SELECT name FROM {table} WHERE id = ?", (item_id,))
            con.execute(f"DELETE FROM {table} WHERE id = ?", (item_id,))
            self.journal.write(actor, table, item_id, "удаление", name or "")

    @staticmethod
    def _check_name(name: str) -> str:
        name = (name or "").strip()
        if not name:
            raise ValidationError("Название не может быть пустым.")
        if len(name) > 100:
            raise ValidationError("Название — не более 100 символов.")
        return name

    # --- аудитории ------------------------------------------------------------
    def rooms(self, building: str = "") -> list:
        sql = ("SELECT r.*, COALESCE(t.name, '') AS type_name FROM rooms r "
               "LEFT JOIN room_types t ON t.id = r.type_id")
        params: tuple = ()
        if building:
            sql += " WHERE r.building = ?"
            params = (building,)
        rows = self.db.query(sql + " ORDER BY r.building, r.number", params)
        eq: dict = {}
        for r in self.db.query("SELECT re.room_id, e.name FROM room_equipment re "
                               "JOIN equipment e ON e.id = re.equipment_id ORDER BY e.name"):
            eq.setdefault(r[0], []).append(r[1])
        return [Room(id=r["id"], building=r["building"], floor=r["floor"], number=r["number"],
                     type_id=r["type_id"], type_name=r["type_name"], capacity=r["capacity"],
                     accessible=bool(r["accessible"]), department=r["department"],
                     requires_approval=bool(r["requires_approval"]),
                     equipment=eq.get(r["id"], [])) for r in rows]

    def room(self, room_id: int) -> Room:
        for r in self.rooms():
            if r.id == room_id:
                return r
        raise ValidationError("Аудитория не найдена.")

    # --- определение корпуса по номеру -------------------------------------------------
    def split_number(self, text: str) -> tuple:
        """Разбор номера с буквой корпуса: «305т» → («Т», «305т»), «к301» → («К», «к301»), «209л» → («Л», «209»).

        Для корпусов, где буква входит в номер в ЭУ (Т, Х, Южное крыло ГУК, Конгресс-центр), номер не меняется;
        для остальных (Л, Э, М) буква отбрасывается, если аудитория с таким номером есть.
        @param text номер, введённый пользователем или прочитанный из файла
        @return (код корпуса или "", номер)
        """
        text = (text or "").strip()
        letters = self.letters
        low = text.lower()
        if low[:1] in letters and len(low) > 1 and low[1:2].isdigit():  # префикс: к301
            return letters[low[:1]], text
        if low[-1:] in letters and len(low) > 1 and (low[-2:-1].isdigit() or low[-2:-1] in ".абвгд"):
            code = letters[low[-1:]]
            bare = text[:-1]
            if self.db.scalar("SELECT 1 FROM rooms WHERE building = ? AND number = ?", (code, text)):
                return code, text
            if self.db.scalar("SELECT 1 FROM rooms WHERE building = ? AND number = ?", (code, bare)):
                return code, bare
            return code, text
        return "", text

    def guess_building(self, number: str) -> str:
        """Корпус по номеру аудитории: по букве; номер без буквы — единственная аудитория с таким номером,
        иначе корпус по умолчанию (ГУК)."""
        code, num = self.split_number(number)
        if code:
            return code
        found = [r[0] for r in self.db.query("SELECT building FROM rooms WHERE number = ?", (num,))]
        if len(found) == 1:
            return found[0]
        return self.default_building

    def resolve_room(self, building: str, number: str):
        """Найти аудиторию по корпусу и номеру; корпус может быть пустым (определяется по номеру).

        @return идентификатор аудитории
        @exception ValueError аудитория не найдена или номер неоднозначен
        """
        building = (building or "").strip()
        code, num = self.split_number(number)
        candidates = [(building or code, num)] if (building or code) else []
        if not candidates:
            rows = self.db.query("SELECT id, building FROM rooms WHERE lower(number) = lower(?)", (num,))
            if len(rows) == 1:
                return rows[0]["id"]
            if len(rows) > 1:
                raise ValueError(f"номер «{number}» есть в нескольких корпусах ({', '.join(r[1] for r in rows)}) — "
                                 "укажите корпус")
            candidates = [(self.default_building, num)]
        for b, n in candidates + ([(building, number.strip())] if building else []):
            row = self.db.one("SELECT id FROM rooms WHERE lower(building) = lower(?) AND lower(number) = lower(?)",
                              (b, n))
            if row:
                return row["id"]
        raise ValueError(f"аудитория «{number}»{' в корпусе «' + building + '»' if building else ''} "
                         "отсутствует в справочнике")

    # --- корпуса ---------------------------------------------------------------
    def buildings(self) -> list:
        """Коды корпусов из справочника (для списков выбора)."""
        return [r[0] for r in self.db.query("SELECT code FROM buildings ORDER BY code")]

    def building_rows(self) -> list:
        """Корпуса с числом аудиторий в каждом."""
        return self.db.query("SELECT b.*, (SELECT COUNT(*) FROM rooms r WHERE r.building = b.code) AS rooms "
                             "FROM buildings b ORDER BY b.code")

    def room_count(self) -> int:
        return self.db.scalar("SELECT COUNT(*) FROM rooms") or 0

    @staticmethod
    def _check_building(code: str, name: str, address: str) -> tuple:
        code, name, address = (code or "").strip(), (name or "").strip(), (address or "").strip()
        if not code or len(code) > 10:
            raise ValidationError("Код корпуса: обязательное поле, не более 10 символов (например, ГЗ, УЛК).")
        if not name or len(name) > 100:
            raise ValidationError("Название корпуса: обязательное поле, не более 100 символов.")
        if len(address) > 200:
            raise ValidationError("Адрес — не более 200 символов.")
        return code, name, address

    def save_building(self, actor: User, building_id, code: str, name: str, address: str = "") -> int:
        """Добавить или изменить корпус. При смене кода он меняется и у всех аудиторий корпуса.

        @param actor администратор
        @param building_id идентификатор (None — новый корпус)
        @param code краткое обозначение (уникально)
        @param name полное название
        @param address адрес
        @return идентификатор корпуса
        """
        self._require_admin(actor)
        code, name, address = self._check_building(code, name, address)
        try:
            with self.db.transaction() as con:
                if building_id is None:
                    building_id = con.execute("INSERT INTO buildings(code, name, address) VALUES (?,?,?)",
                                              (code, name, address)).lastrowid
                    self.journal.write(actor, "building", building_id, "добавление", f"{code} — {name}")
                else:
                    old = self.db.scalar("SELECT code FROM buildings WHERE id = ?", (building_id,))
                    con.execute("UPDATE buildings SET code=?, name=?, address=? WHERE id=?",
                                (code, name, address, building_id))
                    if old != code:
                        con.execute("UPDATE rooms SET building = ? WHERE building = ?", (code, old))
                    self.journal.write(actor, "building", building_id, "редактирование",
                                       f"{old} → {code} — {name}" if old != code else f"{code} — {name}")
        except sqlite3.IntegrityError:
            raise ValidationError(f"Корпус с кодом «{code}» уже есть в справочнике.") from None
        return building_id

    def delete_building(self, actor: User, building_id: int) -> None:
        self._require_admin(actor)
        code = self.db.scalar("SELECT code FROM buildings WHERE id = ?", (building_id,))
        if self.db.scalar("SELECT COUNT(*) FROM rooms WHERE building = ?", (code,)):
            raise ValidationError(f"В корпусе {code} есть аудитории — сначала удалите или перенесите их.")
        with self.db.transaction() as con:
            con.execute("DELETE FROM buildings WHERE id = ?", (building_id,))
            self.journal.write(actor, "building", building_id, "удаление", code or "")

    def room_equipment_ids(self, room_id: int) -> set:
        return {r[0] for r in self.db.query("SELECT equipment_id FROM room_equipment WHERE room_id = ?",
                                            (room_id,))}

    @staticmethod
    def validate_room(building, floor, number, capacity) -> tuple:
        building = (building or "").strip()
        number = (number or "").strip()
        if not building or len(building) > 50:
            raise ValidationError("Корпус: обязательное поле, не более 50 символов.")
        if not number or len(number) > 20:
            raise ValidationError("Номер аудитории: обязательное поле, не более 20 символов.")
        try:
            floor = int(floor)
        except (TypeError, ValueError):
            raise ValidationError("Этаж должен быть целым числом от -1 до 20.") from None
        if not -1 <= floor <= 20:
            raise ValidationError("Этаж должен быть целым числом от -1 до 20.")
        try:
            capacity = int(capacity)
        except (TypeError, ValueError):
            raise ValidationError("Вместимость должна быть целым числом от 1 до 500.") from None
        if not 1 <= capacity <= 500:
            raise ValidationError("Вместимость должна быть целым числом от 1 до 500.")
        return building, floor, number, capacity

    def save_room(self, actor: User, room_id, building, floor, number, type_id, capacity,
                  accessible: bool, department: str, equipment_ids, requires_approval: bool = False) -> int:
        self._require_admin(actor)
        building, floor, number, capacity = self.validate_room(building, floor, number, capacity)
        if self.db.scalar("SELECT 1 FROM buildings WHERE code = ?", (building,)) is None:
            raise ValidationError(f"Корпуса «{building}» нет в справочнике корпусов.")
        department = (department or "").strip()
        if len(department) > 200:
            raise ValidationError("Подразделение — не более 200 символов.")
        vals = (building, floor, number, type_id, capacity, int(accessible), department, int(requires_approval))
        try:
            with self.db.transaction() as con:
                if room_id is None:
                    cur = con.execute("INSERT INTO rooms(building, floor, number, type_id, capacity, accessible, "
                                      "department, requires_approval) VALUES (?,?,?,?,?,?,?,?)", vals)
                    room_id = cur.lastrowid
                    action = "добавление"
                else:
                    con.execute("UPDATE rooms SET building=?, floor=?, number=?, type_id=?, capacity=?, "
                                "accessible=?, department=?, requires_approval=? WHERE id=?", vals + (room_id,))
                    action = "редактирование"
                con.execute("DELETE FROM room_equipment WHERE room_id = ?", (room_id,))
                con.executemany("INSERT INTO room_equipment(room_id, equipment_id) VALUES (?,?)",
                                [(room_id, e) for e in set(equipment_ids)])
                self.journal.write(actor, "room", room_id, action, f"{building}, ауд. {number}")
        except sqlite3.IntegrityError:
            raise ValidationError(f"Аудитория {number} в корпусе {building} уже есть в справочнике.") from None
        return room_id

    def delete_room(self, actor: User, room_id: int) -> None:
        self._require_admin(actor)
        if self.db.scalar("SELECT COUNT(*) FROM bookings WHERE room_id = ?", (room_id,)):
            raise ValidationError("Аудитория используется в бронированиях и не может быть удалена.")
        room = self.room(room_id)
        with self.db.transaction() as con:
            con.execute("DELETE FROM rooms WHERE id = ?", (room_id,))
            self.journal.write(actor, "room", room_id, "удаление", room.title)

    # --- избранные аудитории ------------------------------------------------------
    def favorite_ids(self, user_id: int) -> set:
        return {r[0] for r in self.db.query("SELECT room_id FROM favorites WHERE user_id = ?", (user_id,))}

    def toggle_favorite(self, user_id: int, room_id: int) -> bool:
        """Добавить аудиторию в избранное или убрать из него.

        @return True — аудитория теперь в избранном
        """
        with self.db.transaction() as con:
            if con.execute("SELECT 1 FROM favorites WHERE user_id = ? AND room_id = ?", (user_id, room_id)).fetchone():
                con.execute("DELETE FROM favorites WHERE user_id = ? AND room_id = ?", (user_id, room_id))
                return False
            con.execute("INSERT INTO favorites(user_id, room_id) VALUES (?, ?)", (user_id, room_id))
            return True

    def match_number(self, room: Room, text: str) -> bool:
        """Подходит ли аудитория под введённый номер (часть номера; буква корпуса учитывается: «305т», «209л»)."""
        text = (text or "").strip().lower()
        if not text:
            return True
        if text in room.number.lower():
            return True
        code, num = self.split_number(text)
        return bool(code) and room.building == code and num.lower() in room.number.lower()

    # --- временные блокировки -------------------------------------------------
    def blocks(self, room_id=None, only_actual: bool = True) -> list:
        sql = ("SELECT b.*, r.building, r.number FROM blocks b JOIN rooms r ON r.id = b.room_id WHERE 1=1")
        params = []
        if room_id:
            sql += " AND b.room_id = ?"
            params.append(room_id)
        if only_actual:
            sql += " AND b.end_dt > ?"
            params.append(fmt_dt(self.clock()))
        return self.db.query(sql + " ORDER BY b.start_dt", params)

    def add_block(self, actor: User, room_id: int, start: datetime, end: datetime, reason: str) -> int:
        self._require_admin(actor)
        reason = (reason or "").strip()
        if not reason:
            raise ValidationError("Укажите причину блокировки.")
        if len(reason) > 500:
            raise ValidationError("Причина — не более 500 символов.")
        if end <= start:
            raise ValidationError("Окончание блокировки должно быть позже начала.")
        with self.db.transaction() as con:
            cur = con.execute("INSERT INTO blocks(room_id, start_dt, end_dt, reason, created_by) VALUES (?,?,?,?,?)",
                              (room_id, fmt_dt(start), fmt_dt(end), reason, actor.id))
            self.journal.write(actor, "block", cur.lastrowid, "установка блокировки",
                               f"ауд. id={room_id}, {fmt_dt(start)} – {fmt_dt(end)}: {reason}")
        if self.on_block_added is not None:
            self.on_block_added(room_id, start, end, reason)
        return cur.lastrowid

    def delete_block(self, actor: User, block_id: int) -> None:
        self._require_admin(actor)
        with self.db.transaction() as con:
            con.execute("DELETE FROM blocks WHERE id = ?", (block_id,))
            self.journal.write(actor, "block", block_id, "снятие блокировки")

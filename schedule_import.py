"""Импорт основного расписания занятий из CSV (п. 4.1.2.3, 4.5.2 ТЗ)."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from ..config import to_minutes
from ..database import Database
from ..domain import User, ValidationError, fmt_dt
from .journal import Journal

COLUMNS = {
    "date": "дата",
    "start": "время начала",
    "end": "время окончания",
    "building": "корпус",
    "room": "номер аудитории",
    "discipline": "дисциплина",
    "teacher": "преподаватель",
}
MAX_ROWS = 20_000


@dataclass
class ImportResult:
    total: int = 0
    accepted: int = 0
    rejected: list = field(default_factory=list)       # (номер строки, причина)
    conflicting_bookings: list = field(default_factory=list)  # id подтверждённых броней

    @property
    def rejected_count(self) -> int:
        return len(self.rejected)


def read_csv(path: str):
    import pandas as pd
    last_error = None
    for enc in ("utf-8-sig", "cp1251"):
        try:
            df = pd.read_csv(path, sep=";", dtype=str, encoding=enc, keep_default_na=False)
            break
        except UnicodeDecodeError as e:
            last_error = e
        except Exception as e:  # pandas.errors.ParserError и др.
            raise ValidationError(f"Не удалось прочитать CSV-файл: {e}") from None
    else:
        raise ValidationError(f"Кодировка файла не UTF-8 и не Windows-1251 ({last_error}).")
    df.columns = [str(c).strip().lower() for c in df.columns]
    if COLUMNS["building"] not in df.columns:  # колонка «корпус» необязательна — корпус определяется по номеру
        df[COLUMNS["building"]] = ""
    missing = [v for v in COLUMNS.values() if v not in df.columns]
    if missing:
        raise ValidationError("В заголовке файла нет колонок: " + ", ".join(f"«{m}»" for m in missing) +
                              ". Разделитель — точка с запятой.")
    if len(df) == 0:
        raise ValidationError("Файл не содержит строк с данными.")
    if len(df) > MAX_ROWS:
        raise ValidationError(f"Файл содержит {len(df)} строк; допускается не более {MAX_ROWS}.")
    return df


def parse_date(s: str):
    s = s.strip()
    for f in ("%d.%m.%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, f).date()
        except ValueError:
            pass
    raise ValueError("некорректная дата (ожидается ДД.ММ.ГГГГ)")


class ScheduleImporter:
    def __init__(self, db: Database, journal: Journal, clock, catalog=None):
        self.db = db
        self.journal = journal
        self.clock = clock
        self.catalog = catalog  # для определения корпуса по номеру аудитории
        # уведомление авторов подтверждённых броней, пересёкшихся с загруженными занятиями
        self.on_conflicts: Callable[[list, str], object] | None = None

    def run(self, actor: User, path: str, progress: Callable[[int, int], None] | None = None) -> ImportResult:
        """Импорт расписания: строки с ошибками пропускаются, остальные сохраняются в одной транзакции.

        @param actor администратор
        @param path путь к CSV-файлу
        @param progress функция progress(обработано, всего) для индикатора
        @return ImportResult: принято, отклонено с причинами, пересекающиеся брони
        """
        df = read_csv(path)
        rooms = {(r["building"].strip().lower(), r["number"].strip().lower()): r["id"]
                 for r in self.db.query("SELECT id, building, number FROM rooms")}
        res = ImportResult(total=len(df))
        rows = []
        resolved: dict = {}
        seen = set()
        c = COLUMNS
        for i, rec in enumerate(df.to_dict("records")):
            line = i + 2  # строка 1 — заголовок
            try:
                d = parse_date(rec[c["date"]])
                try:
                    s, e = to_minutes(rec[c["start"]]), to_minutes(rec[c["end"]])
                except (ValueError, AttributeError):
                    raise ValueError("некорректное время (ожидается ЧЧ:ММ)") from None
                if e <= s:
                    raise ValueError("время окончания не позже времени начала")
                key = (rec[c["building"]].strip().lower(), rec[c["room"]].strip().lower())
                if key not in rooms:
                    if key not in resolved:
                        if self.catalog is None:
                            raise ValueError(f"аудитория «{rec[c['room']]}» в корпусе «{rec[c['building']]}» "
                                             f"отсутствует в справочнике")
                        resolved[key] = self.catalog.resolve_room(rec[c["building"]], rec[c["room"]])
                    rooms[key] = resolved[key]
                base = datetime.combine(d, datetime.min.time())
                if e > 24 * 60:
                    raise ValueError("время окончания позже 24:00")
                st = fmt_dt(base + timedelta(minutes=s))
                en = fmt_dt(base + timedelta(minutes=e))
                sig = (rooms[key], st, en)
                if sig in seen:
                    raise ValueError("повтор строки в файле")
                seen.add(sig)
                rows.append((rooms[key], st, en, rec[c["discipline"]].strip()[:200],
                             rec[c["teacher"]].strip()[:200], line))
            except ValueError as ex:
                res.rejected.append((line, str(ex)))
            if progress and i % 500 == 0:
                progress(i, res.total)
        with self.db.transaction() as con:
            for room_id, st, en, disc, teacher, line in rows:
                cur = con.execute("INSERT OR IGNORE INTO schedule(room_id, start_dt, end_dt, discipline, teacher) "
                                  "VALUES (?,?,?,?,?)", (room_id, st, en, disc, teacher))
                if cur.rowcount == 0:
                    res.rejected.append((line, "занятие уже загружено ранее"))
                    continue
                res.accepted += 1
                for b in con.execute("SELECT id FROM bookings WHERE is_deleted=0 AND room_id=? AND "
                                     "status='approved' AND occ_start < ? AND ? < end_dt", (room_id, en, st)):
                    res.conflicting_bookings.append(b[0])
            self.journal.write(actor, "schedule", None, "импорт расписания",
                               f"{path}: принято {res.accepted}, отклонено {res.rejected_count}")
        res.rejected.sort()
        res.conflicting_bookings = sorted(set(res.conflicting_bookings))
        if res.conflicting_bookings and self.on_conflicts is not None:
            self.on_conflicts(res.conflicting_bookings, "занятием по обновлённому расписанию")
        if progress:
            progress(res.total, res.total)
        return res

    def count(self) -> int:
        return self.db.scalar("SELECT COUNT(*) FROM schedule") or 0

    def clear(self, actor: User) -> None:
        with self.db.transaction() as con:
            con.execute("DELETE FROM schedule")
            self.journal.write(actor, "schedule", None, "очистка расписания")

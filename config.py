"""Загрузка файла конфигурации (JSON, UTF-8, п. 4.5.2 ТЗ)."""
from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field
from datetime import date, timedelta

from .domain import Role

DEFAULT_CONFIG = {
    "database": "data/bauman_space.db",
    "log_file": "logs/bauman_space.log",
    "work_start": "08:00",
    "work_end": "21:00",
    # шаг времени брони: 5 минут, чтобы можно было бронировать точно на время пары (10:10–11:40)
    "slot_minutes": 5,
    # расписание звонков МГТУ (со второго семестра 2024–2025 уч. г.): [название, начало, окончание];
    # у 3-й пары два варианта — до и после обеденного перерыва
    "pairs": [["1 пара", "08:30", "10:00"], ["2 пара", "10:10", "11:40"],
              ["3 пара (до обеда)", "11:50", "13:20"], ["3 пара (после обеда)", "12:25", "13:55"],
              ["4 пара", "14:05", "15:35"], ["5 пара", "15:55", "17:25"], ["6 пара", "17:35", "19:05"],
              ["7 пара", "19:15", "20:45"]],
    "prep_minutes": 15,
    "cancel_before_hours": 2,
    # буквы в номере аудитории, обозначающие корпус (305т, 204х, 417ю, к301, 209л); номер без буквы — ГУК
    "number_letters": {"т": "Т", "х": "Х", "ю": "ГУК", "к": "К", "л": "Л", "э": "Э", "м": "М"},
    "default_building": "ГУК",
    # дата начала семестра: от неё считаются учебные недели (нечётная — числитель, чётная — знаменатель)
    "semester_start": "2026-09-01",
    # последний день занятий семестра (до него формируется учебное расписание в демонстрационных данных)
    "semester_end": "2026-12-27",
    # рабочие дни недели (1 — понедельник … 7 — воскресенье)
    "work_days": [1, 2, 3, 4, 5, 6],
    # нерабочие праздничные дни: "ММ-ДД" — ежегодно, "ГГГГ-ММ-ДД" — конкретная дата (переносы выходных)
    "holidays": ["01-01", "01-02", "01-03", "01-04", "01-05", "01-06", "01-07", "01-08",
                 "02-23", "03-08", "05-01", "05-09", "06-12", "11-04"],
    "login_attempts": 5,
    "lockout_minutes": 5,
    "limits": {
        "student": {"horizon_days": 30, "max_minutes": 240, "max_active": 5},
        "teacher": {"horizon_days": 120, "max_minutes": 480, "max_active": 20},
        "admin": {"horizon_days": 365, "max_minutes": None, "max_active": None},
    },
}


WEEKDAYS = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]


@dataclass
class RoleLimits:
    horizon_days: int
    max_minutes: int | None   # None — в пределах рабочего дня
    max_active: int | None    # None — без ограничения


@dataclass
class Config:
    base_dir: str
    database: str
    log_file: str
    work_start: str
    work_end: str
    slot_minutes: int
    prep_minutes: int
    cancel_before_hours: int
    login_attempts: int
    lockout_minutes: int
    number_letters: dict = field(default_factory=dict)
    pairs: list = field(default_factory=list)
    default_building: str = "ГУК"
    semester_start: str = "2026-09-01"
    semester_end: str = "2026-12-27"
    work_days: list = field(default_factory=lambda: [1, 2, 3, 4, 5, 6])
    holidays: list = field(default_factory=list)
    limits: dict = field(default_factory=dict)

    def limits_for(self, role: Role) -> RoleLimits:
        return self.limits[role.value]

    @property
    def work_start_min(self) -> int:
        return to_minutes(self.work_start)

    @property
    def work_end_min(self) -> int:
        return to_minutes(self.work_end)

    def day_off_reason(self, d: date) -> str:
        """Причина, по которой день нерабочий, или пустая строка для рабочего дня.

        @param d проверяемая дата
        @return «праздничный день», «выходной день (воскресенье)» или ""
        """
        if d.isoformat() in self.holidays or d.strftime("%m-%d") in self.holidays:
            return "праздничный день"
        if d.isoweekday() not in self.work_days:
            return f"выходной день ({WEEKDAYS[d.isoweekday() - 1]})"
        return ""

    def study_week(self, d: date) -> int:
        """Номер учебной недели: неделя, содержащая дату начала семестра, — первая (недели с понедельника).

        @param d дата
        @return номер недели (0 и меньше — до начала семестра)
        """
        start = date.fromisoformat(self.semester_start)
        monday0 = start - timedelta(days=start.weekday())
        return (d - monday0).days // 7 + 1

    def semester_last_day(self) -> date:
        """Последний день занятий семестра (semester_end)."""
        return date.fromisoformat(self.semester_end)

    def week_kind(self, d: date) -> str:
        """«числитель» для нечётной учебной недели, «знаменатель» — для чётной."""
        return "числитель" if self.study_week(d) % 2 else "знаменатель"

    def pair_list(self) -> list:
        """Пары как список (название, начало, окончание); допускается и запись [начало, окончание]."""
        result = []
        for i, p in enumerate(self.pairs, start=1):
            result.append(tuple(p) if len(p) == 3 else (f"{i} пара", p[0], p[1]))
        return result

    def pair_titles(self) -> list:
        """Подписи пар для списков выбора: «2 пара 10:10–11:40»."""
        return [f"{name} {s}–{e}" for name, s, e in self.pair_list()]

    def is_working_day(self, d: date) -> bool:
        return not self.day_off_reason(d)

    def abs_path(self, p: str) -> str:
        return p if os.path.isabs(p) else os.path.join(self.base_dir, p)


def to_minutes(hhmm: str) -> int:
    hours, minutes = hhmm.strip().split(":")
    h, m = int(hours), int(minutes)
    if not (0 <= h <= 24 and 0 <= m < 60):
        raise ValueError(hhmm)
    return h * 60 + m


def from_minutes(total: int) -> str:
    return f"{total // 60:02d}:{total % 60:02d}"


def app_dir() -> str:
    """Каталог программы (рядом с exe в дистрибутиве или с main.py)."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_config(path: str | None = None, base_dir: str | None = None) -> Config:
    base_dir = base_dir or app_dir()
    path = path or os.path.join(base_dir, "config.json")
    data = json.loads(json.dumps(DEFAULT_CONFIG))
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            user = json.load(f)
        limits = user.pop("limits", {})
        data.update(user)
        for role, vals in limits.items():
            data["limits"].setdefault(role, {}).update(vals)
    else:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_CONFIG, f, ensure_ascii=False, indent=2)
    limits = {r: RoleLimits(**v) for r, v in data.pop("limits").items()}
    cfg = Config(base_dir=base_dir, limits=limits, **data)
    if cfg.work_start_min >= cfg.work_end_min:
        raise ValueError("work_start должно быть раньше work_end")
    if date.fromisoformat(cfg.semester_start) >= date.fromisoformat(cfg.semester_end):  # ValueError при неверной дате
        raise ValueError("semester_end должно быть позже semester_start")
    if cfg.slot_minutes not in (5, 10, 15, 30, 60):
        raise ValueError("slot_minutes: допускается 5, 10, 15, 30 или 60")
    for _name, s, e in cfg.pair_list():
        if to_minutes(s) >= to_minutes(e):
            raise ValueError(f"pairs: неверный интервал пары {s}–{e}")
    if not cfg.work_days or any(not 1 <= int(x) <= 7 for x in cfg.work_days):
        raise ValueError("work_days: номера дней недели от 1 до 7")
    return cfg

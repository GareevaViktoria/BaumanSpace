"""Классы предметной области BaumanSpace: роли, статусы, сущности и исключения."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum

DT_FMT = "%Y-%m-%d %H:%M"
DATE_FMT = "%Y-%m-%d"


class Role(str, Enum):
    STUDENT = "student"
    TEACHER = "teacher"
    ADMIN = "admin"

    @property
    def title(self) -> str:  # type: ignore[override]  # подпись для интерфейса вместо str.title()
        return {"student": "Студент", "teacher": "Преподаватель", "admin": "Администратор"}[self.value]


class Status(str, Enum):
    DRAFT = "draft"
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    COMPLETED = "completed"
    RETURNED = "returned"   # возвращена администратором на доработку

    @property
    def title(self) -> str:  # type: ignore[override]  # подпись для интерфейса вместо str.title()
        return STATUS_TITLES[self]


STATUS_TITLES = {
    Status.DRAFT: "черновик",
    Status.PENDING: "на согласовании",
    Status.APPROVED: "подтверждена",
    Status.REJECTED: "отклонена",
    Status.CANCELLED: "отменена",
    Status.COMPLETED: "завершена",
    Status.RETURNED: "возвращена на доработку",
}

# Статусы, которые учитываются в лимите «число активных заявок и броней»
ACTIVE_STATUSES = (Status.DRAFT, Status.PENDING, Status.APPROVED, Status.RETURNED)


class Recurrence(str, Enum):
    NONE = "none"
    WEEKLY = "weekly"
    ODD_WEEKS = "odd"    # числитель — нечётная учебная неделя
    EVEN_WEEKS = "even"  # знаменатель — чётная учебная неделя

    @property
    def title(self) -> str:  # type: ignore[override]  # подпись для интерфейса вместо str.title()
        return {"none": "разовая", "weekly": "еженедельно",
                "odd": "по числителю", "even": "по знаменателю"}[self.value]


class AppError(Exception):
    """Ошибка, сообщение которой показывается пользователю."""


class ValidationError(AppError):
    pass


class AccessError(AppError):
    pass


@dataclass
class User:
    id: int
    login: str
    last_name: str
    first_name: str
    middle_name: str
    role: Role
    is_active: bool
    is_blocked: bool

    @property
    def full_name(self) -> str:
        parts = [self.last_name, self.first_name, self.middle_name]
        return " ".join(p for p in parts if p)

    @property
    def short_name(self) -> str:
        initials = "".join(f"{p[0]}." for p in (self.first_name, self.middle_name) if p)
        return f"{self.last_name} {initials}".strip()


@dataclass
class Room:
    id: int
    building: str
    floor: int
    number: str
    type_id: int | None
    type_name: str
    capacity: int
    accessible: bool
    department: str               # подразделение, за которым закреплена аудитория
    requires_approval: bool = False  # бронирование только по согласованию с подразделением
    equipment: list = field(default_factory=list)  # названия оборудования

    @property
    def title(self) -> str:  # type: ignore[override]  # подпись для интерфейса вместо str.title()
        return f"{self.building}, ауд. {self.number}"


@dataclass
class Interval:
    """Полуоткрытый интервал времени [start, end)."""
    start: datetime
    end: datetime

    def overlaps(self, other: Interval) -> bool:
        """Проверка пересечения полуоткрытых интервалов: start < other.end и other.start < end.

        @param other другой интервал
        @return True, если у интервалов есть общее время (касание границ не считается)
        """
        return self.start < other.end and other.start < self.end


@dataclass
class BookingRequest:
    """Параметры бронирования (п. 4.1.2.1 ТЗ)."""
    room_id: int
    day: date
    start: str          # "HH:MM"
    end: str            # "HH:MM"
    participants: int
    event_type_id: int | None
    comment: str = ""
    prep: bool = False
    recurrence: Recurrence = Recurrence.NONE
    repeats: int = 1


@dataclass
class Conflict:
    day: date
    reason: str


@dataclass
class SeriesCheck:
    """Результат проверки каждой даты серии."""
    ok_dates: list
    conflicts: list  # list[Conflict]


def fmt_dt(dt: datetime) -> str:
    return dt.strftime(DT_FMT)


def parse_dt(s: str) -> datetime:
    return datetime.strptime(s, DT_FMT)


def ru_date(d) -> str:
    if isinstance(d, str):
        d = datetime.strptime(d[:10], DATE_FMT).date()
    return d.strftime("%d.%m.%Y")

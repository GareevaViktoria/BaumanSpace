"""Бронирование: проверка правил, пересечений, регулярные серии, согласование заявок."""
from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable
from datetime import date, datetime, timedelta

from ..config import Config, from_minutes, to_minutes
from ..database import Database
from ..domain import (
    ACTIVE_STATUSES,
    AccessError,
    BookingRequest,
    Conflict,
    Recurrence,
    Role,
    SeriesCheck,
    Status,
    User,
    ValidationError,
    fmt_dt,
    parse_dt,
    ru_date,
)
from .journal import Journal

# Статусы броней, которые занимают аудиторию (заявки «на согласовании» не занимают)
OCCUPYING = (Status.APPROVED.value, Status.COMPLETED.value)

BOOKING_SELECT = """
SELECT b.*, r.building, r.number AS room_number, r.capacity,
       u.login, u.last_name, u.first_name, u.middle_name, u.role AS user_role,
       COALESCE(e.name, '') AS event_type
FROM bookings b
JOIN rooms r ON r.id = b.room_id
JOIN users u ON u.id = b.user_id
LEFT JOIN event_types e ON e.id = b.event_type_id
WHERE b.is_deleted = 0
"""


def series_dates(first: date, recurrence: Recurrence, repeats: int, week_of=None) -> list:
    """Даты регулярной серии. Для числителя/знаменателя берётся номер учебной недели.

    @param first первая дата серии
    @param recurrence вид регулярности
    @param repeats число повторений (для разовой брони не используется)
    @param week_of функция «дата → номер учебной недели» (Config.study_week); по умолчанию — неделя ISO 8601
    @return список дат серии
    """
    week_of = week_of or (lambda d: d.isocalendar()[1])
    if recurrence == Recurrence.NONE:
        return [first]
    result: list = []
    d = first
    while len(result) < repeats:
        week = week_of(d)
        if (recurrence == Recurrence.WEEKLY
                or (recurrence == Recurrence.EVEN_WEEKS and week % 2 == 0)
                or (recurrence == Recurrence.ODD_WEEKS and week % 2 == 1)):
            result.append(d)
        d += timedelta(days=7)
    return result


class BookingService:
    def __init__(self, db: Database, cfg: Config, journal: Journal, clock, catalog):
        self.db = db
        self.catalog = catalog
        self.cfg = cfg
        self.journal = journal
        self.clock = clock
        # вызывается, когда бронь отменена, отклонена или удалена (отмена заявок на оборудование)
        self.on_closed: Callable[[int, str], None] | None = None

    # ------------------------------------------------------------------ правила
    def _parse_times(self, start: str, end: str) -> tuple:
        try:
            s, e = to_minutes(start), to_minutes(end)
        except (ValueError, AttributeError):
            raise ValidationError("Время указывается в формате ЧЧ:ММ.") from None
        slot = self.cfg.slot_minutes
        if s % slot or e % slot:
            raise ValidationError(f"Время начала и окончания должно быть кратно {slot} минутам.")
        if e <= s:
            raise ValidationError("Время окончания должно быть позже времени начала.")
        return s, e

    def validate_request(self, user: User, req: BookingRequest) -> tuple:
        """Проверка полей заявки, не зависящих от даты. Возвращает (начало, конец) в минутах.

        @param user автор заявки (определяет лимиты роли)
        @param req параметры бронирования
        @return кортеж (начало, окончание) в минутах от начала суток
        @exception ValidationError при нарушении правил
        """
        s, e = self._parse_times(req.start, req.end)
        if not isinstance(req.participants, int) or not 1 <= req.participants <= 500:
            raise ValidationError("Количество участников — целое число от 1 до 500.")
        if req.recurrence != Recurrence.NONE and not 2 <= req.repeats <= 16:
            raise ValidationError("Число повторений регулярной брони — от 2 до 16.")
        if len(req.comment or "") > 500:
            raise ValidationError("Комментарий — не более 500 символов.")
        if req.event_type_id is None:
            raise ValidationError("Укажите тип мероприятия.")
        room = self.db.one("SELECT capacity, building, number FROM rooms WHERE id = ?", (req.room_id,))
        if room is None:
            raise ValidationError("Аудитория не найдена.")
        if req.participants > room["capacity"]:
            raise ValidationError(f"Вместимость аудитории {room['number']} — {room['capacity']} чел., "
                                  f"что меньше числа участников ({req.participants}).")
        limits = self.cfg.limits_for(user.role)
        if limits.max_minutes is not None and e - s > limits.max_minutes:
            raise ValidationError(f"Максимальная длительность одной брони для роли «{user.role.title}» — "
                                  f"{limits.max_minutes // 60} ч.")
        return s, e

    def interval(self, day: date, s: int, e: int, prep: bool) -> tuple:
        start = datetime.combine(day, datetime.min.time()) + timedelta(minutes=s)
        end = datetime.combine(day, datetime.min.time()) + timedelta(minutes=e)
        occ = start - timedelta(minutes=self.cfg.prep_minutes if prep else 0)
        return start, end, occ

    def conflicts(self, room_id: int, occ_start: datetime, end: datetime, exclude_id=None) -> list:
        """Пересечения с расписанием, блокировками и подтверждёнными бронями (полуоткрытые интервалы).

        @param room_id аудитория
        @param occ_start начало занятости с учётом подготовки
        @param end окончание брони
        @param exclude_id бронь, исключаемая из проверки (при редактировании)
        @return список описаний пересечений; пустой — пересечений нет
        """
        a, b = fmt_dt(occ_start), fmt_dt(end)
        found = []
        for r in self.db.query("SELECT start_dt, end_dt, discipline FROM schedule "
                               "WHERE room_id = ? AND start_dt < ? AND ? < end_dt", (room_id, b, a)):
            found.append(f"занятие по расписанию {r['start_dt'][11:]}–{r['end_dt'][11:]} ({r['discipline']})")
        for r in self.db.query("SELECT start_dt, end_dt, reason FROM blocks "
                               "WHERE room_id = ? AND start_dt < ? AND ? < end_dt", (room_id, b, a)):
            found.append(f"блокировка {r['start_dt'][5:]}–{r['end_dt'][5:]} ({r['reason']})")
        params: list = [room_id, b, a, *OCCUPYING]
        sql = ("SELECT id, occ_start, end_dt FROM bookings WHERE is_deleted = 0 AND room_id = ? "
               "AND occ_start < ? AND ? < end_dt AND status IN (?, ?)")
        if exclude_id is not None:
            sql += " AND id != ?"
            params.append(exclude_id)
        for r in self.db.query(sql, params):
            found.append(f"подтверждённая бронь №{r['id']} {r['occ_start'][11:]}–{r['end_dt'][11:]}")
        return found

    def check_date(self, user: User, room_id: int, day: date, s: int, e: int, prep: bool,
                   exclude_id=None) -> list:
        """Причины, по которым бронь на дату невозможна (пустой список — можно).

        @param user автор
        @param room_id аудитория
        @param day дата
        @param s начало, минуты
        @param e окончание, минуты
        @param prep требуется ли подготовка
        @param exclude_id бронь, исключаемая из проверки
        @return список причин отказа
        """
        reasons = []
        now = self.clock()
        start, end, occ = self.interval(day, s, e, prep)
        limits = self.cfg.limits_for(user.role)
        if start <= now:
            reasons.append("дата и время уже прошли")
        off = self.cfg.day_off_reason(day)
        if off:
            reasons.append(off)
        if day > now.date() + timedelta(days=limits.horizon_days):
            reasons.append(f"за пределами горизонта бронирования ({limits.horizon_days} дн.)")
        occ_min = s - (self.cfg.prep_minutes if prep else 0)
        if occ_min < self.cfg.work_start_min or e > self.cfg.work_end_min:
            reasons.append(f"вне рабочего времени ({self.cfg.work_start}–{self.cfg.work_end}"
                           f"{', с учётом подготовки' if prep else ''})")
        if self.db.scalar("SELECT 1 FROM rooms WHERE id = ?", (room_id,)) is None:
            reasons.append("аудитория не найдена")
        reasons.extend(self.conflicts(room_id, occ, end, exclude_id))
        return reasons

    def check_series(self, user: User, req: BookingRequest, exclude_id=None) -> SeriesCheck:
        """Проверить каждую дату серии отдельно (рисунок «Схема алгоритма проверки пересечений»).

        @param user автор
        @param req параметры бронирования
        @param exclude_id бронь, исключаемая из проверки
        @return SeriesCheck: свободные даты и конфликты
        """
        s, e = self.validate_request(user, req)
        ok, bad = [], []
        for d in series_dates(req.day, req.recurrence, req.repeats, self.cfg.study_week):
            reasons = self.check_date(user, req.room_id, d, s, e, req.prep, exclude_id)
            if reasons:
                bad.append(Conflict(d, "; ".join(reasons)))
            else:
                ok.append(d)
        return SeriesCheck(ok, bad)

    def suggest_slots(self, user: User, room_id: int, day: date, start: str, end: str, prep: bool = False,
                      limit: int = 8, exclude_id=None) -> list:
        """Подбор ближайшего свободного времени той же длительности в той же аудитории в тот же день.

        Перебираются начала с шагом 15 минут и начала пар в пределах рабочего времени; подходящие интервалы
        сортируются по удалённости от желаемого начала.
        @param user автор (определяет горизонт и лимит длительности)
        @param room_id аудитория
        @param day дата
        @param start желаемое начало ЧЧ:ММ
        @param end желаемое окончание ЧЧ:ММ (задаёт длительность)
        @param prep требуется ли подготовка
        @param limit максимальное число вариантов
        @param exclude_id бронь, исключаемая из проверки
        @return список пар (начало ЧЧ:ММ, окончание ЧЧ:ММ)
        """
        s, e = self._parse_times(start, end)
        duration = e - s
        first = self.cfg.work_start_min + (self.cfg.prep_minutes if prep else 0)
        starts = set(range(first, self.cfg.work_end_min - duration + 1, 15))  # сетка 15 минут
        starts |= {to_minutes(p[1]) for p in self.cfg.pair_list() if to_minutes(p[1]) >= first
                   and to_minutes(p[1]) + duration <= self.cfg.work_end_min}  # и начала пар
        options = []
        for begin in sorted(starts):
            if not self.check_date(user, room_id, day, begin, begin + duration, prep, exclude_id):
                options.append((abs(begin - s), begin))
        options.sort()
        return [(from_minutes(b), from_minutes(b + duration)) for _, b in options[:limit]]

    def active_count(self, user_id: int) -> int:
        q = ",".join("?" * len(ACTIVE_STATUSES))
        return self.db.scalar(
            f"SELECT COUNT(*) FROM bookings WHERE is_deleted = 0 AND user_id = ? AND status IN ({q}) "
            f"AND end_dt > ?", (user_id, *[s.value for s in ACTIVE_STATUSES], fmt_dt(self.clock()))) or 0

    def _check_active_limit(self, user: User, adding: int) -> None:
        limit = self.cfg.limits_for(user.role).max_active
        if limit is not None and self.active_count(user.id) + adding > limit:
            raise ValidationError(f"Превышено число активных заявок и броней для роли «{user.role.title}»: "
                                  f"не более {limit} (сейчас {self.active_count(user.id)}, добавляется {adding}).")

    # ------------------------------------------------------------- создание
    def create(self, user: User, req: BookingRequest, dates: Iterable[date] | None = None,
               as_draft: bool = False) -> list:
        """Создать бронь/заявку на указанные даты (по умолчанию — на все даты серии).

        Студент — статус «на согласовании», преподаватель и администратор — «подтверждена».
        Каждая дата повторно проверяется внутри транзакции.

        @param user автор
        @param req параметры бронирования
        @param dates даты, на которые создаётся бронь (подмножество серии)
        @param as_draft сохранить как черновик
        @return список идентификаторов созданных броней
        @exception ValidationError при конфликте или нарушении лимитов
        """
        s, e = self.validate_request(user, req)
        all_dates = series_dates(req.day, req.recurrence, req.repeats, self.cfg.study_week)
        dates = sorted(set(dates)) if dates is not None else all_dates
        if not dates:
            raise ValidationError("Нет дат для бронирования.")
        if any(d not in all_dates for d in dates):
            raise ValidationError("Дата не входит в серию.")
        self._check_active_limit(user, len(dates))
        status = Status.DRAFT if as_draft else self._initial_status(user, req.room_id)
        series_id = uuid.uuid4().hex[:12] if len(dates) > 1 else None
        now = fmt_dt(self.clock())
        ids = []
        with self.db.transaction() as con:
            for d in dates:
                reasons = self.check_date(user, req.room_id, d, s, e, req.prep)
                if as_draft:  # черновик не занимает аудиторию: проверяем только саму дату
                    reasons = [r for r in reasons if not r.startswith(("занятие", "блокировка", "подтверждённая"))]
                if reasons:
                    raise ValidationError(f"{ru_date(d)}: " + "; ".join(reasons))
                start, end, occ = self.interval(d, s, e, req.prep)
                cur = con.execute(
                    "INSERT INTO bookings(room_id, user_id, start_dt, end_dt, occ_start, prep, participants, "
                    "event_type_id, comment, status, series_id, recurrence, created_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (req.room_id, user.id, fmt_dt(start), fmt_dt(end), fmt_dt(occ), int(req.prep),
                     req.participants, req.event_type_id, (req.comment or "").strip(), status.value,
                     series_id, req.recurrence.value, now, now))
                ids.append(cur.lastrowid)
                self.journal.write(user, "booking", cur.lastrowid, "создание",
                                   f"{status.title}; {fmt_dt(start)}–{fmt_dt(end)[11:]}")
            if status == Status.PENDING:
                for admin_id in self._admin_ids():
                    self.journal.notify(admin_id, f"Новая заявка от {user.short_name}: {len(ids)} дат(ы), "
                                                  f"начиная с {ru_date(dates[0])}.")
        return ids

    def needs_approval(self, user: User, room_id: int) -> bool:
        """Нужно ли согласование администратора: заявки студентов и брони аудиторий подразделений
        (кроме броней самого администратора)."""
        if user.role == Role.ADMIN:
            return False
        if user.role == Role.STUDENT:
            return True
        return bool(self.db.scalar("SELECT requires_approval FROM rooms WHERE id = ?", (room_id,)))

    def _initial_status(self, user: User, room_id: int) -> Status:
        return Status.PENDING if self.needs_approval(user, room_id) else Status.APPROVED

    @staticmethod
    def header(b) -> str:
        """Заголовок уведомления о брони: номер, дата, время, аудитория."""
        return (f"Заявка №{b['id']} · {ru_date(b['start_dt'])}, {b['start_dt'][11:]}–{b['end_dt'][11:]} · "
                f"{b['building']}, ауд. {b['room_number']}")

    def _notify(self, b, verdict: str, text: str = "") -> None:
        self.journal.notify(b["user_id"], f"{self.header(b)} — {verdict}." + (f"\n{text}" if text else ""))

    @staticmethod
    def _check_text(text: str, what: str, required: bool = True) -> str:
        text = (text or "").strip()
        if required and not text:
            raise ValidationError(f"Необходимо указать {what}.")
        if len(text) > 500:
            raise ValidationError(f"{what.capitalize()} — не более 500 символов.")
        return text

    def _admin_ids(self) -> list:
        return [r[0] for r in self.db.query(
            "SELECT id FROM users WHERE role='admin' AND is_active=1 AND is_blocked=0")]

    # ------------------------------------------------------------- выборки
    def get(self, booking_id: int):
        r = self.db.one(BOOKING_SELECT + " AND b.id = ?", (booking_id,))
        if r is None:
            raise ValidationError("Бронь не найдена.")
        return r

    def problems(self, booking_id: int) -> list:
        """Что помешает подтвердить заявку сейчас: пересечения, выходной день, ограничения роли автора.

        @return список причин; пустой список — заявку можно подтвердить
        """
        b = self.get(booking_id)
        return self._recheck(self._author(b), b)

    def series_items(self, series_id: str) -> list:
        """Все записи одной регулярной серии в порядке дат."""
        return self.db.query(BOOKING_SELECT + " AND b.series_id = ? ORDER BY b.start_dt", (series_id,))

    def history(self, booking_id: int) -> list:
        """История заявки: действия с ней (журнал) и уведомления, отправленные автору.

        @return список словарей ts, who, kind ("action" | "message"), title, text в порядке времени
        """
        b = self.get(booking_id)
        items = [{"ts": r["ts"][:16], "who": r["user_login"], "kind": "action", "title": r["action"],
                  "text": r["details"]} for r in reversed(self.journal.entries("booking", booking_id))]
        prefix = f"Заявка №{booking_id} ·"
        for n in self.db.query("SELECT created_at, text FROM notifications WHERE user_id = ? AND text LIKE ? "
                               "ORDER BY id", (b["user_id"], prefix + "%")):
            head, _, body = n["text"].partition("\n")
            verdict = head.rsplit(" — ", 1)[-1].rstrip(".") if " — " in head else head
            items.append({"ts": n["created_at"], "who": b["login"], "kind": "message",
                          "title": f"Уведомление заявителю: {verdict}", "text": body})
        items.sort(key=lambda x: x["ts"])  # сортировка устойчивая: порядок внутри одной минуты сохраняется
        return items

    def user_bookings(self, user: User, status: str = "") -> list:
        sql = BOOKING_SELECT + " AND b.user_id = ?"
        params: list = [user.id]
        if status:
            sql += " AND b.status = ?"
            params.append(status)
        return self.db.query(sql + " ORDER BY b.start_dt DESC", params)

    def all_bookings(self, date_from: date | None = None, date_to: date | None = None,
                     status: str = "", building: str = "", event_type_id=None, limit: int = 5000) -> list:
        sql = BOOKING_SELECT
        params: list = []
        if date_from:
            sql += " AND b.start_dt >= ?"
            params.append(date_from.isoformat())
        if date_to:
            sql += " AND b.start_dt < ?"
            params.append((date_to + timedelta(days=1)).isoformat())
        if status:
            sql += " AND b.status = ?"
            params.append(status)
        if building:
            sql += " AND r.building = ?"
            params.append(building)
        if event_type_id:
            sql += " AND b.event_type_id = ?"
            params.append(event_type_id)
        sql += " ORDER BY b.start_dt LIMIT ?"
        params.append(limit)
        return self.db.query(sql, params)

    # -------------------------------------------------------- черновики
    def update_draft(self, user: User, booking_id: int, req: BookingRequest) -> None:
        b = self.get(booking_id)
        if b["user_id"] != user.id or b["status"] not in (Status.DRAFT.value, Status.RETURNED.value):
            raise AccessError("Редактировать можно только собственный черновик или заявку, возвращённую "
                              "на доработку.")
        s, e = self.validate_request(user, BookingRequest(**{**req.__dict__, "recurrence": Recurrence.NONE}))
        start, end, occ = self.interval(req.day, s, e, req.prep)
        with self.db.transaction() as con:
            con.execute("UPDATE bookings SET room_id=?, start_dt=?, end_dt=?, occ_start=?, prep=?, participants=?, "
                        "event_type_id=?, comment=?, updated_at=? WHERE id=?",
                        (req.room_id, fmt_dt(start), fmt_dt(end), fmt_dt(occ), int(req.prep), req.participants,
                         req.event_type_id, (req.comment or "").strip(), fmt_dt(self.clock()), booking_id))
            self.journal.write(user, "booking", booking_id, "редактирование автором",
                               f"{fmt_dt(start)}–{fmt_dt(end)[11:]}")

    def submit_draft(self, user: User, booking_id: int) -> Status:
        with self.db.transaction() as con:
            b = self.get(booking_id)
            if b["user_id"] != user.id or b["status"] not in (Status.DRAFT.value, Status.RETURNED.value):
                raise AccessError("Отправить можно только собственный черновик или заявку, возвращённую на доработку.")
            reasons = self._recheck(user, b)
            if reasons:
                raise ValidationError(f"{ru_date(b['start_dt'])}: " + "; ".join(reasons))
            new = self._initial_status(user, b["room_id"])
            con.execute("UPDATE bookings SET status=?, reject_reason='', updated_at=? WHERE id=?",
                        (new.value, fmt_dt(self.clock()), booking_id))
            self.journal.write(user, "booking", booking_id, "отправка на согласование"
                               if new == Status.PENDING else "подтверждение (автоматически)")
            if new == Status.PENDING:
                for admin_id in self._admin_ids():
                    self.journal.notify(admin_id, f"Новая заявка №{booking_id} от {user.short_name}.")
        return new

    def _recheck(self, user: User, b, room_id=None, day=None, s=None, e=None) -> list:
        start = parse_dt(b["start_dt"])
        end = parse_dt(b["end_dt"])
        room_id = room_id or b["room_id"]
        day = day or start.date()
        s = s if s is not None else start.hour * 60 + start.minute
        e = e if e is not None else end.hour * 60 + end.minute
        reasons = self.check_date(user, room_id, day, s, e, bool(b["prep"]), exclude_id=b["id"])
        # Карточка аудитории могла измениться после подачи заявки.
        capacity = self.db.scalar("SELECT capacity FROM rooms WHERE id = ?", (room_id,))
        if capacity is not None and b["participants"] > capacity:
            reasons.append(f"Вместимость аудитории — {capacity} чел., участников — {b['participants']}")
        limits = self.cfg.limits_for(user.role)
        if limits.max_minutes is not None and e - s > limits.max_minutes:
            reasons.append(f"длительность больше {limits.max_minutes // 60} ч")
        return reasons

    # ------------------------------------------------------- отмена
    def cancel(self, user: User, booking_id: int, reason: str = "") -> None:
        """Отмена: автор — не позднее cancel_before_hours до начала, администратор — в любое время
        и с обязательной причиной, если бронь чужая.

        @param user пользователь, выполняющий отмену
        @param booking_id бронь
        @param reason причина (обязательна, когда администратор отменяет чужую бронь)
        """
        b = self.get(booking_id)
        is_admin = user.role == Role.ADMIN
        if b["user_id"] != user.id and not is_admin:
            raise AccessError("Отменить можно только собственную заявку или бронь.")
        foreign = b["user_id"] != user.id
        reason = self._check_text(reason, "причину отмены", required=foreign)
        if b["status"] not in (Status.PENDING.value, Status.APPROVED.value, Status.DRAFT.value,
                               Status.RETURNED.value):
            raise ValidationError(f"Заявку в статусе «{Status(b['status']).title}» отменить нельзя.")
        hours = self.cfg.cancel_before_hours
        if not is_admin and b["status"] not in (Status.DRAFT.value, Status.RETURNED.value) and \
                parse_dt(b["start_dt"]) - self.clock() < timedelta(hours=hours):
            raise ValidationError(f"Отмена возможна не позднее чем за {hours} ч до начала бронирования.")
        with self.db.transaction() as con:
            con.execute("UPDATE bookings SET status=?, reject_reason=?, updated_at=? WHERE id=?",
                        (Status.CANCELLED.value, reason if foreign else b["reject_reason"], fmt_dt(self.clock()),
                         booking_id))
            self.journal.write(user, "booking", booking_id, "отмена", reason)
            self._closed(booking_id, "бронь отменена")
            if foreign:
                self._notify(b, "отменена администратором", reason)

    # ------------------------------------------------- администратор
    def _closed(self, booking_id: int, reason: str) -> None:
        if self.on_closed is not None:
            self.on_closed(booking_id, reason)

    def _require_admin(self, user: User) -> None:
        if user.role != Role.ADMIN:
            raise AccessError("Действие доступно только администратору.")

    def approve(self, admin: User, booking_id: int, comment: str = "") -> None:
        """Подтверждение с повторной проверкой времени, занятости и вместимости.

        @param admin администратор
        @param booking_id заявка
        @param comment ответ автору (необязателен)
        @exception ValidationError если нарушены условия подтверждения
        """
        self._require_admin(admin)
        comment = self._check_text(comment, "ответ", required=False)
        with self.db.transaction() as con:
            b = self.get(booking_id)
            if b["status"] != Status.PENDING.value:
                raise ValidationError(f"Заявка №{booking_id} не находится на согласовании.")
            author = self._author(b)
            reasons = self._recheck(author, b)
            if reasons:
                raise ValidationError(f"Подтверждение заявки №{booking_id} невозможно — "
                                      f"{ru_date(b['start_dt'])} {b['start_dt'][11:]}–{b['end_dt'][11:]}: "
                                      + "; ".join(reasons))
            con.execute("UPDATE bookings SET status=?, reject_reason=?, updated_at=? WHERE id=?",
                        (Status.APPROVED.value, comment, fmt_dt(self.clock()), booking_id))
            self.journal.write(admin, "booking", booking_id, "подтверждение", comment)
            self._notify(b, "подтверждена", comment)

    def reject(self, admin: User, booking_id: int, reason: str) -> None:
        """Отклонение заявки с обязательной причиной; автор получает уведомление.

        @param admin администратор
        @param booking_id заявка
        @param reason причина (обязательна)
        """
        self._require_admin(admin)
        reason = self._check_text(reason, "причину отклонения")
        b = self.get(booking_id)
        if b["status"] != Status.PENDING.value:
            raise ValidationError(f"Заявка №{booking_id} не находится на согласовании.")
        with self.db.transaction() as con:
            con.execute("UPDATE bookings SET status=?, reject_reason=?, updated_at=? WHERE id=?",
                        (Status.REJECTED.value, reason, fmt_dt(self.clock()), booking_id))
            self.journal.write(admin, "booking", booking_id, "отклонение", reason)
            self._closed(booking_id, "заявка на бронь отклонена")
            self._notify(b, "отклонена", reason)

    def return_for_revision(self, admin: User, booking_id: int, reason: str) -> None:
        """Вернуть заявку автору на доработку: автор исправляет аудиторию или время и отправляет снова.

        @param admin администратор
        @param booking_id заявка на согласовании
        @param reason что нужно исправить (обязательно)
        """
        self._require_admin(admin)
        reason = self._check_text(reason, "что нужно исправить")
        b = self.get(booking_id)
        if b["status"] != Status.PENDING.value:
            raise ValidationError(f"Заявка №{booking_id} не находится на согласовании.")
        with self.db.transaction() as con:
            con.execute("UPDATE bookings SET status=?, reject_reason=?, updated_at=? WHERE id=?",
                        (Status.RETURNED.value, reason, fmt_dt(self.clock()), booking_id))
            self.journal.write(admin, "booking", booking_id, "возврат на доработку", reason)
            self._notify(b, "возвращена на доработку", reason)

    def admin_edit(self, admin: User, booking_id: int, room_id: int, day: date, start: str, end: str,
                   reason: str = "") -> None:
        """Редактирование брони администратором (в т. ч. для разрешения конфликтов).

        @param admin администратор
        @param booking_id бронь
        @param room_id новая аудитория
        @param day новая дата
        @param start новое начало ЧЧ:ММ
        @param end новое окончание ЧЧ:ММ
        @param reason причина изменения (обязательна, передаётся автору)
        """
        self._require_admin(admin)
        reason = self._check_text(reason, "причину изменения")
        s, e = self._parse_times(start, end)
        b = self.get(booking_id)
        if b["status"] not in (Status.PENDING.value, Status.APPROVED.value):
            raise ValidationError("Редактировать можно заявки на согласовании и подтверждённые брони.")
        cap = self.db.scalar("SELECT capacity FROM rooms WHERE id = ?", (room_id,))
        if cap is None:
            raise ValidationError("Аудитория не найдена.")
        if cap < b["participants"]:
            raise ValidationError(f"Вместимость выбранной аудитории ({cap}) меньше числа участников.")
        if b["status"] == Status.APPROVED.value:
            reasons = self._recheck(admin, b, room_id, day, s, e)
        else:  # заявка не занимает аудиторию — проверяем только дату и рабочее время
            reasons = [r for r in self._recheck(admin, b, room_id, day, s, e)
                       if not r.startswith(("занятие", "блокировка", "подтверждённая"))]
        if reasons:
            raise ValidationError(f"{ru_date(day)}: " + "; ".join(reasons))
        st, en, occ = self.interval(day, s, e, bool(b["prep"]))
        with self.db.transaction() as con:
            con.execute("UPDATE bookings SET room_id=?, start_dt=?, end_dt=?, occ_start=?, updated_at=? WHERE id=?",
                        (room_id, fmt_dt(st), fmt_dt(en), fmt_dt(occ), fmt_dt(self.clock()), booking_id))
            self.journal.write(admin, "booking", booking_id, "редактирование администратором",
                               f"было: ауд. id={b['room_id']} {b['start_dt']}–{b['end_dt'][11:]}; "
                               f"стало: ауд. id={room_id} {fmt_dt(st)}–{fmt_dt(en)[11:]}; {reason}")
            self._notify(self.get(booking_id), "изменена администратором (новые дата, время и аудитория "
                                               "указаны в заголовке)", reason)

    def delete(self, admin: User, booking_id: int, reason: str = "") -> None:
        """Удаление: запись исключается из активного списка, действие сохраняется в журнале.

        @param admin администратор
        @param booking_id бронь
        @param reason причина удаления (обязательна, передаётся автору)
        """
        self._require_admin(admin)
        reason = self._check_text(reason, "причину удаления")
        b = self.get(booking_id)
        with self.db.transaction() as con:
            con.execute("UPDATE bookings SET is_deleted = 1, updated_at=? WHERE id=?",
                        (fmt_dt(self.clock()), booking_id))
            self._closed(booking_id, "бронь удалена")
            self.journal.write(admin, "booking", booking_id, "удаление",
                               f"ауд. {b['building']}/{b['room_number']} {b['start_dt']}–{b['end_dt'][11:]}, "
                               f"автор {b['login']}; {reason}")
            self._notify(b, "удалена администратором", reason)

    # ------------------------------------------- уведомления о конфликтах
    def notify_conflicts(self, booking_ids, cause: str) -> int:
        """Сообщить авторам подтверждённых броней, что их бронь пересеклась с занятием или блокировкой,
        появившимися позже (бронь остаётся, автор сам выбирает другое время или аудиторию).

        @param booking_ids брони с пересечениями
        @param cause что появилось: «занятием по обновлённому расписанию», «блокировкой аудитории»
        @return число отправленных уведомлений
        """
        sent = 0
        for bid in booking_ids:
            try:
                b = self.get(bid)
            except ValidationError:
                continue
            if b["status"] != Status.APPROVED.value:
                continue
            self._notify(b, f"пересекается с {cause}",
                         "Пожалуйста, выберите другое время или аудиторию; при необходимости отмените эту бронь.")
            sent += 1
        return sent

    def block_conflicts(self, room_id: int, start: datetime, end: datetime, reason: str) -> list:
        """Подтверждённые брони, пересекающиеся с новой блокировкой; их авторы получают уведомление."""
        ids = [r[0] for r in self.db.query(
            "SELECT id FROM bookings WHERE is_deleted = 0 AND status = 'approved' AND room_id = ? "
            "AND occ_start < ? AND ? < end_dt", (room_id, fmt_dt(end), fmt_dt(start)))]
        self.notify_conflicts(ids, f"блокировкой аудитории ({reason})")
        return ids

    def today_bookings(self, user: User) -> list:
        """Подтверждённые брони пользователя на сегодня, которые ещё не закончились (напоминание при входе)."""
        now = self.clock()
        return self.db.query(BOOKING_SELECT + " AND b.user_id = ? AND b.status = 'approved' AND b.end_dt > ? "
                             "AND b.start_dt < ? ORDER BY b.start_dt",
                             (user.id, fmt_dt(now), (now.date() + timedelta(days=1)).isoformat()))

    def _author(self, b) -> User:
        return User(id=b["user_id"], login=b["login"], last_name=b["last_name"], first_name=b["first_name"],
                    middle_name=b["middle_name"], role=Role(b["user_role"]), is_active=True, is_blocked=False)

    # ------------------------------------------------ поиск и занятость
    def search_free(self, day: date, start: str, end: str, participants: int = 1, type_id=None,
                    equipment_ids=(), building: str = "", prep: bool = False, number: str = "",
                    only_ids=None) -> list:
        """Свободные аудитории по параметрам (п. 4.1.1.2, подпункт 1).

        @param day дата
        @param start начало ЧЧ:ММ
        @param end окончание ЧЧ:ММ
        @param participants число участников
        @param type_id тип аудитории (None — любой)
        @param equipment_ids требуемое оборудование
        @param building корпус (пусто — любой)
        @param prep учитывать 15 минут подготовки
        @param number номер или часть номера аудитории («305т», «51»)
        @param only_ids ограничить поиск этими аудиториями (например, избранными)
        @return список свободных аудиторий Room
        """
        s, e = self._parse_times(start, end)
        self._check_search_day(day, participants)
        suitable = self.suitable_rooms(participants, type_id, equipment_ids, building, number, only_ids)
        busy = self._busy_rooms(day, s, e, prep)
        return [r for r in suitable if r.id not in busy]

    def _check_search_day(self, day: date, participants: int) -> None:
        if not 1 <= participants <= 500:
            raise ValidationError("Количество участников — целое число от 1 до 500.")
        off = self.cfg.day_off_reason(day)
        if off:
            raise ValidationError(f"{ru_date(day)} — {off}, бронирование невозможно.")

    def _busy_rooms(self, day: date, s: int, e: int, prep: bool) -> set:
        """Аудитории, занятые в интервале (расписание, блокировки, подтверждённые брони)."""
        _st, en, occ = self.interval(day, s, e, prep)
        a, b = fmt_dt(occ), fmt_dt(en)
        return {r[0] for r in self.db.query(
            "SELECT room_id FROM schedule WHERE start_dt < ? AND ? < end_dt "
            "UNION SELECT room_id FROM blocks WHERE start_dt < ? AND ? < end_dt "
            "UNION SELECT room_id FROM bookings WHERE is_deleted = 0 AND status IN (?, ?) "
            "AND occ_start < ? AND ? < end_dt", (b, a, b, a, *OCCUPYING, b, a))}

    def suitable_rooms(self, participants: int = 1, type_id=None, equipment_ids=(), building: str = "",
                       number: str = "", only_ids=None) -> list:
        """Аудитории, подходящие по постоянным параметрам (без учёта занятости)."""
        need = set(equipment_ids)
        eq: dict = {}
        for r in self.db.query("SELECT room_id, equipment_id FROM room_equipment"):
            eq.setdefault(r[0], set()).add(r[1])
        return [room for room in self.catalog.rooms(building)
                if room.capacity >= participants and (not type_id or room.type_id == type_id)
                and (not need or need <= eq.get(room.id, set()))
                and (only_ids is None or room.id in only_ids) and self.catalog.match_number(room, number)]

    def explain_no_rooms(self, participants: int = 1, type_id=None, equipment_ids=(), building: str = "",
                         number: str = "", only_ids=None) -> str:
        """Почему по параметрам нет ни одной аудитории: какое условие отсекает все варианты.

        Условия применяются по очереди (корпус → тип → вместимость → оборудование); называется первое,
        после которого не остаётся ни одной аудитории.
        @return пустая строка, если подходящие по параметрам аудитории есть (дело в занятости)
        """
        if self.suitable_rooms(participants, type_id, equipment_ids, building, number, only_ids):
            return ""
        if only_ids is not None and not self.suitable_rooms(1, None, (), "", "", only_ids):
            return "В избранном пока нет аудиторий. Добавьте их кнопкой «В избранное» в карточке аудитории."
        if number and not self.suitable_rooms(1, None, (), building, number):
            return f"Аудитории с номером «{number}» нет" + (f" в корпусе {building}." if building else ".")
        if number or only_ids is not None:
            return ("Аудитория с таким номером (или из избранного) не подходит под остальные условия. "
                    "Нажмите «Сбросить условия».")
        where = f"в корпусе {building}" if building else "в справочнике"
        where_cap = where[0].upper() + where[1:]
        type_name = self.db.scalar("SELECT name FROM room_types WHERE id = ?", (type_id,)) if type_id else ""
        if not self.suitable_rooms(1, type_id, (), building):
            return (f"{where_cap} нет аудиторий вида «{type_name}». Выберите другой корпус или вид."
                    if type_id else f"{where_cap} нет аудиторий.")
        if not self.suitable_rooms(participants, type_id, (), building):
            biggest = max(r.capacity for r in self.suitable_rooms(1, type_id, (), building))
            return f"{where_cap} нет таких аудиторий на {participants} чел. (самая вместительная — {biggest})."
        names = {r["id"]: r["name"] for r in self.db.query("SELECT id, name FROM equipment")}
        base = self.suitable_rooms(participants, type_id, (), building)
        parts = [f"«{names.get(i, i)}» — в {len(self.suitable_rooms(participants, type_id, [i], building))}"
                 for i in equipment_ids]
        return (f"Подходящих аудиторий {where}: {len(base)}, но ни в одной нет всего выбранного оборудования сразу "
                f"(" + ", ".join(parts) + "). Уберите часть оборудования.")

    def suggest_search_slots(self, day: date, start: str, end: str, participants: int = 1, type_id=None,
                             equipment_ids=(), building: str = "", prep: bool = False, limit: int = 8,
                             number: str = "", only_ids=None) -> list:
        """Ближайшее время той же длительности, когда есть свободные аудитории по параметрам поиска.

        @return список (начало ЧЧ:ММ, окончание ЧЧ:ММ, число свободных аудиторий), ближайшие к желаемому
        """
        s, e = self._parse_times(start, end)
        self._check_search_day(day, participants)
        suitable = self.suitable_rooms(participants, type_id, equipment_ids, building, number, only_ids)
        if not suitable:
            return []
        duration = e - s
        first = self.cfg.work_start_min + (self.cfg.prep_minutes if prep else 0)
        starts = set(range(first, self.cfg.work_end_min - duration + 1, 15))
        starts |= {to_minutes(p[1]) for p in self.cfg.pair_list() if to_minutes(p[1]) >= first
                   and to_minutes(p[1]) + duration <= self.cfg.work_end_min}
        now = self.clock()
        options = []
        for begin in sorted(starts):
            if self.interval(day, begin, begin + duration, prep)[0] <= now:
                continue
            busy = self._busy_rooms(day, begin, begin + duration, prep)
            free = sum(1 for r in suitable if r.id not in busy)
            if free:
                options.append((abs(begin - s), begin, free))
        options.sort()
        return [(from_minutes(b), from_minutes(b + duration), n) for _, b, n in options[:limit]]

    def occupancy(self, room_ids: Iterable[int], date_from: date, date_to: date) -> list:
        """Все интервалы занятости аудиторий за период: (room_id, начало, конец, вид, подпись).

        @param room_ids аудитории
        @param date_from начало периода
        @param date_to конец периода
        @return список кортежей (room_id, начало, конец, вид, подпись)
        """
        ids = list(room_ids)
        if not ids:
            return []
        q = ",".join("?" * len(ids))
        a = date_from.isoformat()
        b = (date_to + timedelta(days=1)).isoformat()
        items = []
        for r in self.db.query(f"SELECT room_id, start_dt, end_dt, discipline FROM schedule "
                               f"WHERE room_id IN ({q}) AND start_dt < ? AND ? < end_dt", (*ids, b, a)):
            items.append((r[0], parse_dt(r[1]), parse_dt(r[2]), "schedule", f"Расписание: {r[3]}"))
        for r in self.db.query(f"SELECT room_id, start_dt, end_dt, reason FROM blocks "
                               f"WHERE room_id IN ({q}) AND start_dt < ? AND ? < end_dt", (*ids, b, a)):
            items.append((r[0], parse_dt(r[1]), parse_dt(r[2]), "block", f"Блокировка: {r[3]}"))
        for r in self.db.query(
                f"SELECT b.room_id, b.occ_start, b.end_dt, b.status, b.id, COALESCE(e.name,'') AS ev, u.last_name "
                f"FROM bookings b JOIN users u ON u.id = b.user_id "
                f"LEFT JOIN event_types e ON e.id = b.event_type_id "
                f"WHERE b.is_deleted = 0 AND b.room_id IN ({q}) AND b.status IN ('approved','completed','pending') "
                f"AND b.occ_start < ? AND ? < b.end_dt", (*ids, b, a)):
            kind = "pending" if r[3] == Status.PENDING.value else "booking"
            items.append((r[0], parse_dt(r[1]), parse_dt(r[2]), kind,
                          f"Бронь №{r[4]} ({Status(r[3]).title}): {r[5]}, {r[6]}"))
        return items

    def complete_past(self) -> int:
        """Подтверждённые брони, время которых прошло, переводятся в статус «завершена».

        @return число переведённых броней
        """
        with self.db.transaction() as con:
            cur = con.execute("UPDATE bookings SET status=?, updated_at=? WHERE status=? AND end_dt <= ?",
                              (Status.COMPLETED.value, fmt_dt(self.clock()), Status.APPROVED.value,
                               fmt_dt(self.clock())))
        return cur.rowcount

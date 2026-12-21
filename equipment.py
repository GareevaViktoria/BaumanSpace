"""Заявки на предоставление оборудования к брони, если его нет в аудитории."""
from __future__ import annotations

from enum import Enum

from ..database import Database
from ..domain import AccessError, Role, Status, User, ValidationError, fmt_dt, ru_date
from .journal import Journal

MAX_QUANTITY = 50


class EqStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    CANCELLED = "cancelled"

    @property
    def title(self) -> str:  # type: ignore[override]  # подпись для интерфейса вместо str.title()
        return {"pending": "на рассмотрении", "approved": "будет предоставлено", "rejected": "отклонена",
                "cancelled": "отменена"}[self.value]


REQUEST_SELECT = """
SELECT q.*, b.start_dt, b.end_dt, b.status AS booking_status, b.room_id,
       r.building, r.number AS room_number, u.login, u.last_name, u.first_name,
       (SELECT GROUP_CONCAT(e.name || CASE WHEN i.quantity > 1 THEN ' ×' || i.quantity ELSE '' END, ', ')
        FROM equipment_request_items i JOIN equipment e ON e.id = i.equipment_id
        WHERE i.request_id = q.id) AS items
FROM equipment_requests q
JOIN bookings b ON b.id = q.booking_id
JOIN rooms r ON r.id = b.room_id
JOIN users u ON u.id = q.user_id
WHERE b.is_deleted = 0
"""


class EquipmentRequestService:
    def __init__(self, db: Database, journal: Journal, clock):
        self.db = db
        self.journal = journal
        self.clock = clock

    def missing_equipment(self, room_id: int) -> list:
        """Оборудование справочника, которого нет в аудитории (его можно запросить)."""
        return self.db.query("SELECT id, name FROM equipment WHERE id NOT IN "
                             "(SELECT equipment_id FROM room_equipment WHERE room_id = ?) ORDER BY name", (room_id,))

    def create(self, user: User, booking_id: int, items: dict, comment: str = "") -> int:
        """Создать заявку на оборудование к собственной брони.

        @param user автор брони
        @param booking_id бронь (черновик, на согласовании или подтверждённая; ещё не начавшаяся)
        @param items {id оборудования: количество}
        @param comment пояснение (до 500 символов)
        @return идентификатор заявки
        @exception ValidationError нет позиций, оборудование уже есть в аудитории, у брони уже есть активная заявка
        """
        b = self.db.one("SELECT * FROM bookings WHERE id = ? AND is_deleted = 0", (booking_id,))
        if b is None:
            raise ValidationError("Бронь не найдена.")
        if b["user_id"] != user.id and user.role != Role.ADMIN:
            raise AccessError("Запросить оборудование можно только к собственной брони.")
        if b["status"] not in (Status.DRAFT.value, Status.PENDING.value, Status.APPROVED.value):
            raise ValidationError(f"К брони в статусе «{Status(b['status']).title}» оборудование не запрашивается.")
        if b["start_dt"] <= fmt_dt(self.clock()):
            raise ValidationError("Бронь уже началась или прошла.")
        if not items:
            raise ValidationError("Отметьте хотя бы одну позицию оборудования.")
        comment = (comment or "").strip()
        if len(comment) > 500:
            raise ValidationError("Комментарий — не более 500 символов.")
        present = {r[0] for r in self.db.query("SELECT equipment_id FROM room_equipment WHERE room_id = ?",
                                               (b["room_id"],))}
        names = {r["id"]: r["name"] for r in self.db.query("SELECT id, name FROM equipment")}
        for eq_id, qty in items.items():
            if eq_id not in names:
                raise ValidationError("Неизвестное оборудование.")
            if eq_id in present:
                raise ValidationError(f"«{names[eq_id]}» уже есть в аудитории — запрашивать не нужно.")
            if not isinstance(qty, int) or not 1 <= qty <= MAX_QUANTITY:
                raise ValidationError(f"Количество — целое число от 1 до {MAX_QUANTITY}.")
        now = fmt_dt(self.clock())
        with self.db.transaction() as con:
            if con.execute("SELECT 1 FROM equipment_requests WHERE booking_id = ? "
                           "AND status IN ('pending', 'approved')", (booking_id,)).fetchone():
                raise ValidationError("По этой брони уже есть активный запрос оборудования.")
            req_id = con.execute("INSERT INTO equipment_requests(booking_id, user_id, comment, status, created_at, "
                                 "updated_at) VALUES (?,?,?,?,?,?)",
                                 (booking_id, b["user_id"], comment, EqStatus.PENDING.value, now, now)).lastrowid
            con.executemany("INSERT INTO equipment_request_items(request_id, equipment_id, quantity) VALUES (?,?,?)",
                            [(req_id, e, q) for e, q in items.items()])
            text = ", ".join(f"{names[e]}{' ×' + str(q) if q > 1 else ''}" for e, q in items.items())
            self.journal.write(user, "equipment_request", req_id, "создание", f"бронь №{booking_id}: {text}")
            for admin_id in self._admin_ids():
                self.journal.notify(admin_id, f"Заявка на оборудование №{req_id} к брони №{booking_id} "
                                              f"({ru_date(b['start_dt'])} {b['start_dt'][11:]}): {text}.")
        return req_id

    def _admin_ids(self) -> list:
        return [r[0] for r in self.db.query(
            "SELECT id FROM users WHERE role='admin' AND is_active=1 AND is_blocked=0")]

    def get(self, req_id: int):
        r = self.db.one(REQUEST_SELECT + " AND q.id = ?", (req_id,))
        if r is None:
            raise ValidationError("Заявка на оборудование не найдена.")
        return r

    def list(self, status: str = "", user: User | None = None) -> list:
        sql, params = REQUEST_SELECT, []  # type: tuple[str, list]
        if status:
            sql += " AND q.status = ?"
            params.append(status)
        if user is not None:
            sql += " AND q.user_id = ?"
            params.append(user.id)
        return self.db.query(sql + " ORDER BY b.start_dt", params)

    def by_booking(self, booking_ids) -> dict:
        """Последняя заявка по каждой брони: {booking_id: строка}."""
        ids = list(booking_ids)
        if not ids:
            return {}
        q = ",".join("?" * len(ids))
        rows = self.db.query(REQUEST_SELECT + f" AND q.booking_id IN ({q}) ORDER BY q.id", ids)
        return {r["booking_id"]: r for r in rows}

    def _decide(self, admin: User, req_id: int, status: EqStatus, answer: str) -> None:
        if admin.role != Role.ADMIN:
            raise AccessError("Рассматривать заявки на оборудование может только администратор.")
        r = self.get(req_id)
        if r["status"] != EqStatus.PENDING.value:
            raise ValidationError(f"Заявка №{req_id} уже рассмотрена ({EqStatus(r['status']).title}).")
        answer = (answer or "").strip()
        if status == EqStatus.REJECTED and not answer:
            raise ValidationError("При отклонении необходимо указать причину.")
        if len(answer) > 500:
            raise ValidationError("Ответ — не более 500 символов.")
        with self.db.transaction() as con:
            con.execute("UPDATE equipment_requests SET status=?, answer=?, handled_by=?, updated_at=? WHERE id=?",
                        (status.value, answer, admin.id, fmt_dt(self.clock()), req_id))
            self.journal.write(admin, "equipment_request", req_id,
                               "одобрение" if status == EqStatus.APPROVED else "отклонение", answer)
            verdict = "одобрена — оборудование будет предоставлено" if status == EqStatus.APPROVED else "отклонена"
            self.journal.notify(r["user_id"], f"Заявка на оборудование №{req_id} ({r['items']}) к брони "
                                              f"№{r['booking_id']} на {ru_date(r['start_dt'])} {verdict}."
                                              + (f" Ответ: {answer}" if answer else ""))

    def approve(self, admin: User, req_id: int, answer: str = "") -> None:
        """Одобрить заявку (ответ необязателен, например «принесут к 10:00»)."""
        self._decide(admin, req_id, EqStatus.APPROVED, answer)

    def reject(self, admin: User, req_id: int, reason: str) -> None:
        """Отклонить заявку с обязательной причиной."""
        self._decide(admin, req_id, EqStatus.REJECTED, reason)

    def cancel(self, user: User, req_id: int) -> None:
        """Автор отменяет свою заявку, пока она не рассмотрена или одобрена."""
        r = self.get(req_id)
        if r["user_id"] != user.id and user.role != Role.ADMIN:
            raise AccessError("Отменить можно только собственную заявку.")
        if r["status"] not in (EqStatus.PENDING.value, EqStatus.APPROVED.value):
            raise ValidationError("Эту заявку отменить нельзя.")
        with self.db.transaction() as con:
            con.execute("UPDATE equipment_requests SET status='cancelled', updated_at=? WHERE id=?",
                        (fmt_dt(self.clock()), req_id))
            self.journal.write(user, "equipment_request", req_id, "отмена")

    def cancel_for_booking(self, booking_id: int, reason: str) -> None:
        """Брони больше нет (отменена, отклонена, удалена) — её заявки на оборудование отменяются."""
        with self.db.transaction() as con:
            for r in con.execute("SELECT id FROM equipment_requests WHERE booking_id = ? AND "
                                 "status IN ('pending','approved')", (booking_id,)).fetchall():
                con.execute("UPDATE equipment_requests SET status='cancelled', updated_at=? WHERE id=?",
                            (fmt_dt(self.clock()), r[0]))
                self.journal.write(None, "equipment_request", r[0], "отмена", reason)

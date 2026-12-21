"""Вкладки, общие для ролей: поиск аудиторий, мои заявки, календарь занятости, загрузка корпуса."""
from __future__ import annotations

import functools
import tkinter as tk
from datetime import date, datetime, timedelta
from tkinter import filedialog, messagebox, ttk

from ..config import from_minutes
from ..domain import STATUS_TITLES, Recurrence, Role, Status, ValidationError, parse_dt, ru_date
from ..services.equipment import EqStatus
from .booking_dialog import BookingDialog, EquipmentPickDialog, SlotDialog, items_text
from .theme import FONT, KIND_FILL, KIND_OUTLINE, C, status_style
from .widgets import PAD, DateEntry, Dialog, PairPicker, Table, parse_int, safe, time_values, tip

EMPTY_HINT = ("Справочник аудиторий пуст. Администратор может заполнить его на вкладке «Справочники» "
              "или через меню «Данные → Загрузить справочник аудиторий МГТУ».")
YES = "да"
NO = "—"


class SearchTab(ttk.Frame):
    """Поиск свободной аудитории по параметрам (п. 4.1.1.2, подпункт 1)."""

    def __init__(self, master, app):
        super().__init__(master, padding=6)
        self.app, self.core, self.user = app, app.core, app.user
        top = ttk.Frame(self)
        top.pack(fill="x")
        p = ttk.LabelFrame(top, text="Когда и сколько", padding=6)
        p.pack(side="left", fill="y")
        times = time_values(self.core.cfg)
        ttk.Label(p, text="Дата").grid(row=0, column=0, sticky="w", **PAD)
        self.date = DateEntry(p, date.today() + timedelta(days=1))
        self.date.grid(row=0, column=1, sticky="w", **PAD)
        tip(self.date, "Дата в формате ДД.ММ.ГГГГ. Клавиши ↑/↓ — следующий/предыдущий день.")
        self.start_var = tk.StringVar(value="10:10")
        self.end_var = tk.StringVar(value="11:40")
        tip(PairPicker(p, self.core.cfg, self.start_var, self.end_var, width=26),
            "Выбор пары подставляет её время по расписанию звонков МГТУ.").grid(
            row=0, column=2, columnspan=2, sticky="w", **PAD)
        ttk.Label(p, text="Начало").grid(row=1, column=0, sticky="w", **PAD)
        ttk.Combobox(p, textvariable=self.start_var, values=times, width=8).grid(row=1, column=1, sticky="w", **PAD)
        ttk.Label(p, text="Окончание").grid(row=1, column=2, sticky="e", **PAD)
        ttk.Combobox(p, textvariable=self.end_var, values=times, width=8).grid(row=1, column=3, sticky="w", **PAD)
        ttk.Label(p, text="Участников").grid(row=2, column=0, sticky="w", **PAD)
        self.part_var = tk.StringVar(value="10")
        ttk.Spinbox(p, from_=1, to=500, textvariable=self.part_var, width=8).grid(row=2, column=1, sticky="w", **PAD)
        self.prep_var = tk.BooleanVar(value=False)
        tip(ttk.Checkbutton(p, text="с подготовкой (+15 мин)", variable=self.prep_var),
            "Аудитория должна быть свободна ещё 15 минут до начала мероприятия.").grid(
            row=2, column=2, columnspan=2, sticky="w", **PAD)

        w = ttk.LabelFrame(top, text="Какая аудитория", padding=6)
        w.pack(side="left", fill="y", padx=(6, 0))
        ttk.Label(w, text="Вид помещения").grid(row=0, column=0, sticky="w", **PAD)
        self.type_var = tk.StringVar(value="любой")
        self.type_cb = ttk.Combobox(w, textvariable=self.type_var, state="readonly", width=22)
        self.type_cb.grid(row=0, column=1, sticky="w", **PAD)
        ttk.Label(w, text="Корпус").grid(row=1, column=0, sticky="w", **PAD)
        self.building_var = tk.StringVar(value="любой")
        self.building_cb = ttk.Combobox(w, textvariable=self.building_var, state="readonly", width=22)
        self.building_cb.grid(row=1, column=1, sticky="w", **PAD)
        ttk.Label(w, text="Номер").grid(row=2, column=0, sticky="w", **PAD)
        self.number_var = tk.StringVar()
        num_entry = tip(ttk.Entry(w, textvariable=self.number_var, width=24),
                        "Номер или часть номера: «510», «305т», «к301». Буква в номере обозначает корпус.")
        num_entry.grid(row=2, column=1, sticky="w", **PAD)
        num_entry.bind("<Return>", lambda _e: self.search())
        self.fav_var = tk.BooleanVar(value=False)
        tip(ttk.Checkbutton(w, text="★ только избранные", variable=self.fav_var),
            "Искать только среди аудиторий, отмеченных как избранные (кнопка в карточке аудитории).").grid(
            row=3, column=0, columnspan=2, sticky="w", **PAD)

        self.eq_frame = ttk.LabelFrame(top, text="Нужное оборудование", padding=6)
        self.eq_frame.pack(side="left", fill="y", padx=(6, 0))
        tip(self.eq_frame, "Отметьте нужное оборудование: будут показаны аудитории, где есть всё отмеченное.")
        self.eq_vars: dict = {}

        bar = ttk.Frame(self)
        bar.pack(fill="x", pady=(6, 0))
        tip(ttk.Button(bar, text="Ближайшая пара", command=self.nearest_pair),
            "Подставить ближайшую ещё не начавшуюся пару (сегодня или в следующий рабочий день) и сразу найти "
            "свободные аудитории.").pack(side="left", **PAD)
        tip(ttk.Button(bar, text="Найти", style="Accent.TButton", command=self.search),
            "Показать аудитории, свободные в указанный интервал (с учётом расписания, блокировок и броней).").pack(
            side="left", **PAD)
        tip(ttk.Button(bar, text="Подобрать время", command=self.suggest),
            "Найти ближайшее время той же длительности на эту дату, когда есть свободные аудитории "
            "с выбранными параметрами.").pack(side="left", **PAD)
        tip(ttk.Button(bar, text="Сбросить условия", command=self.reset_filters),
            "Вид помещения и корпус — «любой», оборудование не требуется.").pack(side="left", **PAD)
        tip(ttk.Button(bar, text="Забронировать выбранную", style="Accent.TButton", command=self.book),
            "Открыть окно бронирования для выделенной аудитории (или дважды щёлкните строку).").pack(
            side="left", **PAD)
        # сообщение — отдельной строкой с переносом, чтобы длинный текст не растягивал форму
        self.info_label = ttk.Label(self, text="", wraplength=1100, justify="left")
        self.info_label.pack(fill="x", padx=4, pady=(4, 0))

        cols = ["★", "Корпус", "Аудитория", "Этаж", "Тип", "Мест", "Оборудование", "Бронирование", "Подразделение"]
        self.table = Table(self, cols, widths=[30, 60, 80, 50, 140, 50, 280, 120, 300], filter_box=True,
                           empty_text="Задайте условия и нажмите «Найти»\nили «Ближайшая пара».")
        self.table.pack(fill="both", expand=True, pady=(6, 0))
        self.table.bind_double(self.open_card)
        ttk.Label(self, text="Двойной щелчок по строке — карточка аудитории: подробности, занятость на неделю, "
                             "избранное, бронирование.", style="Muted.TLabel").pack(anchor="w", pady=(4, 0))
        self.reload_refs()

    def reload_refs(self):
        self.types = self.core.catalog.items("room_types")
        self.type_cb.configure(values=["любой"] + [t["name"] for t in self.types])
        self.building_cb.configure(values=["любой"] + self.core.catalog.buildings())
        checked = {i for i, v in self.eq_vars.items() if v.get()}
        for child in self.eq_frame.winfo_children():
            child.destroy()
        self.equipment = self.core.catalog.items("equipment")
        self.eq_vars = {}
        rows = (len(self.equipment) + 2) // 3 or 1
        for n, e in enumerate(self.equipment):
            var = tk.BooleanVar(value=e["id"] in checked)
            self.eq_vars[e["id"]] = var
            ttk.Checkbutton(self.eq_frame, text=e["name"], variable=var).grid(
                row=n % rows, column=n // rows, sticky="w", padx=4, pady=1)
        if not self.core.catalog.room_count():
            self.info_label.configure(text=EMPTY_HINT, style="Warn.TLabel")
        else:
            self.info_label.configure(text="", style="TLabel")

    def reset_filters(self):
        self.type_var.set("любой")
        self.building_var.set("любой")
        self.number_var.set("")
        self.fav_var.set(False)
        for var in self.eq_vars.values():
            var.set(False)
        self.info_label.configure(text="Условия сброшены: любой вид помещения, любой корпус, без требований "
                                       "к оборудованию.", style="TLabel")

    def _filters(self) -> dict:
        return dict(participants=parse_int(self.part_var.get(), "Количество участников", 1, 500),
                    type_id=next((t["id"] for t in self.types if t["name"] == self.type_var.get()), None),
                    equipment_ids=[i for i, v in self.eq_vars.items() if v.get()],
                    building="" if self.building_var.get() == "любой" else self.building_var.get(),
                    number=self.number_var.get().strip(),
                    only_ids=self.core.catalog.favorite_ids(self.user.id) if self.fav_var.get() else None)

    @safe
    def search(self):
        f = self._filters()
        rooms = self.core.bookings.search_free(self.date.get_date(), self.start_var.get(), self.end_var.get(),
                                               prep=self.prep_var.get(), **f)
        fav = self.core.catalog.favorite_ids(self.user.id)
        self.rooms_by_id = {r.id: r for r in rooms}
        self.table.set_rows((r.id, ["★" if r.id in fav else "", r.building, r.number, r.floor, r.type_name,
                                    r.capacity, ", ".join(r.equipment),
                                    "по согласованию" if r.requires_approval else "свободное", r.department])
                            for r in rooms)
        if rooms:
            self.info_label.configure(text=f"Найдено свободных аудиторий: {len(rooms)}", style="TLabel")
        else:
            why = self.core.bookings.explain_no_rooms(**f)
            self.info_label.configure(text=why or "Все подходящие аудитории в это время заняты. Нажмите "
                                                  "«Подобрать время» — программа найдёт ближайшее свободное время.",
                                      style="Warn.TLabel")

    @safe
    def nearest_pair(self):
        """Ближайшая ещё не начавшаяся пара: сегодня или в следующий рабочий день."""
        now = self.core.clock()
        day = now.date()
        pairs = self.core.cfg.pair_list()
        nxt = None
        if self.core.cfg.is_working_day(day):
            nxt = next(((s, e) for _n, s, e in pairs
                        if datetime.combine(day, datetime.strptime(s, "%H:%M").time()) > now), None)
        if nxt is None:
            day += timedelta(days=1)
            while not self.core.cfg.is_working_day(day):
                day += timedelta(days=1)
            nxt = (pairs[0][1], pairs[0][2])
        self.date.set_date(day)
        self.start_var.set(nxt[0])
        self.end_var.set(nxt[1])
        self.search()

    @safe
    def open_card(self):
        room_id = int(self.table.selected_id("аудиторию"))
        room = self.core.catalog.room(room_id)
        RoomCard(self, self.core, self.user, room, self.date.get_date(), self.start_var.get(), self.end_var.get(),
                 parse_int(self.part_var.get(), "Количество участников", 1, 500), self.prep_var.get(),
                 on_change=self.search).show()

    @safe
    def suggest(self):
        f = self._filters()
        why = self.core.bookings.explain_no_rooms(**f)
        if why:
            raise ValidationError(why)
        day = self.date.get_date()
        slots = self.core.bookings.suggest_search_slots(day, self.start_var.get(), self.end_var.get(),
                                                        prep=self.prep_var.get(), **f)
        if not slots:
            raise ValidationError(f"На {ru_date(day)} подходящие аудитории заняты весь день. Выберите другую дату.")
        choice = SlotDialog(self, day, slots).show()
        if choice:
            self.start_var.set(choice[0])
            self.end_var.set(choice[1])
            self.search()

    @safe
    def book(self):
        room_id = int(self.table.selected_id("аудиторию"))
        d = BookingDialog(self, self.core, self.user, room_id, self.date.get_date(), self.start_var.get(),
                          self.end_var.get(), parse_int(self.part_var.get(), "Количество участников", 1, 500),
                          self.prep_var.get())
        if d.show():
            self.app.refresh_all()
            self.search()


def equipment_text(req) -> str:
    """Краткое описание заявки на оборудование для колонки таблицы броней."""
    if req is None:
        return ""
    return f"{EqStatus(req['status']).title}: {req['items']}"


def booking_values(b, with_author: bool = False, eq_req=None) -> list:
    st = parse_dt(b["start_dt"])
    values = [b["id"], st.strftime("%d.%m.%Y"), f"{b['start_dt'][11:]}–{b['end_dt'][11:]}",
              f"{b['building']}, {b['room_number']}", b["event_type"], b["participants"],
              STATUS_TITLES[Status(b["status"])], equipment_text(eq_req), b["reject_reason"],
              "да" if b["prep"] else "", Recurrence(b["recurrence"]).title if b["series_id"] else "", b["comment"]]
    if with_author:
        values.insert(4, f"{b['last_name']} {b['first_name'][:1]}.")
    return values


def status_tag(status: str):
    return status_style(status)


BOOKING_COLUMNS = ["№", "Дата", "Время", "Аудитория", "Мероприятие", "Участников", "Статус", "Оборудование",
                   "Причина отклонения", "Подготовка", "Серия", "Комментарий"]
BOOKING_WIDTHS = [50, 85, 95, 110, 140, 80, 120, 220, 200, 80, 140, 200]


class MyBookingsTab(ttk.Frame):
    """Собственные заявки и брони (п. 4.1.1.2, подпункты 5–7; п. 4.1.1.3, подпункты 3–4)."""

    def __init__(self, master, app):
        super().__init__(master, padding=6)
        self.app, self.core, self.user = app, app.core, app.user
        bar = ttk.Frame(self)
        bar.pack(fill="x")
        ttk.Label(bar, text="Статус").pack(side="left")
        self.status_var = tk.StringVar(value="все")
        statuses = list(Status) if self.user.role == Role.STUDENT else [s for s in Status if s != Status.DRAFT]
        self.statuses = statuses
        cb = ttk.Combobox(bar, textvariable=self.status_var, state="readonly", width=18,
                          values=["все"] + [s.title for s in statuses])
        cb.pack(side="left", **PAD)
        cb.bind("<<ComboboxSelected>>", lambda e: self.refresh())
        ttk.Button(bar, text="Обновить", command=self.refresh).pack(side="left", **PAD)
        tip(ttk.Button(bar, text="Открыть", command=self.open_card),
            "Карточка заявки: все сведения, ответ администратора и история (или двойной щелчок).").pack(
            side="left", **PAD)
        tip(ttk.Button(bar, text="Запросить оборудование…", command=self.request_equipment),
            "Попросить принести в аудиторию оборудование, которого в ней нет. Если заявка по брони "
            "на рассмотрении, кнопка предложит её отменить.").pack(side="left", **PAD)
        tip(ttk.Button(bar, text="Создать похожую", command=self.copy),
            "Новая заявка с теми же аудиторией, временем, участниками и мероприятием на ближайший такой же "
            "день недели. Удобно для повторения отклонённой или прошедшей заявки.").pack(side="left", **PAD)
        tip(ttk.Button(bar, text="Отменить", command=self.cancel),
            f"Отмена возможна не позднее чем за {self.core.cfg.cancel_before_hours} ч до начала.").pack(
            side="left", **PAD)
        bar2 = ttk.Frame(self)
        bar2.pack(fill="x", pady=(4, 0))
        tip(ttk.Button(bar2, text="Исправить", command=self.edit_draft),
            "Изменить черновик или заявку, возвращённую на доработку: дату, время, аудиторию, комментарий.").pack(
            side="left", **PAD)
        tip(ttk.Button(bar2, text="Отправить на согласование", style="Accent.TButton", command=self.submit_draft),
            "Отправить выбранные черновики и исправленные заявки на согласование.").pack(side="left", **PAD)
        ttk.Label(bar2, text="Заявки, возвращённые на доработку, выделены фиолетовым: исправьте их и отправьте "
                             "снова.", style="Muted.TLabel").pack(side="left", padx=8)
        self.info_label = ttk.Label(bar, text="")
        self.info_label.pack(side="right")
        self.table = Table(self, BOOKING_COLUMNS, BOOKING_WIDTHS, filter_box=True,
                           empty_text="У вас пока нет заявок.",
                           empty_action=("Найти аудиторию", lambda: self.app.open_section(SearchTab)))
        self.table.pack(fill="both", expand=True, pady=(6, 0))
        self.table.bind_double(self.open_card)
        self.refresh()

    @safe
    def open_card(self):
        """Карточка заявки: сведения, ответ администратора и история (двойной щелчок по строке)."""
        from .requests import RequestCard  # отложенный импорт: модуль заявок сам использует эту вкладку
        RequestCard(self, self.core, self.user, self._selected()[0], on_change=self.app.refresh_all).show()

    def refresh(self):
        st = next((s.value for s in self.statuses if s.title == self.status_var.get()), "")
        rows = self.core.bookings.user_bookings(self.user, st)
        eq = self.core.equipment.by_booking(b["id"] for b in rows)
        self.table.set_rows((b["id"], booking_values(b, eq_req=eq.get(b["id"])), status_tag(b["status"]))
                            for b in rows)
        lim = self.core.cfg.limits_for(self.user.role).max_active
        active = self.core.bookings.active_count(self.user.id)
        self.info_label.configure(text=f"Активных: {active}" + (f" из {lim}" if lim else ""))

    def _selected(self):
        ids = self.table.selected_ids()
        if not ids:
            raise ValidationError("Выберите заявку в таблице.")
        return [int(i) for i in ids]

    @safe
    def cancel(self):
        ids = self._selected()
        if not messagebox.askyesno("Отмена", f"Отменить выбранные записи ({len(ids)})?", parent=self):
            return
        errors = []
        for i in ids:
            try:
                self.core.bookings.cancel(self.user, i)
            except ValidationError as e:
                errors.append(f"№{i}: {e}")
        self.app.refresh_all()
        if errors:
            raise ValidationError("Не все записи отменены:\n" + "\n".join(errors))

    @safe
    def request_equipment(self):
        b = self.core.bookings.get(self._selected()[0])
        current = self.core.equipment.by_booking([b["id"]]).get(b["id"])
        if current is not None and current["status"] in (EqStatus.PENDING.value, EqStatus.APPROVED.value):
            if messagebox.askyesno("Оборудование", f"По брони №{b['id']} уже есть заявка на оборудование "
                                                   f"({equipment_text(current)}).\nОтменить её?", parent=self):
                self.core.equipment.cancel(self.user, current["id"])
                self.refresh()
            return
        res = EquipmentPickDialog(self, self.core, b["room_id"],
                                  title=f"Оборудование к брони №{b['id']} ({b['building']}, {b['room_number']})").show()
        if res is not None:
            items, comment = res
            self.core.equipment.create(self.user, b["id"], items, comment)
            messagebox.showinfo("Оборудование", f"Заявка отправлена: {items_text(self.core, items)}.\n"
                                                "Ответ администратора придёт в уведомления.", parent=self)
            self.refresh()

    @safe
    def copy(self):
        b = self.core.bookings.get(self._selected()[0])
        if BookingDialog(self, self.core, self.user, template=b).show():
            self.app.refresh_all()

    @safe
    def edit_draft(self):
        b = self.core.bookings.get(self._selected()[0])
        if b["status"] not in (Status.DRAFT.value, Status.RETURNED.value):
            raise ValidationError("Исправлять можно черновик или заявку, возвращённую на доработку.")
        if BookingDialog(self, self.core, self.user, draft=b).show():
            self.refresh()

    @safe
    def submit_draft(self):
        errors, done = [], 0
        for i in self._selected():
            try:
                self.core.bookings.submit_draft(self.user, i)
                done += 1
            except ValidationError as e:
                errors.append(f"№{i}: {e}")
        self.app.refresh_all()
        if errors:
            raise ValidationError(f"Отправлено: {done}. Ошибки:\n" + "\n".join(errors))
        messagebox.showinfo("BaumanSpace", f"Отправлено: {done}.", parent=self)


KIND_TITLES = {"schedule": "занятие по расписанию", "booking": "подтверждённая бронь",
               "pending": "заявка на согласовании", "block": "блокировка"}


class GridCanvas(ttk.Frame):
    """Сетка занятости: строки — дни или аудитории, столбцы — временные слоты по 30 минут."""

    def __init__(self, master):
        super().__init__(master)
        self.canvas = tk.Canvas(self, background="#FFFFFF", highlightthickness=1,
                                highlightbackground=C["border"])
        ys = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        xs = ttk.Scrollbar(self, orient="horizontal", command=self.canvas.xview)
        self.canvas.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        legend = ttk.Frame(self)
        legend.grid(row=2, column=0, sticky="w", pady=(8, 2))
        for kind, title in KIND_TITLES.items():
            tk.Frame(legend, width=14, height=14, background=KIND_FILL[kind], highlightthickness=1,
                     highlightbackground=KIND_OUTLINE[kind]).pack(side="left", padx=(0, 5))
            ttk.Label(legend, text=title, style="Muted.TLabel").pack(side="left", padx=(0, 16))
        self.status = ttk.Label(self, text="Наведите указатель на интервал, чтобы увидеть подробности.",
                                style="Muted.TLabel")
        self.status.grid(row=3, column=0, sticky="w")

    def _show_info(self, text: str, _event=None) -> None:
        self.status.configure(text=text, style="TLabel")

    def draw(self, rows, items, work_start: int, work_end: int, label_w: int = 110):
        """rows: [(ключ, подпись, причина нерабочего дня или "")]; items: [(ключ, начало, конец, вид, подпись)]."""
        c = self.canvas
        c.delete("all")
        slot, cw, rh, top = 30, 36, 30, 30
        nslots = (work_end - work_start + slot - 1) // slot
        width = label_w + nslots * cw
        height = top + rh * len(rows)
        c.create_rectangle(0, 0, width, top, fill=C["bg"], outline="")
        for i in range(len(rows)):
            y = top + i * rh
            if i % 2:
                c.create_rectangle(0, y, width, y + rh, fill=C["stripe"], outline="")
        for j in range(nslots + 1):
            x = label_w + j * cw
            hour = (work_start + j * slot) % 60 == 0
            c.create_line(x, top, x, height, fill=C["border"] if hour else C["border_light"])
            if j < nslots and hour:
                c.create_text(x + 3, top / 2, text=from_minutes(work_start + j * slot), anchor="w",
                              font=(FONT, 8), fill=C["muted"])
        index = {}
        for i, (key, label, off) in enumerate(rows):
            y = top + i * rh
            index[key] = y
            if off:  # нерабочий день
                c.create_rectangle(label_w, y, width, y + rh, fill=C["neutral_bg"], outline="")
                c.create_text(label_w + 10, y + rh / 2, text=off, anchor="w", fill=C["muted"], font=(FONT, 8))
            c.create_line(0, y, width, y, fill=C["border_light"])
            c.create_text(10, y + rh / 2, text=label, anchor="w", font=(FONT, 9, "bold"), fill=C["text"])
        c.create_line(0, height, width, height, fill=C["border_light"])
        c.create_line(label_w, 0, label_w, height, fill=C["border"])
        for n, (key, s, e, kind, text) in enumerate(items):
            if key not in index:
                continue
            s, e = max(s, work_start), min(e, work_end)
            if e <= s:
                continue
            x1 = label_w + (s - work_start) / slot * cw
            x2 = label_w + (e - work_start) / slot * cw
            y = index[key]
            tag = f"item{n}"
            c.create_rectangle(x1 + 1, y + 3, x2 - 1, y + rh - 3, fill=KIND_FILL[kind], outline=KIND_OUTLINE[kind],
                               tags=tag)
            if x2 - x1 > 70:
                c.create_text(x1 + 6, y + rh / 2, text=text.split(": ", 1)[-1][: int((x2 - x1) / 7)], anchor="w",
                              font=(FONT, 8), fill=C["text"], tags=tag)
            info = f"{from_minutes(s)}–{from_minutes(e)} · {text}"
            c.tag_bind(tag, "<Enter>", functools.partial(self._show_info, info))
        c.configure(scrollregion=(0, 0, width + 10, height + 10))
        if not rows:
            c.create_text(12, top + 20, text=EMPTY_HINT, anchor="w", fill=C["warning"], width=700)


def week_grid(core, room_id: int, start: date) -> tuple:
    """Строки (дни недели) и интервалы занятости аудитории для GridCanvas."""
    days = [start + timedelta(days=i) for i in range(7)]
    names = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
    rows = [(d, f"{names[d.weekday()]} {d:%d.%m}", core.cfg.day_off_reason(d)) for d in days]
    items = []
    for _rid, s, e, kind, text in core.bookings.occupancy([room_id], days[0], days[-1]):
        d = s.date()
        while d <= e.date() and d <= days[-1]:
            s_min = s.hour * 60 + s.minute if d == s.date() else 0
            e_min = e.hour * 60 + e.minute if d == e.date() else 24 * 60
            items.append((d, s_min, e_min, kind, text))
            d += timedelta(days=1)
    return rows, items


class RoomCard(Dialog):
    """Карточка аудитории: сведения, занятость на неделю, избранное, бронирование."""

    def __init__(self, master, core, user, room, day: date, start: str, end: str, participants: int = 1,
                 prep: bool = False, on_change=None):
        super().__init__(master, f"Аудитория {room.number} · {room.building}")
        self.resizable(True, True)
        self.core, self.user, self.room = core, user, room
        self.args = (day, start, end, participants, prep)
        self.on_change = on_change
        b = self.body
        head = ttk.Frame(b)
        head.pack(fill="x")
        ttk.Label(head, text=f"Аудитория {room.number}", style="Title.TLabel").pack(side="left")
        self.fav_btn = ttk.Button(head, style="Star.TButton", command=self.toggle_fav)
        self.fav_btn.pack(side="right")
        self._fav_text()
        bld = next((r for r in core.catalog.building_rows() if r["code"] == room.building), None)
        where = f"{bld['name']} ({room.building})" if bld else room.building
        ttk.Label(b, text=where + (f" · {bld['address']}" if bld and bld["address"] else ""),
                  style="Muted.TLabel").pack(anchor="w", pady=(0, 10))
        info = ttk.Frame(b)
        info.pack(fill="x")
        facts = [("Вид помещения", room.type_name or "—"), ("Этаж", str(room.floor)),
                 ("Вместимость", f"{room.capacity} мест"),
                 ("Оборудование", ", ".join(room.equipment) or "нет сведений"),
                 ("Подразделение", room.department or "—"),
                 ("Бронирование", "по согласованию с подразделением (бронь подтверждает администратор)"
                  if room.requires_approval else "свободное"),
                 ("Доступна для МГН", "да" if room.accessible else "нет сведений")]
        for n, (k, v) in enumerate(facts):
            ttk.Label(info, text=k, style="Muted.TLabel").grid(row=n, column=0, sticky="nw", padx=(0, 16), pady=2)
            ttk.Label(info, text=v, wraplength=620, justify="left").grid(row=n, column=1, sticky="w", pady=2)
        ttk.Label(b, text="Занятость на неделю", style="H2.TLabel").pack(anchor="w", pady=(14, 4))
        grid = GridCanvas(b)
        grid.canvas.configure(width=860, height=250)
        grid.pack(fill="both", expand=True)
        monday = day - timedelta(days=day.weekday())
        rows, items = week_grid(core, room.id, monday)
        grid.draw(rows, items, core.cfg.work_start_min, core.cfg.work_end_min)
        bar = ttk.Frame(b)
        bar.pack(fill="x", pady=(10, 0))
        ttk.Button(bar, text="Забронировать…", style="Accent.TButton", command=self.book).pack(side="right", **PAD)
        ttk.Button(bar, text="Закрыть", command=self.destroy).pack(side="right", **PAD)

    def _fav_text(self):
        on = self.room.id in self.core.catalog.favorite_ids(self.user.id)
        self.fav_btn.configure(text="★ В избранном" if on else "☆ В избранное")

    def toggle_fav(self):
        self.core.catalog.toggle_favorite(self.user.id, self.room.id)
        self._fav_text()
        if self.on_change:
            self.on_change()

    @safe
    def book(self):
        day, start, end, participants, prep = self.args
        if BookingDialog(self, self.core, self.user, self.room.id, day, start, end,
                         min(participants, self.room.capacity), prep).show():
            self.destroy()
            if self.on_change:
                self.on_change()


class CalendarTab(ttk.Frame):
    """Занятость аудитории на неделю (п. 4.1.1.2, подпункт 8)."""

    def __init__(self, master, app):
        super().__init__(master, padding=6)
        self.app, self.core = app, app.core
        bar = ttk.Frame(self)
        bar.pack(fill="x")
        ttk.Label(bar, text="Корпус").pack(side="left")
        self.building_var = tk.StringVar()
        self.building_cb = ttk.Combobox(bar, textvariable=self.building_var, state="readonly", width=10)
        self.building_cb.pack(side="left", **PAD)
        self.building_cb.bind("<<ComboboxSelected>>", lambda e: self._fill_rooms())
        ttk.Label(bar, text="Аудитория").pack(side="left")
        self.room_var = tk.StringVar()
        self.room_cb = ttk.Combobox(bar, textvariable=self.room_var, state="readonly", width=12)
        self.room_cb.pack(side="left", **PAD)
        self.room_cb.bind("<<ComboboxSelected>>", lambda e: self.refresh())
        ttk.Label(bar, text="Неделя с").pack(side="left")
        today = date.today()
        self.date = DateEntry(bar, today - timedelta(days=today.weekday()))
        self.date.pack(side="left", **PAD)
        tip(ttk.Button(bar, text="◀", width=3, command=lambda: self.shift(-7)), "Предыдущая неделя").pack(side="left")
        tip(ttk.Button(bar, text="▶", width=3, command=lambda: self.shift(7)), "Следующая неделя").pack(side="left")
        ttk.Button(bar, text="Показать", command=self.refresh).pack(side="left", **PAD)
        tip(ttk.Button(bar, text="Печать недели…", command=self.print_week),
            "Сохранить расписание аудитории на неделю в Excel, подготовленное для печати на листе А4 "
            "(например, чтобы повесить на дверь аудитории).").pack(side="left", **PAD)
        self.grid_view = GridCanvas(self)
        self.grid_view.pack(fill="both", expand=True, pady=(6, 0))
        self.reload_refs()

    def _room(self):
        return next((r for r in self.rooms if r.building == self.building_var.get()
                     and r.number == self.room_var.get()), None)

    @safe
    def print_week(self):
        room = self._room()
        if room is None:
            raise ValidationError("Выберите корпус и аудиторию.")
        monday = self.date.get_date()
        monday -= timedelta(days=monday.weekday())
        name = f"{room.building}_{room.number}_{monday:%Y%m%d}.xlsx".replace(" ", "_")
        path = filedialog.asksaveasfilename(parent=self, title="Расписание аудитории на неделю",
                                            defaultextension=".xlsx", initialfile=name,
                                            filetypes=[("Excel", "*.xlsx")])
        if not path:
            return
        items = self.core.bookings.occupancy([room.id], monday, monday + timedelta(days=6))
        self.core.reports.export_week(path, room, monday, items)
        messagebox.showinfo("Печать недели", f"Расписание сохранено:\n{path}\n\nОткройте файл в Excel и "
                                             "выберите «Печать» — лист уже настроен под А4.", parent=self)

    def reload_refs(self):
        self.rooms = self.core.catalog.rooms()
        buildings = self.core.catalog.buildings()
        self.building_cb.configure(values=buildings)
        if buildings and self.building_var.get() not in buildings:
            self.building_var.set(buildings[0])
        self._fill_rooms()

    def _fill_rooms(self):
        rooms = [r for r in self.rooms if r.building == self.building_var.get()]
        self.room_cb.configure(values=[r.number for r in rooms])
        if rooms and self.room_var.get() not in [r.number for r in rooms]:
            self.room_var.set(rooms[0].number)
        self.refresh()

    def shift(self, days):
        self.date.shift(days)
        self.refresh()

    @safe
    def refresh(self):
        room = self._room()
        if room is None:
            self.grid_view.draw([], [], self.core.cfg.work_start_min, self.core.cfg.work_end_min)
            return
        rows, items = week_grid(self.core, room.id, self.date.get_date())
        self.grid_view.draw(rows, items, self.core.cfg.work_start_min, self.core.cfg.work_end_min)


class LoadTab(ttk.Frame):
    """Загрузка аудиторий корпуса на дату (п. 4.1.1.3, подпункт 5)."""

    def __init__(self, master, app):
        super().__init__(master, padding=6)
        self.app, self.core = app, app.core
        bar = ttk.Frame(self)
        bar.pack(fill="x")
        ttk.Label(bar, text="Корпус").pack(side="left")
        self.building_var = tk.StringVar()
        self.building_cb = ttk.Combobox(bar, textvariable=self.building_var, state="readonly", width=10)
        self.building_cb.pack(side="left", **PAD)
        self.building_cb.bind("<<ComboboxSelected>>", lambda e: self.refresh())
        ttk.Label(bar, text="Дата").pack(side="left")
        self.date = DateEntry(bar, date.today())
        self.date.pack(side="left", **PAD)
        tip(ttk.Button(bar, text="◀", width=3, command=lambda: self.shift(-1)), "Предыдущий день").pack(side="left")
        tip(ttk.Button(bar, text="▶", width=3, command=lambda: self.shift(1)), "Следующий день").pack(side="left")
        ttk.Button(bar, text="Показать", command=self.refresh).pack(side="left", **PAD)
        self.grid_view = GridCanvas(self)
        self.grid_view.pack(fill="both", expand=True, pady=(6, 0))
        self.reload_refs()

    def reload_refs(self):
        buildings = self.core.catalog.buildings()
        self.building_cb.configure(values=buildings)
        if buildings and self.building_var.get() not in buildings:
            self.building_var.set(buildings[0])
        self.refresh()

    def shift(self, days):
        self.date.shift(days)
        self.refresh()

    @safe
    def refresh(self):
        d = self.date.get_date()
        rooms = self.core.catalog.rooms(self.building_var.get()) if self.building_var.get() else []
        off = self.core.cfg.day_off_reason(d)
        rows = [(r.id, f"{r.number} ({r.capacity})", off) for r in rooms]
        items = []
        for rid, s, e, kind, text in self.core.bookings.occupancy([r.id for r in rooms], d, d):
            s_min = s.hour * 60 + s.minute if s.date() == d else 0
            e_min = e.hour * 60 + e.minute if e.date() == d else 24 * 60
            items.append((rid, s_min, e_min, kind, text))
        self.grid_view.draw(rows, items, self.core.cfg.work_start_min, self.core.cfg.work_end_min, label_w=90)

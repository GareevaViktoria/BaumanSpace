"""Окно создания заявки / брони (п. 4.1.1.2, подпункты 2–5; п. 4.1.1.3)."""
from __future__ import annotations

import tkinter as tk
from datetime import date, timedelta
from tkinter import messagebox, ttk

from ..domain import BookingRequest, Recurrence, Role, ValidationError, parse_dt, ru_date
from ..services.booking import series_dates
from .widgets import PAD, DateEntry, Dialog, PairPicker, parse_int, safe, time_values, tip


def similar_date(core, original: date) -> date:
    """Ближайший рабочий день с тем же днём недели, что и у образца, начиная с завтрашнего дня."""
    today = core.clock().date()
    d = original
    while d <= today or not core.cfg.is_working_day(d):
        d += timedelta(days=7)
    return d


class BookingDialog(Dialog):
    def __init__(self, master, core, user, room_id=None, day: date | None = None, start="10:00", end="11:30",
                 participants=1, prep=False, draft=None, template=None):
        """Окно бронирования.

        @param draft черновик для редактирования (строка bookings) или None
        @param template заявка-образец для «Создать похожую»: копируются аудитория, время, участники,
               тип мероприятия, подготовка и комментарий; дата — ближайший такой же день недели в будущем
        """
        super().__init__(master, "Исправление заявки" if draft else "Бронирование аудитории")
        self.core, self.user, self.draft = core, user, draft
        source = draft if draft is not None else template
        self.rooms = core.catalog.rooms()
        self.room_titles = [f"ауд. {r.number} — {r.type_name or 'без типа'}, {r.capacity} мест"
                            for r in self.rooms]
        self.events = core.catalog.items("event_types")
        if source is not None:
            room_id = source["room_id"]
            st, en = parse_dt(source["start_dt"]), parse_dt(source["end_dt"])
            day, start, end = st.date(), st.strftime("%H:%M"), en.strftime("%H:%M")
            participants, prep = source["participants"], bool(source["prep"])
            if template is not None:
                day = similar_date(core, day)
        b = self.body
        r = 0
        ttk.Label(b, text="Корпус*").grid(row=r, column=0, sticky="w", **PAD)
        current = next((x for x in self.rooms if x.id == room_id), None)
        self.building_var = tk.StringVar(value=current.building if current else "")
        bcb = ttk.Combobox(b, textvariable=self.building_var, values=core.catalog.buildings(), state="readonly",
                           width=10)
        bcb.grid(row=r, column=1, sticky="w", **PAD)
        bcb.bind("<<ComboboxSelected>>", lambda _e: self._fill_rooms())
        r += 1
        ttk.Label(b, text="Аудитория*").grid(row=r, column=0, sticky="w", **PAD)
        self.room_var = tk.StringVar()
        self.room_cb = ttk.Combobox(b, textvariable=self.room_var, state="readonly", width=52)
        self.room_cb.grid(row=r, column=1, columnspan=3, sticky="ew", **PAD)
        self._fill_rooms()
        if current is not None:
            self.room_var.set(self.room_titles[self.rooms.index(current)])
        self.room_cb.bind("<<ComboboxSelected>>", lambda _e: self._approval_note(), add="+")
        r += 1
        self.approval_label = ttk.Label(b, text="", style="Warn.TLabel", wraplength=520, justify="left")
        self.approval_label.grid(row=r, column=1, columnspan=3, sticky="w", padx=4)
        r += 1
        if draft is not None and draft["status"] == "returned" and draft["reject_reason"]:
            ttk.Label(b, text="Администратор просит исправить:\n" + draft["reject_reason"], style="Warn.TLabel",
                      wraplength=520, justify="left").grid(row=r, column=0, columnspan=4, sticky="w", **PAD)
            r += 1
        self._approval_note()
        ttk.Label(b, text="Дата*").grid(row=r, column=0, sticky="w", **PAD)
        self.date = DateEntry(b, day or date.today())
        self.date.grid(row=r, column=1, sticky="w", **PAD)
        r += 1
        times = time_values(core.cfg)
        ttk.Label(b, text="Начало*").grid(row=r, column=0, sticky="w", **PAD)
        self.start_var = tk.StringVar(value=start)
        ttk.Combobox(b, textvariable=self.start_var, values=times, width=8).grid(row=r, column=1, sticky="w", **PAD)
        ttk.Label(b, text="Окончание*").grid(row=r, column=2, sticky="e", **PAD)
        self.end_var = tk.StringVar(value=end)
        ttk.Combobox(b, textvariable=self.end_var, values=times, width=8).grid(row=r, column=3, sticky="w", **PAD)
        r += 1
        ttk.Label(b, text="или пара").grid(row=r, column=0, sticky="w", **PAD)
        tip(PairPicker(b, core.cfg, self.start_var, self.end_var, width=24),
            "Выбор пары подставляет её время по расписанию звонков МГТУ.").grid(
            row=r, column=1, columnspan=3, sticky="w", **PAD)
        r += 1
        ttk.Label(b, text="Участников*").grid(row=r, column=0, sticky="w", **PAD)
        self.part_var = tk.StringVar(value=str(participants))
        ttk.Spinbox(b, from_=1, to=500, textvariable=self.part_var, width=8).grid(row=r, column=1, sticky="w", **PAD)
        r += 1
        ttk.Label(b, text="Тип мероприятия*").grid(row=r, column=0, sticky="w", **PAD)
        self.event_var = tk.StringVar()
        ev_cb = ttk.Combobox(b, textvariable=self.event_var, values=[e["name"] for e in self.events],
                             state="readonly", width=30)
        ev_cb.grid(row=r, column=1, columnspan=3, sticky="w", **PAD)
        if source is not None:
            for i, e in enumerate(self.events):
                if e["id"] == source["event_type_id"]:
                    ev_cb.current(i)
        r += 1
        self.rec_var = tk.StringVar(value=Recurrence.NONE.title)
        self.rep_var = tk.StringVar(value="2")
        if draft is None:
            ttk.Label(b, text="Регулярность").grid(row=r, column=0, sticky="w", **PAD)
            rec_cb = ttk.Combobox(b, textvariable=self.rec_var, values=[x.title for x in Recurrence],
                                  state="readonly", width=22)
            rec_cb.grid(row=r, column=1, sticky="w", **PAD)
            tip(rec_cb, "Числитель — нечётная учебная неделя, знаменатель — чётная (отсчёт от начала семестра, "
                        "параметр semester_start в config.json). Каждая дата серии проверяется отдельно.")
            ttk.Label(b, text="Сколько раз").grid(row=r, column=2, sticky="e", **PAD)
            self.rep_spin = tip(ttk.Spinbox(b, from_=2, to=16, textvariable=self.rep_var, width=6,
                                            command=self._update_dates),
                                "Число дат в серии (от 2 до 16). Для разовой брони не используется.")
            self.rep_spin.grid(row=r, column=3, sticky="w", **PAD)
            r += 1
            self.dates_label = ttk.Label(b, text="", style="Muted.TLabel", wraplength=520, justify="left")
            self.dates_label.grid(row=r, column=1, columnspan=3, sticky="w", **PAD)
            r += 1
            rec_cb.bind("<<ComboboxSelected>>", lambda _e: self._update_dates())
            self.rep_var.trace_add("write", lambda *_a: self._update_dates())
            self.date.var.trace_add("write", lambda *_a: self._update_dates())
            self._update_dates()
        self.prep_var = tk.BooleanVar(value=prep)
        tip(ttk.Checkbutton(b, text="Требуется время на подготовку (+15 минут до начала)", variable=self.prep_var),
            "Аудитория будет занята с учётом 15 минут до начала; этот интервал тоже должен входить "
            "в рабочее время.").grid(row=r, column=0, columnspan=4, sticky="w", **PAD)
        r += 1
        self.extra_items: dict = {}
        self.extra_comment = ""
        if draft is None:
            ttk.Label(b, text="Оборудование").grid(row=r, column=0, sticky="w", **PAD)
            eq_row = ttk.Frame(b)
            eq_row.grid(row=r, column=1, columnspan=3, sticky="w")
            tip(ttk.Button(eq_row, text="Запросить…", command=self.pick_equipment),
                "Если в аудитории нет нужного оборудования (проектор, ноутбук…), его можно запросить: "
                "заявку рассмотрит администратор.").pack(side="left", padx=(4, 8))
            self.extra_label = ttk.Label(eq_row, text="не требуется", style="Muted.TLabel")
            self.extra_label.pack(side="left")
            self.room_cb.bind("<<ComboboxSelected>>", lambda _e: self._reset_extra(), add="+")
            r += 1
        ttk.Label(b, text="Комментарий").grid(row=r, column=0, sticky="nw", **PAD)
        self.comment = tk.Text(b, width=52, height=4, wrap="word")
        self.comment.grid(row=r, column=1, columnspan=3, sticky="ew", **PAD)
        if source is not None:
            self.comment.insert("1.0", source["comment"])
        r += 1
        self.counter = ttk.Label(b, text="0/500", style="Muted.TLabel")
        self.counter.grid(row=r, column=3, sticky="e")
        self.comment.bind("<KeyRelease>", self._count)
        self._count()
        r += 1
        lim = core.cfg.limits_for(user.role)
        dur = f"до {lim.max_minutes // 60} ч" if lim.max_minutes else "в пределах рабочего дня"
        ttk.Label(b, text=f"Ваши ограничения: горизонт {lim.horizon_days} дн., длительность {dur}; "
                          f"рабочее время {core.cfg.work_start}–{core.cfg.work_end}, шаг {core.cfg.slot_minutes} мин.",
                  style="Muted.TLabel", wraplength=520).grid(row=r, column=0, columnspan=4, sticky="w", **PAD)
        r += 1
        bar = ttk.Frame(b)
        bar.grid(row=r, column=0, columnspan=4, sticky="ew", pady=(8, 0))
        if draft is not None:
            ttk.Button(bar, text="Сохранить черновик", style="Accent.TButton", command=self.save_draft_changes).pack(
                side="right", **PAD)
        else:
            main_text = "Отправить на согласование" if user.role == Role.STUDENT else "Забронировать"
            ttk.Button(bar, text=main_text, command=self.submit, style="Accent.TButton").pack(side="right", **PAD)
            if user.role == Role.STUDENT:
                tip(ttk.Button(bar, text="Сохранить черновик", command=lambda: self.submit(as_draft=True)),
                    "Сохранить без отправки; черновик не занимает аудиторию.").pack(side="right", **PAD)
            tip(ttk.Button(bar, text="Проверить даты", command=self.check),
                "Показать, какие даты серии свободны, а какие — нет и почему.").pack(side="left", **PAD)
        tip(ttk.Button(bar, text="Подобрать время", command=self.suggest),
            "Найти ближайшее свободное время той же длительности в этой аудитории на выбранную дату.").pack(
            side="left", **PAD)
        ttk.Button(bar, text="Отмена", command=self.destroy).pack(side="right", **PAD)

    def _selected_room_id(self):
        title = self.room_var.get()
        return self.rooms[self.room_titles.index(title)].id if title in self.room_titles else None

    def _reset_extra(self):
        if self.extra_items:
            self.extra_items, self.extra_comment = {}, ""
            self.extra_label.configure(text="не требуется (аудитория изменена — выберите оборудование заново)")

    @safe
    def pick_equipment(self):
        room_id = self._selected_room_id()
        if room_id is None:
            raise ValidationError("Сначала выберите аудиторию.")
        res = EquipmentPickDialog(self, self.core, room_id, self.extra_items, self.extra_comment).show()
        if res is not None:
            self.extra_items, self.extra_comment = res
            self.extra_label.configure(text=items_text(self.core, self.extra_items) or "не требуется")

    def _update_dates(self, *_args):
        """Поле «Сколько раз» активно только для регулярной брони; ниже показываются даты серии."""
        rec = next((x for x in Recurrence if x.title == self.rec_var.get()), Recurrence.NONE)
        if rec == Recurrence.NONE:
            self.rep_spin.state(["disabled"])
            self.dates_label.configure(text="Разовая бронь — одна дата.")
            return
        self.rep_spin.state(["!disabled"])
        try:
            first = self.date.get_date()
            n = parse_int(self.rep_var.get(), "Число повторений", 2, 16)
        except ValidationError:
            self.dates_label.configure(text="Укажите дату и число повторений (2–16).")
            return
        dates = series_dates(first, rec, n, self.core.cfg.study_week)
        self.dates_label.configure(text=f"Будет {len(dates)} дат: " + ", ".join(f"{d:%d.%m}" for d in dates))

    def _approval_note(self):
        """Предупреждение, если бронь аудитории требует согласования с подразделением."""
        room_id = self._selected_room_id()
        room = next((x for x in self.rooms if x.id == room_id), None)
        if room is not None and room.requires_approval and self.user.role.value != "admin":
            self.approval_label.configure(text=f"Аудитория закреплена за подразделением «{room.department}»: "
                                               "бронь будет подтверждена после согласования администратором.")
        else:
            self.approval_label.configure(text="")

    def _fill_rooms(self):
        """Аудитории выбранного корпуса (выбор в два шага: корпус → аудитория)."""
        values = [t for t, x in zip(self.room_titles, self.rooms, strict=True)
                  if x.building == self.building_var.get()]
        self.room_cb.configure(values=values)
        if self.room_var.get() not in values:
            self.room_var.set("")
            if hasattr(self, "extra_label"):
                self._reset_extra()

    def _count(self, _=None):
        n = len(self.comment.get("1.0", "end-1c"))
        self.counter.configure(text=f"{n}/500", style="Warn.TLabel" if n > 500 else "Muted.TLabel")

    def request(self) -> BookingRequest:
        idx = self.room_titles.index(self.room_var.get()) if self.room_var.get() in self.room_titles else -1
        if idx < 0:
            raise ValidationError("Выберите корпус и аудиторию.")
        ev = next((e["id"] for e in self.events if e["name"] == self.event_var.get()), None)
        rec = next(x for x in Recurrence if x.title == self.rec_var.get())
        repeats = parse_int(self.rep_var.get(), "Число повторений", 2, 16) if rec != Recurrence.NONE else 1
        return BookingRequest(
            room_id=self.rooms[idx].id, day=self.date.get_date(), start=self.start_var.get().strip(),
            end=self.end_var.get().strip(),
            participants=parse_int(self.part_var.get(), "Количество участников", 1, 500),
            event_type_id=ev, comment=self.comment.get("1.0", "end-1c"), prep=self.prep_var.get(),
            recurrence=rec, repeats=repeats)

    @safe
    def check(self):
        res = self.core.bookings.check_series(self.user, self.request())
        lines = [(d, f"✔ {ru_date(d)} — свободно") for d in res.ok_dates] + \
                [(c.day, f"✖ {ru_date(c.day)}: {c.reason}") for c in res.conflicts]
        messagebox.showinfo("Проверка дат", "\n".join(t for _, t in sorted(lines)), parent=self)

    @safe
    def suggest(self):
        req = self.request()
        slots = self.core.bookings.suggest_slots(self.user, req.room_id, req.day, req.start, req.end, req.prep,
                                                 exclude_id=self.draft["id"] if self.draft else None)
        if not slots:
            raise ValidationError(f"На {ru_date(req.day)} в этой аудитории нет свободного интервала такой "
                                  "длительности. Выберите другую дату или найдите другую аудиторию на вкладке поиска.")
        choice = SlotDialog(self, req.day, slots).show()
        if choice:
            self.start_var.set(choice[0])
            self.end_var.set(choice[1])

    @safe
    def submit(self, as_draft: bool = False):
        req = self.request()
        dates = None
        if not as_draft:
            res = self.core.bookings.check_series(self.user, req)
            if res.conflicts:
                text = "\n".join(f"{ru_date(c.day)}: {c.reason}" for c in res.conflicts)
                if not res.ok_dates:
                    raise ValidationError("Бронирование невозможно:\n" + text)
                if not messagebox.askyesno(
                        "Конфликты на отдельных датах",
                        f"На следующие даты бронирование невозможно:\n{text}\n\n"
                        f"Отправить заявку только на остальные даты ({len(res.ok_dates)})?", parent=self):
                    return
                dates = res.ok_dates
        ids = self.core.bookings.create(self.user, req, dates=dates, as_draft=as_draft)
        status = self.core.bookings.get(ids[0])["status"]
        if as_draft:
            msg = f"Черновик сохранён ({len(ids)} дат(ы))."
        elif status == "pending":
            msg = f"Заявка отправлена на согласование ({len(ids)} дат(ы)). Ответ придёт в уведомления."
        else:
            msg = f"Бронь подтверждена ({len(ids)} дат(ы))."
        if self.extra_items:
            for bid in ids:
                self.core.equipment.create(self.user, bid, self.extra_items, self.extra_comment)
            msg += f"\nЗаявка на оборудование ({items_text(self.core, self.extra_items)}) отправлена администратору."
        messagebox.showinfo("BaumanSpace", msg, parent=self)
        self.result = ids
        self.destroy()

    @safe
    def save_draft_changes(self):
        self.core.bookings.update_draft(self.user, self.draft["id"], self.request())
        self.result = [self.draft["id"]]
        self.destroy()


class SlotDialog(Dialog):
    """Выбор одного из предложенных свободных интервалов."""

    def __init__(self, master, day, slots):
        super().__init__(master, "Свободное время")
        self.slots = slots
        ttk.Label(self.body, text=f"Свободные интервалы на {ru_date(day)} (ближайшие к желаемому времени):").pack(
            anchor="w")
        self.lb = tk.Listbox(self.body, height=min(len(slots), 10), width=40, exportselection=False)
        for slot in slots:  # (начало, окончание) или (начало, окончание, число свободных аудиторий)
            extra = f"   свободно аудиторий: {slot[2]}" if len(slot) > 2 else ""
            self.lb.insert("end", f"{slot[0]} – {slot[1]}{extra}")
        self.lb.selection_set(0)
        self.lb.pack(fill="x", **PAD)
        self.lb.bind("<Double-1>", lambda _e: self.ok())
        bar = ttk.Frame(self.body)
        bar.pack(fill="x")
        ttk.Button(bar, text="Выбрать", style="Accent.TButton", command=self.ok).pack(side="right", **PAD)
        ttk.Button(bar, text="Отмена", command=self.destroy).pack(side="right", **PAD)

    def ok(self):
        sel = self.lb.curselection()
        if sel:
            self.result = self.slots[sel[0]][:2]
        self.destroy()


class EquipmentPickDialog(Dialog):
    """Выбор оборудования, которого нет в аудитории, с количеством и комментарием."""

    def __init__(self, master, core, room_id: int, selected=None, comment: str = "",
                 title: str = "Дополнительное оборудование"):
        super().__init__(master, title)
        self.core = core
        self.missing = core.equipment.missing_equipment(room_id)
        selected = selected or {}
        ttk.Label(self.body, text="Отметьте, что нужно принести в аудиторию. Заявку рассмотрит администратор, "
                                  "ответ придёт в уведомления.", style="Muted.TLabel", wraplength=420,
                  justify="left").grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 8))
        self.vars: dict = {}
        if not self.missing:
            ttk.Label(self.body, text="В аудитории уже есть всё оборудование из справочника.").grid(
                row=1, column=0, columnspan=3, sticky="w")
        for n, e in enumerate(self.missing, start=1):
            chk = tk.BooleanVar(value=e["id"] in selected)
            qty = tk.StringVar(value=str(selected.get(e["id"], 1)))
            self.vars[e["id"]] = (chk, qty)
            ttk.Checkbutton(self.body, text=e["name"], variable=chk).grid(row=n, column=0, sticky="w", pady=1)
            ttk.Label(self.body, text="кол-во", style="Muted.TLabel").grid(row=n, column=1, sticky="e", padx=(16, 4))
            ttk.Spinbox(self.body, from_=1, to=50, textvariable=qty, width=5).grid(row=n, column=2, sticky="w")
        r = len(self.missing) + 1
        ttk.Label(self.body, text="Комментарий").grid(row=r, column=0, sticky="w", pady=(10, 2))
        self.comment = tk.Text(self.body, width=48, height=3, wrap="word")
        self.comment.insert("1.0", comment)
        self.comment.grid(row=r + 1, column=0, columnspan=3, sticky="ew")
        bar = ttk.Frame(self.body)
        bar.grid(row=r + 2, column=0, columnspan=3, sticky="e", pady=(10, 0))
        ttk.Button(bar, text="Готово", style="Accent.TButton", command=self.ok).pack(side="right", **PAD)
        ttk.Button(bar, text="Отмена", command=self.destroy).pack(side="right", **PAD)

    @safe
    def ok(self):
        items = {}
        for eq_id, (chk, qty) in self.vars.items():
            if chk.get():
                items[eq_id] = parse_int(qty.get(), "Количество", 1, 50)
        comment = self.comment.get("1.0", "end-1c").strip()
        if len(comment) > 500:
            raise ValidationError("Комментарий — не более 500 символов.")
        self.result = (items, comment)
        self.destroy()


def items_text(core, items: dict) -> str:
    names = {r["id"]: r["name"] for r in core.catalog.items("equipment")}
    return ", ".join(f"{names.get(e, e)}{' ×' + str(q) if q > 1 else ''}" for e, q in items.items())

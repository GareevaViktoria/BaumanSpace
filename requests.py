"""Заявки и брони: список с флажками, карточка заявки и смена статуса с комментарием.

Список (RequestsTab) показывает все заявки; флажками выбираются нужные, и кнопка
«Сменить статусы» применяет одно действие ко всем выбранным. Двойной щелчок открывает
карточку заявки (RequestCard): вкладки «Данные заявки» и «История статусов и обращения»,
кнопки «Отказать», «Вернуть на доработку», «Согласовать».
"""
from __future__ import annotations

import functools
import tkinter as tk
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from tkinter import filedialog, messagebox, ttk

from ..domain import STATUS_TITLES, Recurrence, Role, Status, ValidationError, parse_dt, ru_date
from ..services.equipment import EqStatus
from .theme import FONT, STATUS_CHIP, C
from .user_tabs import BOOKING_COLUMNS, BOOKING_WIDTHS, RoomCard, booking_values, equipment_text, status_tag
from .widgets import PAD, BackgroundTask, DateEntry, Dialog, ReplyDialog, Table, safe, time_values, tip

EXPORT_TYPES = [("Excel", "*.xlsx"), ("CSV (точка с запятой)", "*.csv")]
WEEKDAYS = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]


def ask_export_path(parent, name: str):
    return filedialog.asksaveasfilename(parent=parent, title="Экспорт", defaultextension=".xlsx",
                                        initialfile=name, filetypes=EXPORT_TYPES)


# ------------------------------------------------------------- смена статуса
@dataclass(frozen=True)
class StatusAction:
    """Действие администратора над заявкой: подпись, цвет кнопки, группа типовых комментариев."""

    button: str        # подпись кнопки и заголовок окна
    style: str         # Go — зелёная, Back — голубая, Stop — красная
    group: str         # группа типовых комментариев в templates.json
    required: bool     # комментарий обязателен
    result: str        # новый статус для строки «Статус: было → станет»
    prompt: str
    run: Callable      # run(core, admin, booking_id, text)


ACTIONS = {
    "approve": StatusAction("Согласовать", "Go.TButton", "approve", False, "Подтверждена",
                            "Перед подтверждением пересечения проверяются ещё раз. Комментарий можно не писать.",
                            lambda core, u, i, t: core.bookings.approve(u, i, t)),
    "return": StatusAction("Вернуть на доработку", "Back.TButton", "return", True, "Возвращена на доработку",
                           "Напишите, что исправить: автор сам выберет другое время или аудиторию и отправит "
                           "заявку снова.",
                           lambda core, u, i, t: core.bookings.return_for_revision(u, i, t)),
    "reject": StatusAction("Отказать", "Stop.TButton", "reject", True, "Отклонена",
                           "Причина отказа обязательна — автор получит её в уведомлении.",
                           lambda core, u, i, t: core.bookings.reject(u, i, t)),
    "cancel": StatusAction("Отменить бронь", "Stop.TButton", "cancel", True, "Отменена",
                           "Аудитория освободится; причину автор получит в уведомлении.",
                           lambda core, u, i, t: core.bookings.cancel(u, i, t)),
    "delete": StatusAction("Удалить", "Stop.TButton", "delete", True, "Удалена из списков",
                           "Запись исчезнет из списков, сведения о действии останутся в журнале изменений.",
                           lambda core, u, i, t: core.bookings.delete(u, i, t)),
}

# решения по заявкам на оборудование
EQ_ACTIONS = {
    "eq_approve": StatusAction("Одобрить", "Go.TButton", "eq_approve", False, "Будет предоставлено",
                               "Комментарий можно не писать (например, «принесут к началу занятия»).",
                               lambda core, u, i, t: core.equipment.approve(u, i, t)),
    "eq_reject": StatusAction("Отказать", "Stop.TButton", "eq_reject", True, "Отклонена",
                              "Причина обязательна — автор получит её в уведомлении.",
                              lambda core, u, i, t: core.equipment.reject(u, i, t)),
}

# какие действия доступны в карточке заявки в зависимости от статуса (справа налево)
CARD_ACTIONS = {"pending": ("approve", "return", "reject"), "approved": ("cancel",),
                "draft": ("cancel",), "returned": ("cancel",)}


def change_status(parent, core, user, key: str, ids: list) -> int:
    """Окно комментария и смена статуса заявок на бронь.

    @param key ключ действия из ACTIONS
    @param ids номера заявок
    @return сколько заявок обработано (0 — отмена или ошибки)
    """
    act = ACTIONS[key]
    if len(ids) == 1:
        b = core.bookings.get(ids[0])
        heading = f"{act.button} — заявка № {ids[0]}"
        status = f"{STATUS_TITLES[Status(b['status'])].capitalize()}  →  {act.result}"
    else:
        heading = f"{act.button} — выбрано заявок: {len(ids)}"
        status = f"→  {act.result} (для каждой выбранной заявки)"
    return _apply(parent, core, user, act, ids, heading, status)


def change_eq_status(parent, core, user, key: str, ids: list) -> int:
    """Окно комментария и решение по заявкам на оборудование (ключи из EQ_ACTIONS)."""
    act = EQ_ACTIONS[key]
    if len(ids) == 1:
        r = core.equipment.get(ids[0])
        heading = f"{act.button} — оборудование к заявке № {r['booking_id']}"
        status = f"{EqStatus(r['status']).title.capitalize()}  →  {act.result}"
    else:
        heading = f"{act.button} — выбрано заявок на оборудование: {len(ids)}"
        status = f"→  {act.result} (для каждой выбранной заявки)"
    return _apply(parent, core, user, act, ids, heading, status)


def _apply(parent, core, user, act: StatusAction, ids: list, heading: str, status: str) -> int:
    text = ReplyDialog(parent, act.button, act.prompt, core.templates.setdefault(act.group, []), act.required,
                       heading=heading, status=status, action="Подтвердить", action_style=act.style,
                       on_save=core.save_templates).show()
    if text is None:
        return 0
    done, errors = 0, []
    for i in ids:
        try:
            act.run(core, user, i, text)
            done += 1
        except ValidationError as e:
            errors.append(str(e))
    if errors:
        head = f"Выполнено: {done}.\nНе выполнено:\n" if len(ids) > 1 else ""
        messagebox.showwarning(act.button, head + "\n".join(errors), parent=parent)
    elif len(ids) > 1:
        messagebox.showinfo(act.button, f"Выполнено: {done}.", parent=parent)
    return done


# ------------------------------------------------------------------ список
class RequestsTab(ttk.Frame):
    """Все заявки и брони: фильтры, флажки, «Сменить статусы», карточка заявки по двойному щелчку."""

    def __init__(self, master, app):
        super().__init__(master, padding=6)
        self.app, self.core, self.user = app, app.core, app.user
        f = ttk.LabelFrame(self, text="Фильтры", padding=4)
        f.pack(fill="x")
        ttk.Label(f, text="С").pack(side="left")
        self.d_from = DateEntry(f, date.today() - timedelta(days=7))
        self.d_from.pack(side="left", **PAD)
        ttk.Label(f, text="по").pack(side="left")
        self.d_to = DateEntry(f, date.today() + timedelta(days=60))
        self.d_to.pack(side="left", **PAD)
        ttk.Label(f, text="Статус").pack(side="left")
        self.status_var = tk.StringVar(value=Status.PENDING.title)
        st_cb = ttk.Combobox(f, textvariable=self.status_var, state="readonly", width=22,
                             values=["все"] + [s.title for s in Status])
        st_cb.pack(side="left", **PAD)
        st_cb.bind("<<ComboboxSelected>>", lambda _e: self.refresh())
        ttk.Label(f, text="Корпус").pack(side="left")
        self.building_var = tk.StringVar(value="все")
        self.building_cb = ttk.Combobox(f, textvariable=self.building_var, state="readonly", width=8)
        self.building_cb.pack(side="left", **PAD)
        ttk.Label(f, text="Мероприятие").pack(side="left")
        self.event_var = tk.StringVar(value="все")
        self.event_cb = ttk.Combobox(f, textvariable=self.event_var, state="readonly", width=20)
        self.event_cb.pack(side="left", **PAD)
        ttk.Button(f, text="Применить", style="Accent.TButton", command=self.refresh).pack(side="left", **PAD)

        # панель действий над списком, как в ЭУ: открыть, сменить статусы, выгрузить, счётчик
        bar = ttk.Frame(self, style="Toolbar.TFrame", padding=(6, 4))
        bar.pack(fill="x", pady=(8, 0))
        tip(ttk.Button(bar, text="📄 Открыть заявку", style="Tool.TButton", command=self.open_card),
            "Карточка заявки: все сведения, проверка пересечений, история и кнопки согласования. "
            "То же — двойной щелчок по строке или Enter.").pack(side="left")
        self.change_btn = ttk.Button(bar, text="⇄ Сменить статусы", style="Tool.TButton", command=self.status_menu)
        tip(self.change_btn, "Применить действие ко всем заявкам, отмеченным флажками: согласовать, вернуть "
                             "на доработку, отказать, отменить или удалить.").pack(side="left")
        tip(ttk.Button(bar, text="✎ Перенести…", style="Tool.TButton", command=self.edit),
            "Перенести бронь в другую аудиторию, на другую дату или время (с обязательной причиной).").pack(
            side="left")
        tip(ttk.Button(bar, text="⭳ Выгрузить", style="Tool.TButton", command=self.export),
            "Сохранить список с текущими фильтрами в XLSX или CSV.").pack(side="left")
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=10, pady=2)
        self.info_label = ttk.Label(bar, text="", font=(FONT, 10, "bold"))
        self.info_label.pack(side="left")
        ttk.Label(bar, text="☐ в первой колонке — выбрать заявку, ☐ в заголовке — все",
                  style="Caption.TLabel").pack(side="right", padx=6)
        self.menu = tk.Menu(self, tearoff=0)
        for key in ("approve", "return", "reject"):
            self.menu.add_command(label=ACTIONS[key].button + "…", command=functools.partial(self.change, key))
        self.menu.add_separator()
        for key in ("cancel", "delete"):
            self.menu.add_command(label=ACTIONS[key].button + "…", command=functools.partial(self.change, key))

        cols = BOOKING_COLUMNS[:4] + ["Автор"] + BOOKING_COLUMNS[4:]
        widths = BOOKING_WIDTHS[:4] + [120] + BOOKING_WIDTHS[4:]
        self.table = Table(self, cols, widths, filter_box=True, check=True,
                           empty_text="Нет заявок и броней по выбранным условиям.\nИзмените фильтры и нажмите "
                                      "«Применить».")
        self.table.pack(fill="both", expand=True, pady=(4, 0))
        self.table.bind_double(self.open_card)
        self.table.tree.bind("<Return>", lambda _e: self.open_card())
        self.table.on_select(self._selected_changed)
        self.reload_refs()

    def reload_refs(self):
        self.building_cb.configure(values=["все"] + self.core.catalog.buildings())
        self.events = self.core.catalog.items("event_types")
        self.event_cb.configure(values=["все"] + [e["name"] for e in self.events])
        self.refresh()

    def _rows(self):
        st = next((s.value for s in Status if s.title == self.status_var.get()), "")
        building = "" if self.building_var.get() == "все" else self.building_var.get()
        ev = next((e["id"] for e in self.events if e["name"] == self.event_var.get()), None)
        return self.core.bookings.all_bookings(self.d_from.get_date("Дата начала"),
                                               self.d_to.get_date("Дата окончания"), st, building, ev)

    @safe
    def refresh(self):
        rows = self._rows()
        eq = self.core.equipment.by_booking(b["id"] for b in rows)
        self.table.set_rows((b["id"], booking_values(b, with_author=True, eq_req=eq.get(b["id"])),
                             status_tag(b["status"])) for b in rows)
        self.info_label.configure(text=f"Заявок: {len(rows)}")

    def _selected_changed(self, n: int) -> None:
        self.change_btn.configure(text=f"⇄ Сменить статусы  {n}" if n else "⇄ Сменить статусы")

    def _ids(self):
        ids = self.table.selected_ids()
        if not ids:
            raise ValidationError("Отметьте заявки флажками в первой колонке (или выделите строки).")
        return [int(i) for i in ids]

    @safe
    def status_menu(self):
        self._ids()
        x = self.change_btn.winfo_rootx()
        y = self.change_btn.winfo_rooty() + self.change_btn.winfo_height()
        try:
            self.menu.tk_popup(x, y)
        finally:
            self.menu.grab_release()

    @safe
    def change(self, key: str):
        if change_status(self, self.core, self.user, key, self._ids()):
            self.app.refresh_all()

    # прежние имена действий (горячие клавиши и проверки)
    def approve(self):
        self.change("approve")

    def reject(self):
        self.change("reject")

    def return_back(self):
        self.change("return")

    def cancel(self):
        self.change("cancel")

    def delete(self):
        self.change("delete")

    @safe
    def open_card(self):
        RequestCard(self, self.core, self.user, self._ids()[0], on_change=self.app.refresh_all).show()

    @safe
    def edit(self):
        b = self.core.bookings.get(self._ids()[0])
        if EditBookingDialog(self, self.core, self.user, b).show():
            self.app.refresh_all()

    @safe
    def export(self):
        rows = self._rows()
        path = ask_export_path(self, f"брони_{date.today():%Y%m%d}.xlsx")
        if not path:
            return
        df = self.core.reports.bookings_frame(rows)
        BackgroundTask(self, "Экспорт", lambda p: self.core.reports.export(df, path, "Брони"),
                       lambda _: messagebox.showinfo("Экспорт", f"Сохранено записей: {len(df)}\n{path}", parent=self))


# ---------------------------------------------------------- карточка заявки
class ScrollArea(ttk.Frame):
    """Прокручиваемая область: содержимое размещается в self.inner."""

    def __init__(self, master):
        super().__init__(master)
        self.canvas = tk.Canvas(self, background=C["surface"], highlightthickness=0)
        sb = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=sb.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.inner = ttk.Frame(self.canvas)
        self.win = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self.win, width=e.width))
        self.canvas.bind("<Enter>", lambda _e: self.canvas.bind_all("<MouseWheel>", self._wheel))
        self.canvas.bind("<Leave>", lambda _e: self.canvas.unbind_all("<MouseWheel>"))

    def _wheel(self, event):
        self.canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")


def section(master, title: str, fields, link=None):
    """Блок карточки: заголовок на светлой полосе и поля «подпись — значение».

    @param fields список (подпись, значение); пустые значения пропускаются
    @param link (текст, функция) — ссылка внизу блока
    """
    card = ttk.Frame(master, style="Card.TFrame")
    head = ttk.Frame(card, style="CardHead.TFrame", padding=(14, 8))
    head.pack(fill="x")
    ttk.Label(head, text=title, style="CardHead.TLabel").pack(side="left")
    body = ttk.Frame(card, padding=(14, 8, 14, 12))
    body.pack(fill="both", expand=True)
    for caption, value in fields:
        if value in (None, ""):
            continue
        ttk.Label(body, text=caption, style="Caption.TLabel").pack(anchor="w", pady=(4, 0))
        ttk.Label(body, text=str(value), wraplength=400, justify="left").pack(anchor="w")
    if link is not None:
        ttk.Button(body, text=link[0], style="Link.TButton", command=link[1]).pack(anchor="w", pady=(8, 0))
    return card, body


class RequestCard(Dialog):
    """Карточка заявки: «Данные заявки» и «История статусов и обращения»; действия по статусу.

    Администратор видит кнопки «Отказать», «Вернуть на доработку», «Согласовать» (для заявок на
    согласовании), «Перенести…» и «Отменить бронь»; автор — свои действия: «Исправить…» и «Отменить».
    """

    def __init__(self, master, core, user, booking_id: int, on_change=None):
        super().__init__(master, f"Заявка № {booking_id}")
        self.resizable(True, True)
        self.geometry("1040x700")
        self.minsize(900, 560)
        self.core, self.user, self.bid, self.on_change = core, user, booking_id, on_change
        self.is_admin = user.role == Role.ADMIN
        self.page = "data"
        self.build()

    # --- построение ------------------------------------------------------------------
    def build(self) -> None:
        for w in self.body.winfo_children():
            w.destroy()
        self.b = b = self.core.bookings.get(self.bid)
        self.hist = self.core.bookings.history(self.bid)
        head = ttk.Frame(self.body)
        head.pack(fill="x")
        ttk.Label(head, text=f"Заявка № {b['id']}", style="Title.TLabel").pack(side="left")
        bg, fg = STATUS_CHIP.get(b["status"], (C["neutral_bg"], C["muted"]))
        tk.Label(head, text=STATUS_TITLES[Status(b["status"])].capitalize(), background=bg, foreground=fg,
                 font=(FONT, 10, "bold"), padx=10, pady=3).pack(side="left", padx=12)
        ttk.Label(head, text=f"подана {ru_date(b['created_at'])} {b['created_at'][11:16]} · изменена "
                             f"{ru_date(b['updated_at'])} {b['updated_at'][11:16]}",
                  style="Muted.TLabel").pack(side="right")
        st = parse_dt(b["start_dt"])
        ttk.Label(self.body, text=f"{b['last_name']} {b['first_name']} · {b['building']}, ауд. {b['room_number']} · "
                                  f"{st:%d.%m.%Y}, {b['start_dt'][11:]}–{b['end_dt'][11:]}",
                  style="Muted.TLabel").pack(anchor="w", pady=(2, 10))

        bar = ttk.Frame(self.body, style="Toolbar.TFrame", padding=8)
        bar.pack(fill="x")
        self.seg_data = ttk.Button(bar, text="📝 Данные заявки", command=lambda: self.show_page("data"))
        self.seg_data.pack(side="left")
        n_msg = sum(1 for h in self.hist if h["kind"] == "message")
        self.seg_hist = ttk.Button(bar, text=f"🕘 История статусов и обращения ({len(self.hist)})",
                                   command=lambda: self.show_page("history"))
        tip(self.seg_hist, f"Все действия с заявкой и уведомления заявителю ({n_msg}).")
        self.seg_hist.pack(side="left", padx=(4, 0))
        self._action_buttons(bar)

        self.content = ttk.Frame(self.body)
        self.content.pack(fill="both", expand=True, pady=(10, 0))
        self.show_page(self.page)

    def _action_buttons(self, bar) -> None:
        status = self.b["status"]
        if self.is_admin:
            for key in CARD_ACTIONS.get(status, ()):
                act = ACTIONS[key]
                ttk.Button(bar, text=act.button, style=act.style,
                           command=functools.partial(self.do, key)).pack(side="right", padx=(6, 0))
            if status in (Status.PENDING.value, Status.APPROVED.value):
                tip(ttk.Button(bar, text="✎ Перенести…", command=self.edit),
                    "Другая аудитория, дата или время; причину получит автор.").pack(side="right", padx=(6, 0))
            if status not in CARD_ACTIONS:
                ttk.Button(bar, text="Удалить", style="Danger.TButton",
                           command=lambda: self.do("delete")).pack(side="right")
            return
        if status in (Status.DRAFT.value, Status.RETURNED.value):
            ttk.Button(bar, text="Исправить…", style="Back.TButton", command=self.fix).pack(side="right", padx=(6, 0))
        if status in CARD_ACTIONS:
            ttk.Button(bar, text="Отменить", style="Stop.TButton", command=self.author_cancel).pack(side="right")

    def show_page(self, page: str) -> None:
        self.page = page
        self.seg_data.configure(style="SegActive.TButton" if page == "data" else "Seg.TButton")
        self.seg_hist.configure(style="SegActive.TButton" if page == "history" else "Seg.TButton")
        for w in self.content.winfo_children():
            w.destroy()
        area = ScrollArea(self.content)
        area.pack(fill="both", expand=True)
        (self._data_page if page == "data" else self._history_page)(area.inner)

    def _data_page(self, parent) -> None:
        b, cfg = self.b, self.core.cfg
        st, en = parse_dt(b["start_dt"]), parse_dt(b["end_dt"])
        room = self.core.catalog.room(b["room_id"])
        bld = next((r for r in self.core.catalog.building_rows() if r["code"] == room.building), None)
        parent.columnconfigure(0, weight=1, uniform="col")
        parent.columnconfigure(1, weight=1, uniform="col")
        left, right = ttk.Frame(parent), ttk.Frame(parent)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        right.grid(row=0, column=1, sticky="nsew", padx=(6, 0))

        series = ""
        if b["series_id"]:
            items = self.core.bookings.series_items(b["series_id"])
            pos = next((n for n, x in enumerate(items, 1) if x["id"] == b["id"]), 0)
            series = f"{Recurrence(b['recurrence']).title}: {pos}-я дата из {len(items)}"
        mins = int((en - st).total_seconds() // 60)
        section(left, "Мероприятие", [
            ("Вид мероприятия", b["event_type"] or "—"),
            ("Число участников", f"{b['participants']} (в аудитории {b['capacity']} мест)"),
            ("Комментарий заявителя", b["comment"] or "—"),
        ])[0].pack(fill="x", pady=(0, 12))
        section(left, "Дата и время", [
            ("Дата", f"{st:%d.%m.%Y}, {WEEKDAYS[st.weekday()]} · {cfg.study_week(st.date())}-я неделя, "
                     f"{cfg.week_kind(st.date())}"),
            ("Время", f"{b['start_dt'][11:]}–{b['end_dt'][11:]} ({mins // 60} ч {mins % 60:02d} мин)"),
            ("Подготовка", f"аудитория занята с {b['occ_start'][11:]} (+{cfg.prep_minutes} мин на подготовку)"
             if b["prep"] else ""),
            ("Регулярность", series),
        ])[0].pack(fill="x", pady=(0, 12))
        middle = f" {b['middle_name']}" if b["middle_name"] else ""
        section(left, "Заявитель", [
            ("ФИО", f"{b['last_name']} {b['first_name']}{middle}"),
            ("Роль", Role(b["user_role"]).title),
            ("Логин", b["login"]),
            ("Активных заявок и броней", self.core.bookings.active_count(b["user_id"])),
        ])[0].pack(fill="x")

        if self.is_admin and b["status"] == Status.PENDING.value:
            self._check_block(right)
        section(right, "Аудитория", [
            ("Корпус", (f"{bld['name']} ({room.building})" + (f", {bld['address']}" if bld["address"] else ""))
             if bld else room.building),
            ("Аудитория", f"{room.number}, {room.floor} этаж · {room.type_name or 'вид не указан'}"),
            ("Вместимость", f"{room.capacity} мест"),
            ("Оборудование", ", ".join(room.equipment) or "нет сведений"),
            ("Подразделение", room.department or "—"),
            ("Бронирование", "по согласованию с подразделением" if room.requires_approval else "свободное"),
        ], link=("Открыть карточку аудитории ↗", self.open_room))[0].pack(fill="x", pady=(0, 12))
        eq = self.core.equipment.by_booking([b["id"]]).get(b["id"])
        if eq is not None:
            card, body = section(right, "Оборудование по заявке", [
                ("Что нужно", equipment_text(eq)),
                ("Комментарий", eq["comment"]),
                ("Статус", EqStatus(eq["status"]).title),
                ("Ответ", eq["answer"]),
            ])
            if self.is_admin and eq["status"] == EqStatus.PENDING.value:
                row = ttk.Frame(body)
                row.pack(anchor="w", pady=(10, 0))
                for key, text in (("eq_reject", "Отказать в оборудовании"), ("eq_approve", "Одобрить оборудование")):
                    ttk.Button(row, text=text, style=EQ_ACTIONS[key].style,
                               command=functools.partial(self.do_eq, key, eq["id"])).pack(side="left", padx=(0, 6))
            card.pack(fill="x", pady=(0, 12))
        if b["reject_reason"]:
            section(right, "Комментарий администратора", [("Последний ответ заявителю", b["reject_reason"])])[0].pack(
                fill="x")

    def _check_block(self, parent) -> None:
        problems = self.core.bookings.problems(self.bid)
        card, body = section(parent, "Проверка перед согласованием", [])
        if problems:
            tk.Label(body, text="✕ Согласовать сейчас нельзя:", background=C["surface"], foreground=C["danger"],
                     font=(FONT, 10, "bold")).pack(anchor="w")
            for p in problems:
                ttk.Label(body, text="• " + p, wraplength=400, justify="left").pack(anchor="w")
            ttk.Label(body, text="Верните заявку на доработку, чтобы автор выбрал другое время или аудиторию.",
                      style="Caption.TLabel", wraplength=400, justify="left").pack(anchor="w", pady=(4, 0))
        else:
            tk.Label(body, text="✓ Пересечений нет — заявку можно согласовать.", background=C["surface"],
                     foreground=C["success"], font=(FONT, 10, "bold")).pack(anchor="w")
        card.pack(fill="x", pady=(0, 12))

    def _history_page(self, parent) -> None:
        if not self.hist:
            ttk.Label(parent, text="Записей пока нет.", style="Empty.TLabel").pack(pady=30)
            return
        for h in reversed(self.hist):  # новые сверху
            row = ttk.Frame(parent, padding=(4, 6))
            row.pack(fill="x")
            color = C["go"] if h["kind"] == "message" else C["primary"]
            tk.Label(row, text="●", foreground=color, background=C["surface"], font=(FONT, 12)).pack(
                side="left", anchor="n", padx=(0, 10))
            box = ttk.Frame(row)
            box.pack(side="left", fill="x", expand=True)
            top = ttk.Frame(box)
            top.pack(fill="x")
            ttk.Label(top, text=h["title"].capitalize(), font=(FONT, 10, "bold")).pack(side="left")
            ttk.Label(top, text=f"{ru_date(h['ts'])} {h['ts'][11:16]} · {h['who']}", style="Caption.TLabel").pack(
                side="right")
            if h["text"]:
                ttk.Label(box, text=h["text"], wraplength=820, justify="left").pack(anchor="w", pady=(2, 0))
            ttk.Separator(parent, orient="horizontal").pack(fill="x", padx=(28, 0))

    # --- действия --------------------------------------------------------------------
    def _changed(self) -> None:
        if self.on_change:
            self.on_change()
        self.build()

    @safe
    def do(self, key: str):
        if change_status(self, self.core, self.user, key, [self.bid]):
            if key == "delete":
                if self.on_change:
                    self.on_change()
                self.destroy()
                return
            self._changed()

    @safe
    def do_eq(self, key: str, req_id: int):
        if change_eq_status(self, self.core, self.user, key, [req_id]):
            self._changed()

    @safe
    def edit(self):
        if EditBookingDialog(self, self.core, self.user, self.b).show():
            self._changed()

    @safe
    def open_room(self):
        st = parse_dt(self.b["start_dt"])
        RoomCard(self, self.core, self.user, self.core.catalog.room(self.b["room_id"]), st.date(),
                 self.b["start_dt"][11:], self.b["end_dt"][11:], self.b["participants"]).show()

    @safe
    def fix(self):
        from .booking_dialog import BookingDialog
        if BookingDialog(self, self.core, self.user, draft=self.b).show():
            self._changed()

    @safe
    def author_cancel(self):
        if messagebox.askyesno("Отмена", f"Отменить заявку № {self.bid}?", parent=self):
            self.core.bookings.cancel(self.user, self.bid)
            self._changed()


class EditBookingDialog(Dialog):
    """Перенос брони администратором: корпус → аудитория, дата, время и обязательная причина."""

    def __init__(self, master, core, user, b):
        super().__init__(master, f"Изменение брони №{b['id']}")
        self.core, self.user, self.b = core, user, b
        self.rooms = core.catalog.rooms()
        st, en = parse_dt(b["start_dt"]), parse_dt(b["end_dt"])
        body = self.body
        ttk.Label(body, text=f"Автор: {b['last_name']} {b['first_name']} · статус: "
                             f"{STATUS_TITLES[Status(b['status'])]} · участников: {b['participants']}",
                  style="Muted.TLabel").grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 8))
        ttk.Label(body, text="Корпус").grid(row=1, column=0, sticky="w", **PAD)
        self.building_var = tk.StringVar(value=b["building"])
        bcb = ttk.Combobox(body, textvariable=self.building_var, values=core.catalog.buildings(),
                           state="readonly", width=10)
        bcb.grid(row=1, column=1, sticky="w", **PAD)
        bcb.bind("<<ComboboxSelected>>", lambda _e: self._fill_rooms())
        ttk.Label(body, text="Аудитория").grid(row=2, column=0, sticky="w", **PAD)
        self.room_var = tk.StringVar()
        self.room_cb = ttk.Combobox(body, textvariable=self.room_var, state="readonly", width=40)
        self.room_cb.grid(row=2, column=1, columnspan=3, sticky="w", **PAD)
        self._fill_rooms()
        current = next(r for r in self.rooms if r.id == b["room_id"])
        self.room_var.set(self._title(current))
        ttk.Label(body, text="Дата").grid(row=3, column=0, sticky="w", **PAD)
        self.date = DateEntry(body, st.date())
        self.date.grid(row=3, column=1, sticky="w", **PAD)
        times = time_values(core.cfg)
        ttk.Label(body, text="Время").grid(row=4, column=0, sticky="w", **PAD)
        self.s_var = tk.StringVar(value=st.strftime("%H:%M"))
        self.e_var = tk.StringVar(value=en.strftime("%H:%M"))
        ttk.Combobox(body, textvariable=self.s_var, values=times, width=7).grid(row=4, column=1, sticky="w", **PAD)
        ttk.Combobox(body, textvariable=self.e_var, values=times, width=7).grid(row=4, column=2, sticky="w", **PAD)
        ttk.Label(body, text="Причина изменения*").grid(row=5, column=0, sticky="nw", **PAD)
        self.reason = tk.Text(body, width=46, height=3, wrap="word")
        self.reason.grid(row=5, column=1, columnspan=3, sticky="ew", **PAD)
        ttk.Label(body, text="Причину получит автор брони в уведомлении.", style="Muted.TLabel").grid(
            row=6, column=1, columnspan=3, sticky="w")
        bar = ttk.Frame(body)
        bar.grid(row=7, column=0, columnspan=4, sticky="e", pady=(10, 0))
        ttk.Button(bar, text="Сохранить", style="Accent.TButton", command=self.ok).pack(side="right", **PAD)
        ttk.Button(bar, text="Отмена", command=self.destroy).pack(side="right", **PAD)

    @staticmethod
    def _title(r) -> str:
        return f"ауд. {r.number} — {r.type_name or 'без типа'}, {r.capacity} мест"

    def _fill_rooms(self):
        self.by_title = {self._title(r): r for r in self.rooms if r.building == self.building_var.get()}
        self.room_cb.configure(values=list(self.by_title))
        if self.room_var.get() not in self.by_title:
            self.room_var.set("")

    @safe
    def ok(self):
        room = self.by_title.get(self.room_var.get())
        if room is None:
            raise ValidationError("Выберите корпус и аудиторию.")
        self.core.bookings.admin_edit(self.user, self.b["id"], room.id, self.date.get_date(),
                                      self.s_var.get(), self.e_var.get(), self.reason.get("1.0", "end-1c"))
        self.result = True
        self.destroy()


class EquipmentRequestsTab(ttk.Frame):
    """Заявки на оборудование: флажки, «Сменить статусы», карточка заявки на бронь по двойному щелчку."""

    def __init__(self, master, app):
        super().__init__(master, padding=6)
        self.app, self.core, self.user = app, app.core, app.user
        f = ttk.LabelFrame(self, text="Фильтры", padding=4)
        f.pack(fill="x")
        ttk.Label(f, text="Статус").pack(side="left")
        self.status_var = tk.StringVar(value=EqStatus.PENDING.title)
        cb = ttk.Combobox(f, textvariable=self.status_var, state="readonly", width=22,
                          values=["все"] + [s.title for s in EqStatus])
        cb.pack(side="left", **PAD)
        cb.bind("<<ComboboxSelected>>", lambda _e: self.refresh())
        ttk.Button(f, text="Применить", style="Accent.TButton", command=self.refresh).pack(side="left", **PAD)

        bar = ttk.Frame(self, style="Toolbar.TFrame", padding=(6, 4))
        bar.pack(fill="x", pady=(8, 0))
        tip(ttk.Button(bar, text="📄 Открыть заявку", style="Tool.TButton", command=self.open_card),
            "Карточка заявки на бронь: аудитория, время, нужное оборудование и кнопки решения. "
            "То же — двойной щелчок по строке или Enter.").pack(side="left")
        self.change_btn = ttk.Button(bar, text="⇄ Сменить статусы", style="Tool.TButton", command=self.status_menu)
        tip(self.change_btn, "Одобрить или отклонить все заявки на оборудование, отмеченные флажками.").pack(
            side="left")
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=10, pady=2)
        self.info_label = ttk.Label(bar, text="", font=(FONT, 10, "bold"))
        self.info_label.pack(side="left")
        ttk.Label(bar, text="☐ в первой колонке — выбрать заявку, ☐ в заголовке — все",
                  style="Caption.TLabel").pack(side="right", padx=6)
        self.menu = tk.Menu(self, tearoff=0)
        self.menu.add_command(label="Одобрить…", command=functools.partial(self.change, "eq_approve"))
        self.menu.add_command(label="Отказать…", command=functools.partial(self.change, "eq_reject"))

        cols = ["Заявка №", "Дата", "Время", "Аудитория", "Автор", "Оборудование", "Комментарий", "Статус", "Ответ"]
        self.table = Table(self, cols, [75, 85, 95, 110, 120, 240, 220, 150, 220], filter_box=True, check=True,
                           empty_text="Заявок на оборудование с выбранным статусом нет.")
        self.table.pack(fill="both", expand=True, pady=(4, 0))
        self.table.bind_double(self.open_card)
        self.table.tree.bind("<Return>", lambda _e: self.open_card())
        self.table.on_select(self._selected_changed)

    def refresh(self):
        st = next((s.value for s in EqStatus if s.title == self.status_var.get()), "")
        rows = self.core.equipment.list(st)
        self.booking_of = {str(r["id"]): r["booking_id"] for r in rows}
        tags = {"pending": ("warn",), "approved": ("good",), "rejected": ("bad",), "cancelled": ("muted",)}
        self.table.set_rows((r["id"], [r["booking_id"], ru_date(r["start_dt"]),
                                       f"{r['start_dt'][11:]}–{r['end_dt'][11:]}",
                                       f"{r['building']}, {r['room_number']}",
                                       f"{r['last_name']} {r['first_name'][:1]}.", r["items"], r["comment"],
                                       EqStatus(r["status"]).title, r["answer"]], tags.get(r["status"], ()))
                            for r in rows)
        self.info_label.configure(text=f"Заявок: {len(rows)}")

    def _selected_changed(self, n: int) -> None:
        self.change_btn.configure(text=f"⇄ Сменить статусы  {n}" if n else "⇄ Сменить статусы")

    def _ids(self):
        ids = self.table.selected_ids()
        if not ids:
            raise ValidationError("Отметьте заявки флажками в первой колонке (или выделите строки).")
        return [int(i) for i in ids]

    @safe
    def status_menu(self):
        self._ids()
        x = self.change_btn.winfo_rootx()
        y = self.change_btn.winfo_rooty() + self.change_btn.winfo_height()
        try:
            self.menu.tk_popup(x, y)
        finally:
            self.menu.grab_release()

    @safe
    def change(self, key: str):
        if change_eq_status(self, self.core, self.user, key, self._ids()):
            self.app.refresh_all()

    def approve(self):
        self.change("eq_approve")

    def reject(self):
        self.change("eq_reject")

    @safe
    def open_card(self):
        booking_id = self.booking_of[str(self._ids()[0])]
        RequestCard(self, self.core, self.user, booking_id, on_change=self.app.refresh_all).show()

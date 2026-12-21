"""Вкладки администратора (п. 4.1.1.4 ТЗ)."""
from __future__ import annotations

import tkinter as tk
from datetime import date, datetime, timedelta
from tkinter import filedialog, messagebox, ttk

from ..domain import Interval, Role, Status, ValidationError, parse_dt, ru_date
from ..services.catalog import SIMPLE_TABLES
from ..services.reports import GROUPINGS
from .requests import EditBookingDialog, EquipmentRequestsTab, RequestsTab, ask_export_path
from .theme import button_style
from .widgets import PAD, BackgroundTask, DateEntry, Dialog, Table, ask_text, safe, time_values, tip

__all__ = ["RequestsTab", "EditBookingDialog", "EquipmentRequestsTab"]


# ---------------------------------------------------------------- справочники
class RoomDialog(Dialog):
    def __init__(self, master, core, user, room=None):
        super().__init__(master, "Аудитория")
        self.core, self.user, self.room = core, user, room
        self.types = core.catalog.items("room_types")
        self.equipment = core.catalog.items("equipment")
        b = self.body
        self.vars = {
            "building": tk.StringVar(value=room.building if room else ""),
            "floor": tk.StringVar(value=str(room.floor) if room else "1"),
            "number": tk.StringVar(value=room.number if room else ""),
            "capacity": tk.StringVar(value=str(room.capacity) if room else "30"),
        }
        for i, (label, key) in enumerate((("Корпус*", "building"), ("Этаж* (−1…20)", "floor"),
                                          ("Номер*", "number"), ("Вместимость* (1…500)", "capacity"))):
            ttk.Label(b, text=label).grid(row=i, column=0, sticky="w", **PAD)
            if key == "building":
                tip(ttk.Combobox(b, textvariable=self.vars[key], values=core.catalog.buildings(), state="readonly",
                                 width=22), "Корпус выбирается из справочника «Корпуса».").grid(
                    row=i, column=1, sticky="w", **PAD)
            else:
                ttk.Entry(b, textvariable=self.vars[key], width=24).grid(row=i, column=1, sticky="w", **PAD)
        ttk.Label(b, text="Тип").grid(row=4, column=0, sticky="w", **PAD)
        self.type_var = tk.StringVar(value=room.type_name if room else "")
        ttk.Combobox(b, textvariable=self.type_var, values=[""] + [t["name"] for t in self.types],
                     state="readonly", width=22).grid(row=4, column=1, sticky="w", **PAD)
        self.accessible = tk.BooleanVar(value=room.accessible if room else False)
        ttk.Checkbutton(b, text="Доступна для маломобильных групп", variable=self.accessible).grid(
            row=5, column=0, columnspan=2, sticky="w", **PAD)
        self.approval = tk.BooleanVar(value=room.requires_approval if room else False)
        tip(ttk.Checkbutton(b, text="Бронирование по согласованию с подразделением", variable=self.approval),
            "Любая бронь этой аудитории (в том числе преподавателя) сначала попадает на согласование "
            "администратору.").grid(row=6, column=0, columnspan=2, sticky="w", **PAD)
        ttk.Label(b, text="Подразделение").grid(row=7, column=0, sticky="w", **PAD)
        self.dep_var = tk.StringVar(value=room.department if room else "")
        tip(ttk.Entry(b, textvariable=self.dep_var, width=40),
            "Подразделение, за которым закреплена аудитория (например, «Учебное управление» или кафедра).").grid(
            row=7, column=1, sticky="w", **PAD)
        if room is None:
            ttk.Label(b, text="Если корпус не выбран, он определяется по букве в номере (305т → Т, 417ю → ГУК).",
                      style="Muted.TLabel", wraplength=520).grid(row=8, column=0, columnspan=4, sticky="w", **PAD)
        ttk.Label(b, text="Оборудование").grid(row=0, column=2, sticky="nw", **PAD)
        self.eq = tk.Listbox(b, selectmode="multiple", height=9, exportselection=False, width=28)
        self.eq.grid(row=0, column=3, rowspan=8, sticky="n", **PAD)
        have = set(room.equipment) if room else set()
        for i, e in enumerate(self.equipment):
            self.eq.insert("end", e["name"])
            if e["name"] in have:
                self.eq.selection_set(i)
        bar = ttk.Frame(b)
        bar.grid(row=9, column=0, columnspan=4, sticky="e", pady=6)
        ttk.Button(bar, text="Сохранить", style="Accent.TButton", command=self.ok).pack(side="right", **PAD)
        ttk.Button(bar, text="Отмена", command=self.destroy).pack(side="right", **PAD)

    @safe
    def ok(self):
        type_id = next((t["id"] for t in self.types if t["name"] == self.type_var.get()), None)
        v = {k: var.get() for k, var in self.vars.items()}
        if not v["building"].strip():
            v["building"] = self.core.catalog.guess_building(v["number"])
            self.vars["building"].set(v["building"])
        self.result = self.core.catalog.save_room(
            self.user, self.room.id if self.room else None, v["building"], v["floor"], v["number"], type_id,
            v["capacity"], self.accessible.get(), self.dep_var.get(),
            [self.equipment[i]["id"] for i in self.eq.curselection()], self.approval.get())
        self.destroy()


class SimpleCatalog(ttk.Frame):
    def __init__(self, master, app, table: str):
        super().__init__(master, padding=6)
        self.app, self.core, self.user, self.table_name = app, app.core, app.user, table
        bar = ttk.Frame(self)
        bar.pack(fill="x")
        for text, cmd in (("Добавить", self.add), ("Переименовать", self.rename), ("Удалить", self.delete)):
            ttk.Button(bar, text=text, command=cmd, style=button_style(text)).pack(side="left", **PAD)
        self.table = Table(self, ["Название"], [400], selectmode="browse")
        self.table.pack(fill="both", expand=True, pady=4)
        self.table.bind_double(self.rename)
        self.refresh()

    def refresh(self):
        self.table.set_rows((r["id"], [r["name"]]) for r in self.core.catalog.items(self.table_name))

    @safe
    def add(self):
        name = ask_text(self, "Добавление", f"Название ({SIMPLE_TABLES[self.table_name]}):", 100)
        if name:
            self.core.catalog.add_item(self.user, self.table_name, name)
            self.app.refresh_all()

    @safe
    def rename(self):
        iid = int(self.table.selected_id())
        old = self.table.tree.item(str(iid))["values"][0]
        name = ask_text(self, "Переименование", "Новое название:", 100, str(old))
        if name:
            self.core.catalog.rename_item(self.user, self.table_name, iid, name)
            self.app.refresh_all()

    @safe
    def delete(self):
        iid = int(self.table.selected_id())
        if messagebox.askyesno("Удаление", "Удалить выбранную запись? Ссылки на неё в аудиториях и бронях "
                                           "будут очищены.", parent=self):
            self.core.catalog.delete_item(self.user, self.table_name, iid)
            self.app.refresh_all()


class RoomsCatalog(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master, padding=6)
        self.app, self.core, self.user = app, app.core, app.user
        bar = ttk.Frame(self)
        bar.pack(fill="x")
        for text, cmd in (("Добавить", self.add), ("Изменить", self.edit), ("Удалить", self.delete)):
            ttk.Button(bar, text=text, command=cmd, style=button_style(text)).pack(side="left", **PAD)
        cols = ["Корпус", "Номер", "Этаж", "Тип", "Мест", "Оборудование", "МГН", "Бронирование", "Подразделение"]
        self.table = Table(self, cols, [60, 80, 50, 140, 50, 280, 50, 120, 300], selectmode="browse",
                           filter_box=True)
        self.table.pack(fill="both", expand=True, pady=4)
        self.table.bind_double(self.edit)
        self.refresh()

    def refresh(self):
        self.rooms = {r.id: r for r in self.core.catalog.rooms()}
        yn = lambda f: "да" if f else "—"  # noqa: E731
        self.table.set_rows((r.id, [r.building, r.number, r.floor, r.type_name, r.capacity, ", ".join(r.equipment),
                                    yn(r.accessible), "по согласованию" if r.requires_approval else "свободное",
                                    r.department]) for r in self.rooms.values())

    @safe
    def add(self):
        if RoomDialog(self, self.core, self.user).show():
            self.app.refresh_all()

    @safe
    def edit(self):
        room = self.rooms[int(self.table.selected_id("аудиторию"))]
        if RoomDialog(self, self.core, self.user, room).show():
            self.app.refresh_all()

    @safe
    def delete(self):
        room = self.rooms[int(self.table.selected_id("аудиторию"))]
        if messagebox.askyesno("Удаление", f"Удалить аудиторию {room.title}?", parent=self):
            self.core.catalog.delete_room(self.user, room.id)
            self.app.refresh_all()


class BuildingDialog(Dialog):
    def __init__(self, master, core, user, row=None):
        super().__init__(master, "Корпус")
        self.core, self.user, self.row = core, user, row
        self.vars = {k: tk.StringVar(value=row[k] if row else "") for k in ("code", "name", "address")}
        for i, (label, key, width) in enumerate((("Код* (ГЗ, УЛК…)", "code", 12), ("Название*", "name", 44),
                                                 ("Адрес", "address", 44))):
            ttk.Label(self.body, text=label).grid(row=i, column=0, sticky="w", **PAD)
            ttk.Entry(self.body, textvariable=self.vars[key], width=width).grid(row=i, column=1, sticky="w", **PAD)
        if row:
            ttk.Label(self.body, text="При смене кода он изменится и у всех аудиторий корпуса.",
                      style="Muted.TLabel").grid(row=3, column=0, columnspan=2, sticky="w", **PAD)
        bar = ttk.Frame(self.body)
        bar.grid(row=4, column=0, columnspan=2, sticky="e", pady=6)
        ttk.Button(bar, text="Сохранить", style="Accent.TButton", command=self.ok).pack(side="right", **PAD)
        ttk.Button(bar, text="Отмена", command=self.destroy).pack(side="right", **PAD)

    @safe
    def ok(self):
        v = {k: var.get() for k, var in self.vars.items()}
        self.result = self.core.catalog.save_building(self.user, self.row["id"] if self.row else None,
                                                      v["code"], v["name"], v["address"])
        self.destroy()


class BuildingsCatalog(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master, padding=6)
        self.app, self.core, self.user = app, app.core, app.user
        bar = ttk.Frame(self)
        bar.pack(fill="x")
        for text, cmd in (("Добавить", self.add), ("Изменить", self.edit), ("Удалить", self.delete)):
            ttk.Button(bar, text=text, command=cmd, style=button_style(text)).pack(side="left", **PAD)
        self.table = Table(self, ["Код", "Название", "Адрес", "Аудиторий"], [80, 300, 300, 90], selectmode="browse")
        self.table.pack(fill="both", expand=True, pady=4)
        self.table.bind_double(self.edit)
        self.refresh()

    def refresh(self):
        self.rows = {r["id"]: r for r in self.core.catalog.building_rows()}
        self.table.set_rows((r["id"], [r["code"], r["name"], r["address"], r["rooms"]]) for r in self.rows.values())

    @safe
    def add(self):
        if BuildingDialog(self, self.core, self.user).show():
            self.app.refresh_all()

    @safe
    def edit(self):
        row = self.rows[int(self.table.selected_id("корпус"))]
        if BuildingDialog(self, self.core, self.user, row).show():
            self.app.refresh_all()

    @safe
    def delete(self):
        row = self.rows[int(self.table.selected_id("корпус"))]
        if messagebox.askyesno("Удаление", f"Удалить корпус {row['code']}?", parent=self):
            self.core.catalog.delete_building(self.user, row["id"])
            self.app.refresh_all()


class CatalogTab(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master)
        nb = ttk.Notebook(self)
        nb.pack(fill="both", expand=True)
        self.parts: list = [RoomsCatalog(nb, app), BuildingsCatalog(nb, app)]
        nb.add(self.parts[0], text="Аудитории")
        nb.add(self.parts[1], text="Корпуса")
        for table, title in (("room_types", "Типы аудиторий"), ("equipment", "Оборудование"),
                             ("event_types", "Типы мероприятий")):
            part = SimpleCatalog(nb, app, table)
            nb.add(part, text=title)
            self.parts.append(part)

    def reload_refs(self):
        for p in self.parts:
            p.refresh()


# ------------------------------------------------------------------ блокировки
class BlocksTab(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master, padding=6)
        self.app, self.core, self.user = app, app.core, app.user
        f = ttk.LabelFrame(self, text="Новая блокировка", padding=6)
        f.pack(fill="x")
        ttk.Label(f, text="Корпус").grid(row=0, column=0, sticky="w", **PAD)
        self.building_var = tk.StringVar()
        self.building_cb = ttk.Combobox(f, textvariable=self.building_var, state="readonly", width=10)
        self.building_cb.grid(row=0, column=1, sticky="w", **PAD)
        self.building_cb.bind("<<ComboboxSelected>>", lambda _e: self._fill_rooms())
        ttk.Label(f, text="Аудитория").grid(row=0, column=2, sticky="e", **PAD)
        self.room_var = tk.StringVar()
        self.room_cb = ttk.Combobox(f, textvariable=self.room_var, state="readonly", width=24)
        self.room_cb.grid(row=0, column=3, columnspan=3, sticky="w", **PAD)
        times = time_values(self.core.cfg)
        ttk.Label(f, text="С").grid(row=1, column=0, sticky="w", **PAD)
        self.d1 = DateEntry(f, date.today())
        self.d1.grid(row=1, column=1, **PAD)
        self.t1 = tk.StringVar(value=self.core.cfg.work_start)
        ttk.Combobox(f, textvariable=self.t1, values=times, width=7).grid(row=1, column=2, **PAD)
        ttk.Label(f, text="по").grid(row=1, column=3, **PAD)
        self.d2 = DateEntry(f, date.today() + timedelta(days=7))
        self.d2.grid(row=1, column=4, **PAD)
        self.t2 = tk.StringVar(value=self.core.cfg.work_end)
        ttk.Combobox(f, textvariable=self.t2, values=times, width=7).grid(row=1, column=5, **PAD)
        ttk.Label(f, text="Причина").grid(row=2, column=0, sticky="w", **PAD)
        self.reason = tk.StringVar()
        ttk.Entry(f, textvariable=self.reason, width=60).grid(row=2, column=1, columnspan=5, sticky="w", **PAD)
        ttk.Button(f, text="Установить блокировку", style="Accent.TButton", command=self.add).grid(
            row=3, column=1, sticky="w", **PAD)
        bar = ttk.Frame(self)
        bar.pack(fill="x", pady=4)
        ttk.Button(bar, text="Снять выбранную блокировку", style="Danger.TButton", command=self.delete).pack(
            side="left", **PAD)
        self.show_all = tk.BooleanVar(value=False)
        ttk.Checkbutton(bar, text="Показывать прошедшие", variable=self.show_all, command=self.refresh).pack(
            side="left", **PAD)
        self.table = Table(self, ["Корпус", "Аудитория", "Начало", "Окончание", "Причина"], [80, 90, 130, 130, 400])
        self.table.pack(fill="both", expand=True)
        self.reload_refs()

    def reload_refs(self):
        self.rooms = self.core.catalog.rooms()
        buildings = self.core.catalog.buildings()
        self.building_cb.configure(values=buildings)
        if buildings and self.building_var.get() not in buildings:
            self.building_var.set(buildings[0])
        self._fill_rooms()
        self.refresh()

    def _fill_rooms(self):
        """Список аудиторий выбранного корпуса (в справочнике их сотни — выбор в два шага)."""
        self.by_title = {f"{r.number} ({r.type_name}, {r.capacity} мест)": r for r in self.rooms
                         if r.building == self.building_var.get()}
        self.titles = list(self.by_title)
        self.room_cb.configure(values=self.titles)
        if self.room_var.get() not in self.titles:
            self.room_var.set("")

    def refresh(self):
        rows = self.core.catalog.blocks(only_actual=not self.show_all.get())
        self.table.set_rows((r["id"], [r["building"], r["number"], ru_date(r["start_dt"]) + r["start_dt"][10:],
                                       ru_date(r["end_dt"]) + r["end_dt"][10:], r["reason"]]) for r in rows)

    @safe
    def add(self):
        if self.room_var.get() not in self.by_title:
            raise ValidationError("Выберите корпус и аудиторию.")
        room = self.by_title[self.room_var.get()]
        start = datetime.combine(self.d1.get_date(), datetime.strptime(self.t1.get(), "%H:%M").time())
        end = datetime.combine(self.d2.get_date(), datetime.strptime(self.t2.get(), "%H:%M").time())
        self.core.catalog.add_block(self.user, room.id, start, end, self.reason.get())
        self.reason.set("")
        block = Interval(start, end)
        hit = [b["id"] for b in self.core.bookings.all_bookings(start.date(), end.date(), Status.APPROVED.value)
               if b["room_id"] == room.id and block.overlaps(Interval(parse_dt(b["occ_start"]), parse_dt(b["end_dt"])))]
        self.app.refresh_all()
        if hit:
            messagebox.showwarning("Блокировка", "Блокировка установлена. С ней пересекаются подтверждённые брони: "
                                   + ", ".join(f"№{i}" for i in hit) + ".\nОтредактируйте или отмените их на "
                                   "вкладке «Заявки и брони».", parent=self)

    @safe
    def delete(self):
        self.core.catalog.delete_block(self.user, int(self.table.selected_id("блокировку")))
        self.app.refresh_all()


# ------------------------------------------------------------------ расписание
class ScheduleTab(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master, padding=8)
        self.app, self.core, self.user = app, app.core, app.user
        ttk.Label(self, text="Импорт основного расписания занятий из CSV-файла. Формат: UTF-8 или Windows-1251, "
                             "разделитель «;», заголовок:\nдата;время начала;время окончания;корпус;номер аудитории;"
                             "дисциплина;преподаватель", justify="left").pack(anchor="w")
        bar = ttk.Frame(self)
        bar.pack(fill="x", pady=6)
        ttk.Button(bar, text="Импортировать CSV…", style="Accent.TButton", command=self.do_import).pack(
            side="left", **PAD)
        ttk.Button(bar, text="Очистить расписание", style="Danger.TButton", command=self.clear).pack(side="left", **PAD)
        self.count = ttk.Label(bar, text="")
        self.count.pack(side="left", padx=12)
        self.result = tk.Text(self, height=20, wrap="word")
        self.result.pack(fill="both", expand=True)
        self.refresh()

    def refresh(self):
        self.count.configure(text=f"Занятий в базе: {self.core.importer.count()}")

    @safe
    def do_import(self):
        path = filedialog.askopenfilename(parent=self, title="Файл расписания",
                                          filetypes=[("CSV", "*.csv"), ("Все файлы", "*.*")])
        if not path:
            return
        BackgroundTask(self, "Импорт расписания",
                       lambda progress: self.core.importer.run(self.user, path, progress), self.show_result)

    def show_result(self, res):
        lines = [f"Строк в файле: {res.total}", f"Принято: {res.accepted}", f"Отклонено: {res.rejected_count}"]
        if res.rejected:
            lines.append("\nОтклонённые строки:")
            lines += [f"  строка {n}: {reason}" for n, reason in res.rejected[:1000]]
            if len(res.rejected) > 1000:
                lines.append(f"  … и ещё {len(res.rejected) - 1000}")
        if res.conflicting_bookings:
            lines.append("\nПодтверждённые брони, пересекающиеся с загруженным расписанием (требуют решения): "
                         + ", ".join(f"№{i}" for i in res.conflicting_bookings))
        self.result.delete("1.0", "end")
        self.result.insert("1.0", "\n".join(lines))
        self.app.refresh_all()

    @safe
    def clear(self):
        if messagebox.askyesno("Расписание", "Удалить все загруженные занятия основного расписания?", parent=self):
            self.core.importer.clear(self.user)
            self.app.refresh_all()


# ---------------------------------------------------------------------- отчёты
class ReportsTab(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master, padding=6)
        self.app, self.core = app, app.core
        f = ttk.Frame(self)
        f.pack(fill="x")
        today = date.today()
        ttk.Label(f, text="Период с").pack(side="left")
        self.d1 = DateEntry(f, today.replace(day=1))
        self.d1.pack(side="left", **PAD)
        ttk.Label(f, text="по").pack(side="left")
        self.d2 = DateEntry(f, today + timedelta(days=30))
        self.d2.pack(side="left", **PAD)
        ttk.Label(f, text="Группировка").pack(side="left")
        self.group_var = tk.StringVar(value=GROUPINGS["room"])
        ttk.Combobox(f, textvariable=self.group_var, values=list(GROUPINGS.values()), state="readonly",
                     width=20).pack(side="left", **PAD)
        ttk.Button(f, text="Сформировать", style="Accent.TButton", command=self.build).pack(side="left", **PAD)
        ttk.Button(f, text="Экспорт…", command=self.export).pack(side="left", **PAD)
        self.info_label = ttk.Label(self, text="Загрузка = (часы по броням + часы по расписанию) / доступные часы "
                                               "(рабочее время × дни × аудитории).", style="Muted.TLabel",
                                    wraplength=1100)
        self.info_label.pack(anchor="w", pady=4)
        self.holder = ttk.Frame(self)
        self.holder.pack(fill="both", expand=True)
        self.df = None

    @safe
    def build(self):
        g = next(k for k, v in GROUPINGS.items() if v == self.group_var.get())
        d1, d2 = self.d1.get_date("Дата начала"), self.d2.get_date("Дата окончания")
        BackgroundTask(self, "Формирование отчёта",
                       lambda p: self.core.reports.load_report(d1, d2, g), self.show)

    def show(self, df):
        self.df = df
        for w in self.holder.winfo_children():
            w.destroy()
        table = Table(self.holder, list(df.columns), [180] + [130] * (len(df.columns) - 1), filter_box=True)
        table.pack(fill="both", expand=True)
        table.set_rows((i, [str(v) for v in row]) for i, row in enumerate(df.itertuples(index=False)))

    @safe
    def export(self):
        if self.df is None:
            raise ValidationError("Сначала сформируйте отчёт.")
        path = ask_export_path(self, f"загрузка_{date.today():%Y%m%d}.xlsx")
        if path:
            df = self.df
            BackgroundTask(self, "Экспорт", lambda p: self.core.reports.export(df, path, "Загрузка"),
                           lambda _: messagebox.showinfo("Экспорт", f"Отчёт сохранён:\n{path}", parent=self))


# ---------------------------------------------------------------- пользователи
class UserCreateDialog(Dialog):
    def __init__(self, master, core, admin):
        from .login import AccountForm
        super().__init__(master, "Новая учётная запись")
        self.core, self.admin = core, admin
        self.form = AccountForm(self.body, with_role=True, roles=list(Role))
        self.form.pack()
        bar = ttk.Frame(self.body)
        bar.pack(fill="x")
        ttk.Button(bar, text="Создать", style="Accent.TButton", command=self.ok).pack(side="right", **PAD)
        ttk.Button(bar, text="Отмена", command=self.destroy).pack(side="right", **PAD)

    @safe
    def ok(self):
        v = self.form.values()
        self.result = self.core.auth.create_by_admin(self.admin, v["login"], v["password"], v["last"], v["first"],
                                                     v["middle"], v["role"])
        self.destroy()


class UsersTab(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master, padding=6)
        self.app, self.core, self.user = app, app.core, app.user
        bar = ttk.Frame(self)
        bar.pack(fill="x")
        for text, cmd in (("Активировать", lambda: self.set_active(True)),
                          ("Деактивировать", lambda: self.set_active(False)),
                          ("Заблокировать", lambda: self.set_blocked(True)),
                          ("Разблокировать", lambda: self.set_blocked(False)),
                          ("Сменить роль…", self.change_role), ("Сбросить пароль…", self.reset_pwd),
                          ("Создать…", self.create)):
            ttk.Button(bar, text=text, command=cmd, style=button_style(text)).pack(side="left", **PAD)
        self.table = Table(self, ["Логин", "ФИО", "Роль", "Активна", "Заблокирована"], [140, 300, 130, 80, 110],
                           filter_box=True)
        self.table.pack(fill="both", expand=True, pady=4)
        self.refresh()

    def refresh(self):
        users = self.core.auth.list_users()
        self.table.set_rows((u.id, [u.login, u.full_name, u.role.title, "да" if u.is_active else "нет",
                                    "да" if u.is_blocked else "нет"],
                             ("warn",) if not u.is_active else (("bad",) if u.is_blocked else ())) for u in users)

    def _ids(self):
        ids = self.table.selected_ids()
        if not ids:
            raise ValidationError("Выберите пользователя.")
        return [int(i) for i in ids]

    @safe
    def set_active(self, active):
        for i in self._ids():
            self.core.auth.set_active(self.user, i, active)
        self.refresh()

    @safe
    def set_blocked(self, blocked):
        for i in self._ids():
            self.core.auth.set_blocked(self.user, i, blocked)
        self.refresh()

    @safe
    def change_role(self):
        uid = self._ids()[0]
        d = Dialog(self, "Смена роли")
        var = tk.StringVar(value=self.core.auth.get(uid).role.title)
        ttk.Combobox(d.body, textvariable=var, values=[r.title for r in Role], state="readonly").pack(**PAD)

        def ok():
            d.result = next(r for r in Role if r.title == var.get())
            d.destroy()
        ttk.Button(d.body, text="Применить", command=ok).pack(**PAD)
        role = d.show()
        if role:
            self.core.auth.set_role(self.user, uid, role)
            self.refresh()

    @safe
    def reset_pwd(self):
        uid = self._ids()[0]
        pwd = ask_text(self, "Сброс пароля", "Новый пароль (8–64 символа):", 64)
        if pwd:
            self.core.auth.reset_password(self.user, uid, pwd)
            messagebox.showinfo("Сброс пароля", "Пароль изменён.", parent=self)

    @safe
    def create(self):
        if UserCreateDialog(self, self.core, self.user).show():
            self.refresh()


# ---------------------------------------------------------------------- журнал
class AuditTab(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master, padding=6)
        self.core = app.core
        bar = ttk.Frame(self)
        bar.pack(fill="x")
        ttk.Button(bar, text="Обновить", command=self.refresh).pack(side="left", **PAD)
        ttk.Label(bar, text="Журнал доступен только для просмотра; показаны последние 2000 записей.",
                  style="Muted.TLabel").pack(side="left", **PAD)
        self.table = Table(self, ["Время", "Пользователь", "Объект", "№", "Действие", "Подробности"],
                           [140, 110, 90, 60, 220, 500], filter_box=True)
        self.table.pack(fill="both", expand=True, pady=4)
        self.refresh()

    def refresh(self):
        self.table.set_rows((r["id"], [r["ts"], r["user_login"], r["entity"], r["entity_id"] or "", r["action"],
                                       r["details"]]) for r in self.core.journal.entries())

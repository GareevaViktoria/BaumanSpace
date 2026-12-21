"""Главное окно: меню, вкладки по ролям, уведомления."""
from __future__ import annotations

import functools
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from ..demo import seed_demo, write_sample_schedule
from ..domain import Role, ru_date
from . import admin_tabs, theme, user_tabs
from .help_window import HelpWindow
from .theme import C
from .widgets import PAD, Dialog, safe

REFRESH_MS = 30_000


class ChangePasswordDialog(Dialog):
    def __init__(self, master, core, user):
        super().__init__(master, "Смена пароля")
        self.core, self.user = core, user
        self.vars = [tk.StringVar() for _ in range(3)]
        for i, label in enumerate(("Текущий пароль", "Новый пароль", "Повтор нового пароля")):
            ttk.Label(self.body, text=label).grid(row=i, column=0, sticky="w", **PAD)
            ttk.Entry(self.body, textvariable=self.vars[i], show="•", width=28).grid(row=i, column=1, **PAD)
        ttk.Button(self.body, text="Сменить", command=self.ok).grid(row=3, column=1, sticky="e", **PAD)

    @safe
    def ok(self):
        old, new, new2 = (v.get() for v in self.vars)
        if new != new2:
            from ..domain import ValidationError
            raise ValidationError("Новые пароли не совпадают.")
        self.core.auth.change_password(self.user, old, new)
        messagebox.showinfo("Смена пароля", "Пароль изменён.", parent=self)
        self.destroy()


class NotificationsWindow(Dialog):
    def __init__(self, master, core, user):
        super().__init__(master, "Уведомления")
        self.resizable(True, True)
        rows = core.journal.notifications(user.id)
        text = tk.Text(self.body, width=90, height=20, wrap="word")
        text.pack(fill="both", expand=True)
        text.tag_configure("new", font=("Segoe UI", 9, "bold"))
        for r in rows:
            text.insert("end", f"{ru_date(r['created_at'])} {r['created_at'][11:]}  {r['text']}\n",
                        "new" if not r["is_read"] else "")
        if not rows:
            text.insert("end", "Уведомлений нет.")
        text.configure(state="disabled")
        core.journal.mark_read(user.id)
        ttk.Button(self.body, text="Закрыть", command=self.destroy).pack(anchor="e", pady=4)


class MainFrame(ttk.Frame):
    """Главный экран: шапка, боковое меню разделов роли и область текущего раздела."""

    def __init__(self, master, app_window, core, user):
        super().__init__(master)
        self.window, self.core, self.user = app_window, core, user
        self.app = self  # разделы обращаются к app.core / app.user / app.refresh_all

        # --- шапка -------------------------------------------------------------------------
        header = ttk.Frame(self, style="Header.TFrame", padding=(18, 10))
        header.pack(fill="x")
        brand = ttk.Frame(header, style="Header.TFrame")
        brand.pack(side="left")
        ttk.Label(brand, text="BaumanSpace", style="Header.TLabel").pack(anchor="w")
        ttk.Label(brand, text="бронирование аудиторий МГТУ им. Н.Э. Баумана",
                  style="HeaderMuted.TLabel").pack(anchor="w")
        ttk.Button(header, text="Выйти", style="Header.TButton",
                   command=app_window.logout).pack(side="right", padx=(6, 0))
        ttk.Button(header, text="Справка", style="Header.TButton",
                   command=lambda: HelpWindow(self, user.role)).pack(side="right", padx=(6, 0))
        self.notif_btn = ttk.Button(header, text="Уведомления", style="Header.TButton",
                                    command=self.show_notifications)
        self.notif_btn.pack(side="right", padx=(6, 0))
        who = ttk.Frame(header, style="Header.TFrame")
        who.pack(side="right", padx=(0, 18))
        ttk.Label(who, text=user.full_name, style="HeaderUser.TLabel").pack(anchor="e")
        ttk.Label(who, text=user.role.title, style="HeaderMuted.TLabel").pack(anchor="e")
        today = core.clock().date()
        week = core.cfg.study_week(today)
        if week >= 1:
            ttk.Label(header, text=f"{today:%d.%m.%Y}  ·  {week} неделя, {core.cfg.week_kind(today)}",
                      style="Chip.TLabel").pack(side="right", padx=(0, 18))

        # --- боковое меню и область раздела -------------------------------------------------
        body = ttk.Frame(self)
        body.pack(fill="both", expand=True)
        side = ttk.Frame(body, style="Side.TFrame", padding=(0, 12), width=230)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        tk.Frame(body, width=1, background=C["border"]).pack(side="left", fill="y")
        self.content = ttk.Frame(body, padding=(20, 14, 20, 12))
        self.content.pack(side="left", fill="both", expand=True)

        self.tabs: list = []
        self.pages: list = []       # (рамка раздела, раздел, кнопка меню)
        group = None
        for grp, cls, title, subtitle in self._tab_spec():
            if grp != group:
                group = grp
                ttk.Label(side, text=grp.upper(), style="Side.TLabel").pack(anchor="w", padx=18, pady=(10, 4))
            page = ttk.Frame(self.content)
            ttk.Label(page, text=title, style="Title.TLabel").pack(anchor="w")
            ttk.Label(page, text=subtitle, style="Muted.TLabel").pack(anchor="w", pady=(0, 8))
            tab = cls(page, self)
            tab.pack(fill="both", expand=True)
            btn = ttk.Button(side, text=title, style="Nav.TButton",
                             command=functools.partial(self.show_page, len(self.pages)))
            btn.pack(fill="x", padx=8, pady=1)
            self.tabs.append(tab)
            self.pages.append((page, tab, btn))
        self.current = -1
        self.show_page(0)
        self.refresh_badge()
        self._bind_keys()
        self._timer = self.after(REFRESH_MS, self._tick)

    def _tab_spec(self):
        """Разделы роли: (группа меню, класс раздела, заголовок, пояснение)."""
        search_tab, mine_tab = user_tabs.SearchTab, user_tabs.MyBookingsTab
        cal_tab, load_tab = user_tabs.CalendarTab, user_tabs.LoadTab
        search = "Свободные аудитории по дате, времени, вместимости, виду, корпусу и оборудованию"
        cal = "Недельное расписание выбранной аудитории: занятия, брони, заявки, блокировки"
        load = "Занятость всех аудиторий корпуса на выбранный день"
        role = self.user.role
        if role == Role.STUDENT:
            return [("Бронирование", search_tab, "Поиск аудиторий", search),
                    ("Бронирование", mine_tab, "Мои заявки", "Статусы заявок, черновики, отмена, запрос оборудования"),
                    ("Расписание", cal_tab, "Занятость аудитории", cal)]
        if role == Role.TEACHER:
            return [("Бронирование", search_tab, "Поиск аудиторий", search),
                    ("Бронирование", mine_tab, "Мои брони", "Ваши брони, отмена, запрос оборудования"),
                    ("Расписание", cal_tab, "Занятость аудитории", cal),
                    ("Расписание", load_tab, "Загрузка корпуса", load)]
        return [("Бронирование", admin_tabs.RequestsTab, "Заявки и брони",
                 "Согласование заявок студентов, редактирование, отмена и удаление броней"),
                ("Бронирование", admin_tabs.EquipmentRequestsTab, "Оборудование по заявкам",
                 "Запросы на оборудование, которого нет в аудитории"),
                ("Бронирование", search_tab, "Поиск и бронирование", search),
                ("Расписание", cal_tab, "Занятость аудитории", cal),
                ("Расписание", load_tab, "Загрузка корпуса", load),
                ("Расписание", admin_tabs.ScheduleTab, "Расписание занятий", "Импорт основного расписания из CSV"),
                ("Данные", admin_tabs.CatalogTab, "Справочники",
                 "Корпуса, аудитории, оборудование, виды помещений и мероприятий"),
                ("Данные", admin_tabs.BlocksTab, "Блокировки", "Временное закрытие аудиторий (ремонт, работы)"),
                ("Данные", admin_tabs.UsersTab, "Пользователи", "Активация, блокировка, роли, сброс пароля"),
                ("Анализ", admin_tabs.ReportsTab, "Отчёты", "Загрузка аудиторий по периодам, корпусам и видам"),
                ("Анализ", admin_tabs.AuditTab, "Журнал изменений", "Кто, когда и что изменил (только просмотр)")]

    def _bind_keys(self) -> None:
        """Горячие клавиши: Ctrl+F — поиск, F5 — обновить раздел, Ctrl+1…9 — разделы меню."""
        top = self.winfo_toplevel()
        top.bind("<Control-f>", lambda _e: self.open_section(user_tabs.SearchTab))
        top.bind("<Control-F>", lambda _e: self.open_section(user_tabs.SearchTab))
        top.bind("<F5>", lambda _e: self.refresh_current())
        for n in range(1, min(len(self.pages), 9) + 1):
            top.bind(f"<Control-Key-{n}>", functools.partial(self._key_page, n - 1))

    def _key_page(self, index: int, _event=None):
        self.show_page(index)

    def refresh_current(self) -> None:
        tab = self.pages[self.current][1]
        if hasattr(tab, "reload_refs"):
            tab.reload_refs()
        elif hasattr(tab, "refresh"):
            tab.refresh()
        self.refresh_badge()

    def open_section(self, cls) -> None:
        """Перейти к разделу по его классу (например, к поиску из пустого списка заявок)."""
        for i, (_page, tab, _btn) in enumerate(self.pages):
            if isinstance(tab, cls):
                self.show_page(i)
                return

    def show_page(self, index: int) -> None:
        """Показать раздел и обновить его данные."""
        if index == self.current:
            return
        if self.current >= 0:
            page, _tab, btn = self.pages[self.current]
            page.pack_forget()
            btn.configure(style="Nav.TButton")
        page, tab, btn = self.pages[index]
        page.pack(fill="both", expand=True)
        btn.configure(style="NavActive.TButton")
        self.current = index
        if hasattr(tab, "refresh") and not isinstance(tab, (admin_tabs.ReportsTab, user_tabs.SearchTab)):
            tab.refresh()

    def _tick(self):
        try:
            self.core.bookings.complete_past()
            self.refresh_badge()
        finally:
            self._timer = self.after(REFRESH_MS, self._tick)

    def destroy(self):
        if getattr(self, "_timer", None):
            self.after_cancel(self._timer)
        top = self.winfo_toplevel()
        for seq in ["<Control-f>", "<Control-F>", "<F5>"] + [f"<Control-Key-{n}>" for n in range(1, 10)]:
            top.unbind(seq)
        super().destroy()

    def refresh_badge(self):
        n = self.core.journal.unread_count(self.user.id)
        self.notif_btn.configure(text=f"Уведомления  {n}" if n else "Уведомления")

    def refresh_all(self):
        """Обновить справочники и списки на всех вкладках после изменения данных."""
        for tab in self.tabs:
            if hasattr(tab, "reload_refs"):
                tab.reload_refs()
            elif hasattr(tab, "refresh"):
                tab.refresh()
        self.refresh_badge()

    def show_notifications(self):
        NotificationsWindow(self, self.core, self.user).show()
        self.refresh_badge()


class AppWindow:
    """Корневое окно приложения: переключает экран входа и главный экран."""

    def __init__(self, root: tk.Tk, core):
        self.root, self.core = root, core
        self.user = None
        self.frame = None
        theme.apply(root)
        root.title("BaumanSpace — бронирование аудиторий")
        root.geometry("1360x800")
        root.minsize(1200, 680)
        self._build_menu()
        root.report_callback_exception = self._on_tk_error

    def _on_tk_error(self, exc, val, tb):
        self.core.log.error("Исключение в интерфейсе", exc_info=(exc, val, tb))
        messagebox.showerror("BaumanSpace", f"Непредвиденная ошибка: {val}\nПодробности записаны в лог-файл.")

    def _build_menu(self):
        m = tk.Menu(self.root)
        self.root.configure(menu=m)
        f = tk.Menu(m, tearoff=False)
        m.add_cascade(label="Файл", menu=f)
        if self.user is not None:
            f.add_command(label="Сменить пароль…", command=self.change_password)
            f.add_command(label="Выйти из учётной записи", command=self.logout)
            f.add_separator()
        f.add_command(label="Закрыть программу", command=self.root.destroy)
        if self.user is not None and self.user.role == Role.ADMIN:
            d = tk.Menu(m, tearoff=False)
            m.add_cascade(label="Данные", menu=d)
            d.add_command(label="Создать резервную копию…", command=self.backup)
            d.add_command(label="Восстановить из резервной копии…", command=self.restore)
            d.add_command(label="Проверить целостность базы данных", command=self.check_db)
            d.add_command(label="Архивировать журнал броней…", command=self.archive)
            d.add_separator()
            d.add_command(label="Загрузить справочник аудиторий МГТУ", command=self.demo)
            d.add_command(label="Сохранить пример файла расписания…", command=self.sample_csv)
        h = tk.Menu(m, tearoff=False)
        m.add_cascade(label="Справка", menu=h)
        h.add_command(label="Справка", command=lambda: HelpWindow(self.root, self.user.role if self.user else None),
                      accelerator="F1")
        h.add_command(label="О программе", command=self.about)
        self.root.bind("<F1>", lambda e: HelpWindow(self.root, self.user.role if self.user else None))

    def start(self):
        from .login import FirstAdminDialog
        if self.core.auth.needs_first_admin():
            FirstAdminDialog(self.root, self.core).show()
            if self.core.auth.needs_first_admin():
                self.root.destroy()
                return False
        self.show_login()
        return True

    def _switch(self, frame):
        if self.frame is not None:
            self.frame.destroy()
        self.frame = frame
        frame.pack(fill="both", expand=True)

    def show_login(self):
        from .login import LoginFrame
        self.user = None
        self._build_menu()
        self._switch(LoginFrame(self.root, self.core, self.on_login))

    def on_login(self, user):
        self.user = user
        self.core.log.info("Вход пользователя %s (%s)", user.login, user.role.value)
        self.core.bookings.complete_past()
        self._build_menu()
        self._switch(MainFrame(self.root, self, self.core, user))
        self._remind_today(user)
        if user.role == Role.ADMIN and not self.core.catalog.rooms() and messagebox.askyesno(
                "Пустая база данных",
                "Справочник аудиторий пуст, поэтому поиск, календари и отчёты пока ничего не покажут.\n\n"
                "Загрузить справочник учебных аудиторий МГТУ (7 корпусов: ГУК, Т, Х, К, Э, М, Л — 521 аудитория), "
                "учебных пользователей, условное расписание на 2 недели и несколько заявок для примера?\n\n"
                "Справочник можно дополнять и исправлять на вкладке «Справочники»."):
            self.demo()

    def _remind_today(self, user):
        """Напоминание о сегодняшних бронях при входе."""
        if user.role == Role.ADMIN:
            return
        rows = self.core.bookings.today_bookings(user)
        if rows:
            lines = "\n".join(f"• {b['start_dt'][11:]}–{b['end_dt'][11:]}, {b['building']}, ауд. {b['room_number']}"
                              f" — {b['event_type']}" for b in rows)
            messagebox.showinfo("Сегодня у вас", f"Подтверждённые брони на сегодня:\n{lines}", parent=self.root)

    def logout(self):
        if self.user is not None:
            self.core.log.info("Выход пользователя %s", self.user.login)
            self.core.journal.write(self.user, "user", self.user.id, "выход из системы")
        self.show_login()

    def change_password(self):
        ChangePasswordDialog(self.root, self.core, self.user).show()

    @safe
    def backup(self):
        path = filedialog.asksaveasfilename(parent=self.root, title="Резервная копия", defaultextension=".db",
                                            initialfile="bauman_space_backup.db",
                                            filetypes=[("База данных SQLite", "*.db")])
        if path:
            self.core.backup.create(self.user, path)
            messagebox.showinfo("Резервная копия", f"Резервная копия создана:\n{path}")

    @safe
    def restore(self):
        path = filedialog.askopenfilename(parent=self.root, title="Восстановление",
                                          filetypes=[("База данных SQLite", "*.db"), ("Все файлы", "*.*")])
        if not path:
            return
        if not messagebox.askyesno("Восстановление", "Текущие данные будут заменены данными резервной копии "
                                                     "(текущая база сохранится в файл *.before_restore). Продолжить?"):
            return
        self.core.backup.restore(self.user, path)
        messagebox.showinfo("Восстановление", "Данные восстановлены. Выполните вход заново.")
        self.show_login()

    @safe
    def check_db(self):
        problems = self.core.backup.check_integrity()
        if problems:
            self.core.log.warning("Проверка целостности БД: %s", "; ".join(problems))
            messagebox.showwarning("Целостность БД", "Обнаружены проблемы:\n" + "\n".join(problems[:30]) +
                                   "\n\nРекомендуется восстановить данные из резервной копии.")
        else:
            messagebox.showinfo("Целостность БД", "Ошибок не обнаружено.")

    @safe
    def archive(self):
        import datetime as _dt
        path = filedialog.asksaveasfilename(parent=self.root, title="Архив журнала броней", defaultextension=".xlsx",
                                            initialfile=f"архив_{_dt.date.today():%Y%m%d}.xlsx",
                                            filetypes=[("Excel", "*.xlsx")])
        if path:
            n_b, n_a = self.core.reports.archive(path)
            self.core.journal.write(self.user, "archive", None, "архивация журнала", path)
            messagebox.showinfo("Архив", f"Сохранено броней: {n_b}, записей журнала: {n_a}\n{path}")

    @safe
    def demo(self):
        assert self.user is not None and isinstance(self.frame, MainFrame)
        msg = seed_demo(self.core, self.user, with_activity=True)
        messagebox.showinfo("Начальные данные", msg)
        self.frame.refresh_all()

    @safe
    def sample_csv(self):
        path = filedialog.asksaveasfilename(parent=self.root, title="Пример расписания", defaultextension=".csv",
                                            initialfile="расписание_пример.csv", filetypes=[("CSV", "*.csv")])
        if path:
            import datetime as _dt
            today = _dt.date.today()
            monday = today - _dt.timedelta(days=today.weekday())
            n = write_sample_schedule(path, monday, cfg=self.core.cfg, busy=0.5, alternate=0.35,
                                      end=max(self.core.cfg.semester_last_day(), monday + _dt.timedelta(days=13)))
            messagebox.showinfo("Пример расписания", f"Сохранено строк: {n}\n{path}")

    def about(self):
        from .. import __version__
        messagebox.showinfo("О программе", f"BaumanSpace {__version__}\nПрограммная система бронирования аудиторий\n"
                                           "МГТУ им. Н.Э. Баумана, кафедра ИУ6\nКурсовая работа по дисциплине "
                                           "«Технология разработки программных систем»\nВ. Е. Гареева, ИУ6-55Б, 2026")

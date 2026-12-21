"""Окна входа, регистрации и создания первого администратора."""
from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk

from ..domain import Role
from .theme import FONT
from .widgets import PAD, Dialog, safe


class AccountForm(ttk.Frame):
    """Поля учётной записи (п. 4.1.2.5 ТЗ)."""

    def __init__(self, master, with_role: bool = False, roles=(Role.STUDENT, Role.TEACHER)):
        super().__init__(master)
        self.vars = {k: tk.StringVar() for k in ("login", "pwd", "pwd2", "last", "first", "middle")}
        fields = [("Логин*", "login"), ("Пароль*", "pwd"), ("Повтор пароля*", "pwd2"),
                  ("Фамилия*", "last"), ("Имя*", "first"), ("Отчество", "middle")]
        for i, (label, key) in enumerate(fields):
            ttk.Label(self, text=label).grid(row=i, column=0, sticky="w", **PAD)
            e = ttk.Entry(self, textvariable=self.vars[key], width=32, show="•" if key.startswith("pwd") else "")
            e.grid(row=i, column=1, sticky="ew", **PAD)
            if i == 0:
                self.first_entry = e
        self.roles = list(roles)
        self.role_var = tk.StringVar(value=self.roles[0].title)
        if with_role:
            ttk.Label(self, text="Роль*").grid(row=len(fields), column=0, sticky="w", **PAD)
            ttk.Combobox(self, textvariable=self.role_var, values=[r.title for r in self.roles],
                         state="readonly", width=30).grid(row=len(fields), column=1, sticky="ew", **PAD)
        ttk.Label(self, text="Логин: 3–32 символа (латиница, цифры, «_», «.»); пароль: 8–64 символа.",
                  style="Muted.TLabel", wraplength=380).grid(
            row=len(fields) + 1, column=0, columnspan=2, sticky="w", **PAD)

    def values(self) -> dict:
        v = {k: var.get() for k, var in self.vars.items()}
        if v["pwd"] != v["pwd2"]:
            from ..domain import ValidationError
            raise ValidationError("Пароли не совпадают.")
        role = next(r for r in self.roles if r.title == self.role_var.get())
        return dict(login=v["login"].strip(), password=v["pwd"], last=v["last"], first=v["first"],
                    middle=v["middle"], role=role)


class FirstAdminDialog(Dialog):
    """При первом запуске (БД пуста) — создание учётной записи администратора."""

    def __init__(self, master, core):
        super().__init__(master, "Первый запуск — создание администратора")
        self.core = core
        ttk.Label(self.body, text="База данных пуста. Создайте учётную запись администратора\n"
                                  "(сотрудника учебного отдела). Без неё работа программы невозможна.",
                  justify="left").pack(anchor="w", pady=(0, 8))
        self.form = AccountForm(self.body)
        self.form.pack(fill="x")
        bar = ttk.Frame(self.body)
        bar.pack(fill="x", pady=(8, 0))
        ttk.Button(bar, text="Создать", style="Accent.TButton", command=self.ok).pack(side="right", **PAD)
        ttk.Button(bar, text="Выход", command=self.destroy).pack(side="right", **PAD)
        self.form.first_entry.focus_set()

    @safe
    def ok(self):
        v = self.form.values()
        self.result = self.core.auth.create_first_admin(v["login"], v["password"], v["last"], v["first"], v["middle"])
        messagebox.showinfo("BaumanSpace", "Учётная запись администратора создана. Войдите в систему.", parent=self)
        self.destroy()


class RegisterDialog(Dialog):
    def __init__(self, master, core):
        super().__init__(master, "Регистрация")
        self.core = core
        self.form = AccountForm(self.body, with_role=True)
        self.form.pack(fill="x")
        ttk.Label(self.body, text="После регистрации учётную запись должен активировать администратор.",
                  style="Muted.TLabel").pack(anchor="w", pady=4)
        bar = ttk.Frame(self.body)
        bar.pack(fill="x")
        ttk.Button(bar, text="Зарегистрироваться", style="Accent.TButton", command=self.ok).pack(side="right", **PAD)
        ttk.Button(bar, text="Отмена", command=self.destroy).pack(side="right", **PAD)
        self.form.first_entry.focus_set()

    @safe
    def ok(self):
        v = self.form.values()
        self.result = self.core.auth.register(v["login"], v["password"], v["last"], v["first"], v["middle"], v["role"])
        messagebox.showinfo("BaumanSpace", "Заявка на регистрацию отправлена. Вход станет доступен после "
                                           "активации учётной записи администратором.", parent=self)
        self.destroy()


class LoginFrame(ttk.Frame):
    """Экран входа: синий фон и карточка с формой по центру."""

    def __init__(self, master, core, on_login):
        super().__init__(master, style="Login.TFrame")
        self.core = core
        self.on_login = on_login
        ttk.Label(self, text="МГТУ им. Н.Э. Баумана  ·  Учебное управление", style="HeaderMuted.TLabel").place(
            relx=0.5, rely=0.08, anchor="center")
        card = ttk.Frame(self, style="Card.TFrame", padding=(40, 32))
        card.place(relx=0.5, rely=0.47, anchor="center")
        ttk.Label(card, text="BaumanSpace", style="Logo.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(card, text="Бронирование учебных аудиторий", style="Muted.TLabel").grid(
            row=1, column=0, sticky="w", pady=(0, 22))
        self.login_var = tk.StringVar(value=core.state.get("last_login", ""))
        self.pwd_var = tk.StringVar()
        ttk.Label(card, text="Логин").grid(row=2, column=0, sticky="w")
        self.login_entry = ttk.Entry(card, textvariable=self.login_var, width=34, font=(FONT, 11))
        self.login_entry.grid(row=3, column=0, sticky="ew", pady=(2, 12))
        ttk.Label(card, text="Пароль").grid(row=4, column=0, sticky="w")
        pwd = ttk.Entry(card, textvariable=self.pwd_var, width=34, show="•", font=(FONT, 11))
        pwd.grid(row=5, column=0, sticky="ew", pady=(2, 20))
        pwd.bind("<Return>", lambda e: self.do_login())
        self.login_entry.bind("<Return>", lambda e: pwd.focus_set())
        ttk.Button(card, text="Войти", style="Accent.TButton", command=self.do_login).grid(
            row=6, column=0, sticky="ew", ipady=4)
        links = ttk.Frame(card)
        links.grid(row=7, column=0, sticky="ew", pady=(14, 0))
        ttk.Button(links, text="Регистрация", style="Link.TButton",
                   command=lambda: RegisterDialog(self, core).show()).pack(side="left")
        ttk.Button(links, text="Справка", style="Link.TButton", command=self.open_help).pack(side="right")
        ttk.Label(self, text="Курсовая работа по дисциплине «Технология разработки программных систем», ИУ6",
                  style="HeaderMuted.TLabel").place(relx=0.5, rely=0.95, anchor="center")
        (pwd if self.login_var.get() else self.login_entry).focus_set()  # логин запомнен — сразу к паролю

    @safe
    def do_login(self):
        user = self.core.auth.login(self.login_var.get(), self.pwd_var.get())
        self.pwd_var.set("")
        self.core.state.set("last_login", user.login)
        self.on_login(user)

    def open_help(self):
        from .help_window import HelpWindow
        HelpWindow(self, None)

"""Оформление интерфейса: палитра, шрифты и стили ttk (тема на основе «clam»).

Все цвета и шрифты задаются здесь, поэтому внешний вид меняется в одном месте.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

FONT = "Segoe UI"

C = {
    "primary": "#0B57A4",        # фирменный синий
    "primary_dark": "#083F78",
    "primary_hover": "#0A4C8F",
    "primary_light": "#E6EFF9",
    "bg": "#F3F6FA",             # фон боковой панели и полос
    "surface": "#FFFFFF",        # фон рабочих областей
    "border": "#D6DDE8",
    "border_light": "#E6EBF2",
    "text": "#1E2A3A",
    "muted": "#66738A",
    "header_muted": "#C9DBF2",
    "button": "#EEF2F7",
    "button_hover": "#E0E7F1",
    "success": "#1E7D3A", "success_bg": "#E5F4E9",
    "warning": "#9A5A00", "warning_bg": "#FFF3DF",
    "danger": "#B42318", "danger_bg": "#FDECEA",
    "neutral_bg": "#F1F3F6",
    "info": "#6B3FA0", "info_bg": "#F1EAFB",
    "stripe": "#F8FAFD",
    "panel": "#F4F7FC",          # боковая панель окна ответа («Типовые комментарии»)
    # насыщенные цвета кнопок смены статуса (как в карточке заявки)
    "go": "#22A55B", "go_hover": "#1C8D4D",
    "stop": "#E5484D", "stop_hover": "#CC3A3F",
    "back": "#3B82F6", "back_hover": "#2F6FD9",
}

# цвета «плашки» статуса в карточке заявки: (фон, текст)
STATUS_CHIP = {"pending": ("#FFF3DF", "#9A5A00"), "approved": ("#E5F4E9", "#1E7D3A"),
               "rejected": ("#FDECEA", "#B42318"), "returned": ("#F1EAFB", "#6B3FA0"),
               "cancelled": ("#F1F3F6", "#66738A"), "completed": ("#F1F3F6", "#66738A"),
               "draft": ("#F1F3F6", "#66738A")}

# цвета интервалов в календаре занятости
KIND_FILL = {"schedule": "#D5E6F8", "block": "#E3E6EA", "booking": "#D3EED9", "pending": "#FFE7BF"}
KIND_OUTLINE = {"schedule": "#7FA8D6", "block": "#A8AFB8", "booking": "#6CB781", "pending": "#E0A33B"}


def apply(root: tk.Misc) -> ttk.Style:
    """Применить тему к приложению. Вызывается один раз после создания корневого окна."""
    style = ttk.Style(root)
    if "clam" in style.theme_names():
        style.theme_use("clam")
    _fonts()
    s, b = C["surface"], C["border"]
    style.configure(".", background=s, foreground=C["text"], font=(FONT, 10), bordercolor=b,
                    lightcolor=s, darkcolor=b, troughcolor=C["bg"], focuscolor=C["primary"],
                    selectbackground=C["primary"], selectforeground="#FFFFFF")
    # рамки и надписи
    style.configure("TFrame", background=s)
    style.configure("Side.TFrame", background=C["bg"])
    style.configure("Header.TFrame", background=C["primary"])
    style.configure("Login.TFrame", background=C["primary"])
    style.configure("Card.TFrame", background=s, relief="solid", borderwidth=1, bordercolor=b)
    style.configure("TLabel", background=s, foreground=C["text"])
    style.configure("Muted.TLabel", foreground=C["muted"])
    style.configure("Warn.TLabel", foreground=C["warning"])
    style.configure("Empty.TLabel", foreground=C["muted"], font=(FONT, 11))
    style.configure("Star.TButton", background=C["surface"], foreground=C["warning"], bordercolor=C["border"],
                    padding=(10, 5))
    style.map("Star.TButton", background=[("active", C["warning_bg"])])
    style.configure("Title.TLabel", font=(FONT, 16, "bold"), foreground=C["text"])
    style.configure("H2.TLabel", font=(FONT, 12, "bold"), foreground=C["primary"])
    style.configure("Logo.TLabel", font=(FONT, 22, "bold"), foreground=C["primary"])
    style.configure("Header.TLabel", background=C["primary"], foreground="#FFFFFF", font=(FONT, 15, "bold"))
    style.configure("HeaderMuted.TLabel", background=C["primary"], foreground=C["header_muted"], font=(FONT, 9))
    style.configure("HeaderUser.TLabel", background=C["primary"], foreground="#FFFFFF", font=(FONT, 10, "bold"))
    style.configure("Chip.TLabel", background=C["primary_dark"], foreground="#FFFFFF", font=(FONT, 9),
                    padding=(10, 3))
    style.configure("Side.TLabel", background=C["bg"], foreground=C["muted"], font=(FONT, 8, "bold"))
    style.configure("TLabelframe", background=s, bordercolor=C["border"], relief="solid", borderwidth=1)
    style.configure("TLabelframe.Label", background=s, foreground=C["primary"], font=(FONT, 10, "bold"))
    # кнопки
    style.configure("TButton", background=C["button"], foreground=C["text"], bordercolor=b, padding=(12, 5),
                    relief="flat", focusthickness=0)
    style.map("TButton", background=[("disabled", C["neutral_bg"]), ("pressed", C["border"]),
                                     ("active", C["button_hover"])],
              foreground=[("disabled", C["muted"])])
    style.configure("Accent.TButton", background=C["primary"], foreground="#FFFFFF", bordercolor=C["primary"],
                    font=(FONT, 10, "bold"))
    style.map("Accent.TButton", background=[("disabled", C["border"]), ("pressed", C["primary_dark"]),
                                            ("active", C["primary_hover"])])
    style.configure("Danger.TButton", background=C["danger_bg"], foreground=C["danger"], bordercolor="#F3C1BC")
    style.map("Danger.TButton", background=[("active", "#FAD9D5")])
    for name, key in (("Go", "go"), ("Stop", "stop"), ("Back", "back")):
        style.configure(f"{name}.TButton", background=C[key], foreground="#FFFFFF", bordercolor=C[key],
                        font=(FONT, 10, "bold"), padding=(14, 6))
        style.map(f"{name}.TButton", background=[("disabled", C["border"]), ("active", C[key + "_hover"])])
    # переключатель «Данные заявки | История» и панель действий над списком
    style.configure("Seg.TButton", background=s, foreground=C["text"], bordercolor=b, padding=(12, 5))
    style.map("Seg.TButton", background=[("active", C["stripe"])])
    style.configure("SegActive.TButton", background=C["primary_light"], foreground=C["primary"],
                    bordercolor=C["primary"], padding=(12, 5), font=(FONT, 10, "bold"))
    style.map("SegActive.TButton", background=[("active", C["primary_light"])])
    style.configure("Tool.TButton", background=s, foreground=C["primary"], bordercolor=s, padding=(8, 4),
                    font=(FONT, 10, "bold"))
    style.map("Tool.TButton", background=[("active", C["primary_light"])], foreground=[("disabled", C["muted"])])
    style.configure("Toolbar.TFrame", background=s, relief="solid", borderwidth=1, bordercolor=C["border_light"])
    style.configure("CardHead.TFrame", background=C["stripe"])
    style.configure("CardHead.TLabel", background=C["stripe"], foreground=C["text"], font=(FONT, 10, "bold"))
    style.configure("Caption.TLabel", foreground=C["muted"], font=(FONT, 9))
    style.configure("DialogTitle.TLabel", font=(FONT, 14, "bold"), foreground=C["text"])
    style.configure("Header.TButton", background=C["primary_dark"], foreground="#FFFFFF",
                    bordercolor=C["primary_dark"], padding=(12, 4))
    style.map("Header.TButton", background=[("active", C["primary_hover"]), ("pressed", "#062F5A")])
    style.configure("Nav.TButton", background=C["bg"], foreground=C["text"], bordercolor=C["bg"], anchor="w",
                    padding=(18, 9), font=(FONT, 10))
    style.map("Nav.TButton", background=[("active", C["button_hover"])])
    style.configure("NavActive.TButton", background=C["primary_light"], foreground=C["primary"],
                    bordercolor=C["primary_light"], anchor="w", padding=(18, 9), font=(FONT, 10, "bold"))
    style.map("NavActive.TButton", background=[("active", C["primary_light"])])
    style.configure("Link.TButton", background=s, foreground=C["primary"], bordercolor=s, padding=(4, 2))
    style.map("Link.TButton", background=[("active", C["primary_light"])])
    # поля ввода
    for w in ("TEntry", "TCombobox", "TSpinbox"):
        style.configure(w, fieldbackground="#FFFFFF", bordercolor=b, lightcolor="#FFFFFF", darkcolor="#FFFFFF",
                        padding=4, arrowcolor=C["muted"])
        style.map(w, bordercolor=[("focus", C["primary"])], lightcolor=[("focus", C["primary"])],
                  fieldbackground=[("disabled", C["neutral_bg"]), ("readonly", "#FFFFFF")],
                  foreground=[("disabled", C["muted"])])
    style.configure("TCheckbutton", background=s, indicatorbackground="#FFFFFF", indicatorforeground=C["primary"])
    style.map("TCheckbutton", indicatorbackground=[("selected", C["primary_light"])])
    style.configure("TRadiobutton", background=s)
    # таблицы
    style.configure("Treeview", background="#FFFFFF", fieldbackground="#FFFFFF", foreground=C["text"],
                    rowheight=28, bordercolor=C["border_light"], borderwidth=0)
    style.map("Treeview", background=[("selected", C["primary"])], foreground=[("selected", "#FFFFFF")])
    style.configure("Treeview.Heading", background=C["bg"], foreground=C["muted"], font=(FONT, 9, "bold"),
                    relief="flat", padding=(6, 6), bordercolor=C["border_light"])
    style.map("Treeview.Heading", background=[("active", C["button_hover"])])
    # вкладки (подразделы справочников)
    style.configure("TNotebook", background=s, bordercolor=b, tabmargins=(0, 4, 0, 0))
    style.configure("TNotebook.Tab", background=C["button"], foreground=C["muted"], padding=(14, 6),
                    bordercolor=b)
    style.map("TNotebook.Tab", background=[("selected", s)], foreground=[("selected", C["primary"])],
              font=[("selected", (FONT, 10, "bold"))])
    style.configure("Vertical.TScrollbar", background=C["button"], troughcolor=s, bordercolor=s,
                    arrowcolor=C["muted"], gripcount=0)
    style.configure("Horizontal.TScrollbar", background=C["button"], troughcolor=s, bordercolor=s,
                    arrowcolor=C["muted"], gripcount=0)
    style.configure("TProgressbar", background=C["primary"], troughcolor=C["bg"], bordercolor=C["bg"])
    # виджеты tk (не ttk): списки, текст, всплывающие списки выпадающих полей
    root.option_add("*Listbox.background", "#FFFFFF")
    root.option_add("*Listbox.foreground", C["text"])
    root.option_add("*Listbox.selectBackground", C["primary"])
    root.option_add("*Listbox.selectForeground", "#FFFFFF")
    root.option_add("*Listbox.relief", "flat")
    root.option_add("*Listbox.highlightThickness", 1)
    root.option_add("*Listbox.highlightColor", C["primary"])
    root.option_add("*Listbox.highlightBackground", b)
    root.option_add("*Listbox.font", (FONT, 10))
    root.option_add("*TCombobox*Listbox.font", (FONT, 10))
    root.option_add("*Text.background", "#FFFFFF")
    root.option_add("*Text.foreground", C["text"])
    root.option_add("*Text.relief", "flat")
    root.option_add("*Text.highlightThickness", 1)
    root.option_add("*Text.highlightColor", C["primary"])
    root.option_add("*Text.highlightBackground", b)
    root.option_add("*Text.font", (FONT, 10))
    root.option_add("*Toplevel.background", s)
    root.option_add("*Menu.font", (FONT, 10))
    try:
        root.configure(background=s)  # type: ignore[call-arg]
    except tk.TclError:
        pass
    return style


def _fonts() -> None:
    """Шрифт Segoe UI для стандартных именованных шрифтов Tk."""
    try:
        from tkinter import font as tkfont
        for name, size in (("TkDefaultFont", 10), ("TkTextFont", 10), ("TkMenuFont", 10),
                           ("TkHeadingFont", 10), ("TkCaptionFont", 11), ("TkTooltipFont", 9)):
            tkfont.nametofont(name).configure(family=FONT, size=size)
    except Exception:  # noqa: BLE001 — нестандартная сборка Tk: остаются шрифты по умолчанию
        pass


def status_style(status: str) -> tuple:
    """Тег строки таблицы по статусу заявки."""
    return {"rejected": ("bad",), "cancelled": ("muted",), "completed": ("muted",), "pending": ("warn",),
            "approved": ("good",), "draft": ("draft",), "returned": ("returned",)}.get(status, ())


ACCENT_TEXTS = {"Добавить", "Подтвердить", "Создать…", "Активировать"}
DANGER_TEXTS = {"Удалить", "Отклонить", "Заблокировать"}


def button_style(text: str) -> str:
    """Стиль кнопки по её назначению: основное действие, опасное действие или обычное."""
    if text in ACCENT_TEXTS:
        return "Accent.TButton"
    if text in DANGER_TEXTS:
        return "Danger.TButton"
    return "TButton"

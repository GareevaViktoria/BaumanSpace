"""Общие элементы интерфейса: таблицы, поля даты/времени, обработка ошибок, фоновые задачи."""
from __future__ import annotations

import functools
import queue
import threading
import tkinter as tk
from datetime import date, datetime, timedelta
from tkinter import messagebox, ttk
from typing import Any

from ..applog import get_logger
from ..config import from_minutes, to_minutes
from ..domain import AppError, ValidationError
from .theme import FONT, C

PAD: dict = {"padx": 4, "pady": 3}


def parse_ru_date(text: str, field: str = "Дата") -> date:
    try:
        return datetime.strptime(text.strip(), "%d.%m.%Y").date()
    except ValueError:
        raise ValidationError(f"{field}: ожидается формат ДД.ММ.ГГГГ (например, 25.11.2026).") from None


def parse_int(text, field: str, lo: int, hi: int) -> int:
    try:
        v = int(str(text).strip())
    except ValueError:
        raise ValidationError(f"{field}: целое число от {lo} до {hi}.") from None
    if not lo <= v <= hi:
        raise ValidationError(f"{field}: целое число от {lo} до {hi}.")
    return v


def show_error(parent, exc: BaseException) -> None:
    if isinstance(exc, AppError):
        messagebox.showwarning("BaumanSpace", str(exc), parent=parent)
    else:
        get_logger().exception("Необработанная ошибка интерфейса")
        messagebox.showerror("BaumanSpace", f"Непредвиденная ошибка: {exc}\nПодробности записаны в лог-файл.",
                             parent=parent)


def safe(method):
    """Декоратор обработчиков: ошибки показываются пользователю, программа не завершается."""
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        except Exception as exc:  # noqa: BLE001 — п. 4.2.5 ТЗ
            show_error(self if isinstance(self, tk.Misc) else getattr(self, "master", None), exc)
    return wrapper


def time_values(cfg) -> list:
    """Варианты времени для выпадающих списков: сетка 15 минут и границы пар."""
    grid = set(range(cfg.work_start_min, cfg.work_end_min + 1, 15))
    for _name, s, e in cfg.pair_list():
        grid |= {to_minutes(s), to_minutes(e)}
    return [from_minutes(m) for m in sorted(m for m in grid if cfg.work_start_min <= m <= cfg.work_end_min)]


class PairPicker(ttk.Combobox):
    """Список пар: выбор пары подставляет её время в поля «начало» и «окончание»."""

    def __init__(self, master, cfg, start_var, end_var, width: int = 20):
        self.var = tk.StringVar(value="выбрать пару…")
        super().__init__(master, textvariable=self.var, values=cfg.pair_titles(), state="readonly", width=width)
        self.cfg, self.start_var, self.end_var = cfg, start_var, end_var
        self.bind("<<ComboboxSelected>>", self._apply)

    def _apply(self, _event=None):
        titles = self.cfg.pair_titles()
        if self.var.get() in titles:
            _name, s, e = self.cfg.pair_list()[titles.index(self.var.get())]
            self.start_var.set(s)
            self.end_var.set(e)


class ToolTip:
    """Всплывающая подсказка у элемента интерфейса (п. 5.2 ТЗ)."""

    DELAY_MS = 500

    def __init__(self, widget, text: str):
        self.widget, self.text = widget, text
        self.win: tk.Toplevel | None = None
        self.job: str | None = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _schedule(self, _event=None):
        self._cancel()
        self.job = self.widget.after(self.DELAY_MS, self._show)

    def _cancel(self):
        if self.job is not None:
            self.widget.after_cancel(self.job)
            self.job = None

    def _show(self):
        if self.win is not None:
            return
        x = self.widget.winfo_rootx() + 12
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        win = tk.Toplevel(self.widget)
        win.wm_overrideredirect(True)
        win.wm_geometry(f"+{x}+{y}")
        self.win = win
        tk.Label(win, text=self.text, justify="left", background=C["text"], foreground="#FFFFFF",
                 font=(FONT, 9), wraplength=360, padx=10, pady=6).pack()

    def _hide(self, _event=None):
        self._cancel()
        if self.win is not None:
            self.win.destroy()
            self.win = None


def tip(widget, text: str):
    """Добавить подсказку к элементу и вернуть сам элемент (для цепочек вызовов)."""
    ToolTip(widget, text)
    return widget


def grab(win) -> None:
    """Сделать окно модальным (окно должно быть уже показано)."""
    try:
        win.wait_visibility()
        win.grab_set()
    except tk.TclError:
        pass


class DateEntry(ttk.Entry):
    """Поле даты в формате ДД.ММ.ГГГГ с кнопками ±1 день (клавиши ↑/↓)."""

    def __init__(self, master, value: date | None = None, width: int = 11, **kw):
        self.var = tk.StringVar(value=(value or date.today()).strftime("%d.%m.%Y"))
        super().__init__(master, textvariable=self.var, width=width, **kw)
        self.bind("<Up>", lambda e: self.shift(1))
        self.bind("<Down>", lambda e: self.shift(-1))

    def get_date(self, field: str = "Дата") -> date:
        return parse_ru_date(self.var.get(), field)

    def set_date(self, d: date) -> None:
        self.var.set(d.strftime("%d.%m.%Y"))

    def shift(self, days: int):
        try:
            self.set_date(self.get_date() + timedelta(days=days))
        except ValidationError:
            pass
        return "break"


class Table(ttk.Frame):
    """Таблица (Treeview) с прокруткой, сортировкой по заголовку и фильтром по тексту."""

    CHECK = "✓"  # служебная колонка флажков

    def __init__(self, master, columns, widths=None, height: int = 15, selectmode="extended", filter_box=False,
                 empty_text: str = "Нет записей", empty_action=None, check: bool = False):
        """@param empty_text текст, который показывается вместо пустой таблицы
        @param empty_action (подпись кнопки, функция) — действие для пустого состояния, например «Найти аудиторию»
        @param check первая колонка с флажками: щелчок по флажку добавляет строку к выбранным,
               флажок в заголовке выбирает все строки"""
        super().__init__(master)
        self.columns = list(columns)
        self.check = check
        self._select_cbs: list = []
        self.empty_text = empty_text
        self._rows: list = []     # (iid, values, tags)
        self._sort = (None, False)
        if filter_box:
            bar = ttk.Frame(self)
            bar.pack(fill="x")
            ttk.Label(bar, text="Поиск в таблице:", style="Muted.TLabel").pack(side="left")
            self.filter_var: tk.StringVar | None = tk.StringVar()
            self.filter_var.trace_add("write", self._on_filter)
            ttk.Entry(bar, textvariable=self.filter_var, width=30).pack(side="left", **PAD)
        else:
            self.filter_var = None
        box = ttk.Frame(self)
        box.pack(fill="both", expand=True)
        tree_cols = ([self.CHECK] if check else []) + self.columns
        self.tree = ttk.Treeview(box, columns=tree_cols, show="headings", height=height, selectmode=selectmode)
        if check:
            self.tree.heading(self.CHECK, text="☐", command=self.toggle_all)
            self.tree.column(self.CHECK, width=38, minwidth=38, anchor="center", stretch=False)
            self.tree.bind("<Button-1>", self._on_click, add="+")
        self.tree.bind("<<TreeviewSelect>>", self._on_select, add="+")
        for i, c in enumerate(self.columns):
            self.tree.heading(c, text=c, command=functools.partial(self.sort_by, c))
            self.tree.column(c, width=(widths[i] if widths else 110), anchor="w", stretch=True)
        ys = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview)
        xs = ttk.Scrollbar(box, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        box.rowconfigure(0, weight=1)
        box.columnconfigure(0, weight=1)
        # чередование строк; теги статусов созданы позже и имеют больший приоритет
        self.tree.tag_configure("odd", background=C["stripe"])
        self.tree.tag_configure("muted", foreground=C["muted"])
        self.tree.tag_configure("draft", background=C["neutral_bg"], foreground=C["muted"])
        self.tree.tag_configure("warn", background=C["warning_bg"], foreground=C["warning"])
        self.tree.tag_configure("bad", background=C["danger_bg"], foreground=C["danger"])
        self.tree.tag_configure("good", background=C["success_bg"], foreground=C["success"])
        self.tree.tag_configure("returned", background=C["info_bg"], foreground=C["info"])
        if selectmode == "extended":
            self.tree.bind("<Control-a>", self.select_all)
            self.tree.bind("<Control-A>", self.select_all)
        # пустое состояние: подпись (и кнопка) поверх таблицы, когда строк нет
        self.empty = ttk.Frame(box)
        self.empty_label = ttk.Label(self.empty, text=empty_text, style="Empty.TLabel", justify="center")
        self.empty_label.pack(pady=(0, 10))
        if empty_action is not None:
            ttk.Button(self.empty, text=empty_action[0], style="Accent.TButton",
                       command=empty_action[1]).pack()
        self._update_empty(0)

    def _update_empty(self, count: int) -> None:
        if count:
            self.empty.place_forget()
        else:
            self.empty.place(relx=0.5, rely=0.4, anchor="center")

    def set_empty_text(self, text: str) -> None:
        self.empty_label.configure(text=text)

    def select_all(self, _event=None):
        """Выделить все строки (Ctrl+A) — для групповых действий."""
        self.tree.selection_set(self.tree.get_children())
        self._on_select()
        return "break"

    def toggle_all(self) -> None:
        """Флажок в заголовке: выбрать все строки или снять выбор со всех."""
        kids = self.tree.get_children()
        if kids and len(self.tree.selection()) == len(kids):
            self.tree.selection_remove(*kids)
            self._on_select()
        else:
            self.select_all()

    def _on_click(self, event):
        """Щелчок по флажку переключает только эту строку, не снимая выбор с остальных."""
        if self.tree.identify_region(event.x, event.y) != "cell" or self.tree.identify_column(event.x) != "#1":
            return None
        row = self.tree.identify_row(event.y)
        if row:
            self.tree.selection_toggle(row)
        return "break"

    def on_select(self, callback) -> None:
        """callback(число выбранных строк) вызывается при каждом изменении выбора."""
        self._select_cbs.append(callback)

    def _on_select(self, _event=None) -> None:
        sel = set(self.tree.selection())
        kids = self.tree.get_children()
        if self.check:
            for iid in kids:
                self.tree.set(iid, self.CHECK, "☑" if iid in sel else "☐")
            self.tree.heading(self.CHECK, text="☑" if kids and len(sel) == len(kids) else "☐")
        for cb in self._select_cbs:
            cb(len(sel))

    def _on_filter(self, *_args) -> None:
        self._render()

    def set_rows(self, rows) -> None:
        """rows: последовательность (iid, values[, tags])."""
        self._rows = [(str(r[0]), list(r[1]), r[2] if len(r) > 2 else ()) for r in rows]
        self._render()

    def _render(self) -> None:
        sel = set(self.tree.selection())
        self.tree.delete(*self.tree.get_children())
        text = self.filter_var.get().strip().lower() if self.filter_var else ""
        rows = [r for r in self._rows if not text or any(text in str(v).lower() for v in r[1])]
        col, desc = self._sort
        if col is not None:
            i = self.columns.index(col)
            rows.sort(key=lambda r: _sort_key(r[1][i]), reverse=desc)
        for n, (iid, values, tags) in enumerate(rows):
            shown = (["☐"] if self.check else []) + values
            self.tree.insert("", "end", iid=iid, values=shown, tags=tuple(tags) + (("odd",) if n % 2 else ()))
        keep = [i for i in sel if self.tree.exists(i)]
        if keep:
            self.tree.selection_set(keep)
        self._on_select()
        self._update_empty(len(rows))

    def sort_by(self, col) -> None:
        prev, desc = self._sort
        self._sort = (col, not desc if prev == col else False)
        for c in self.columns:
            arrow = (" ▼" if self._sort[1] else " ▲") if c == col else ""
            self.tree.heading(c, text=c + arrow)
        self._render()

    def selected_ids(self) -> list:
        return list(self.tree.selection())

    def selected_id(self, what: str = "запись"):
        ids = self.selected_ids()
        if not ids:
            raise ValidationError(f"Выберите {what} в таблице.")
        return ids[0]

    def bind_double(self, callback) -> None:
        self.tree.bind("<Double-1>", lambda e: callback())

    def count(self) -> int:
        return len(self.tree.get_children())


def _sort_key(v):
    s = str(v)
    try:
        return (0, float(s.replace(",", ".").replace(" ", "")), "")
    except ValueError:
        pass
    try:
        return (1, datetime.strptime(s[:10], "%d.%m.%Y").toordinal(), s)
    except ValueError:
        return (2, 0, s.lower())


class Dialog(tk.Toplevel):
    """Базовое модальное окно."""

    def __init__(self, master, title: str):
        super().__init__(master)
        self.title(title)
        self.transient(master.winfo_toplevel())
        self.resizable(False, False)
        self.body = ttk.Frame(self, padding=16)
        self.body.pack(fill="both", expand=True)
        self.result: Any = None
        self.bind("<Escape>", lambda e: self.destroy())

    def show(self):
        self.update_idletasks()
        grab(self)
        self.focus_set()
        self.wait_window()
        owner = self.master.winfo_toplevel()
        if isinstance(owner, Dialog):  # окно открыто из другого окна — вернуть ему модальность
            try:
                if owner.winfo_exists():
                    owner.grab_set()
            except tk.TclError:
                pass
        return self.result


def ask_text(master, title: str, prompt: str, max_len: int = 500, initial: str = "", allow_empty: bool = False):
    """Окно ввода многострочного текста (например, причины отклонения)."""
    d = Dialog(master, title)
    ttk.Label(d.body, text=prompt, wraplength=380).pack(anchor="w")
    txt = tk.Text(d.body, width=50, height=5, wrap="word")
    txt.insert("1.0", initial)
    txt.pack(fill="both", **PAD)
    counter = ttk.Label(d.body, text="")
    counter.pack(anchor="e")

    def upd(_=None):
        counter.configure(text=f"{len(txt.get('1.0', 'end-1c'))}/{max_len}")
    txt.bind("<KeyRelease>", upd)
    upd()

    def ok():
        value = txt.get("1.0", "end-1c").strip()
        if not value and allow_empty:
            d.result = " "  # пустой ответ допустим; пробел отличает «ОК» от «Отмена»
            d.destroy()
            return
        if not value:
            messagebox.showwarning(title, "Поле не может быть пустым.", parent=d)
            return
        if len(value) > max_len:
            messagebox.showwarning(title, f"Не более {max_len} символов.", parent=d)
            return
        d.result = value
        d.destroy()
    bar = ttk.Frame(d.body)
    bar.pack(fill="x")
    ttk.Button(bar, text="ОК", style="Accent.TButton", command=ok).pack(side="right", **PAD)
    ttk.Button(bar, text="Отмена", command=d.destroy).pack(side="right", **PAD)
    txt.focus_set()
    return d.show()


def _recolor(widget, color: str, _event=None) -> None:
    widget.configure(foreground=color)


class ReplyDialog(Dialog):
    """Смена статуса с комментарием: слева поле комментария, справа — «Типовые комментарии».

    Щелчок по типовому комментарию вставляет его в поле; «Сохранить как типовой» добавляет текст
    в список, значок корзины удаляет его. Список — общий объект (core.templates[группа]),
    после изменения вызывается on_save() для записи в файл.
    show() возвращает текст ("" — пустой необязательный комментарий) или None при отмене.
    """

    PREVIEW = 95  # сколько символов типового комментария видно в списке

    def __init__(self, master, title: str, prompt: str = "", templates=None, required: bool = True,
                 max_len: int = 500, *, heading: str = "", status: str = "", action: str = "Подтвердить",
                 action_style: str = "Accent.TButton", on_save=None):
        """@param title заголовок окна
        @param prompt пояснение под заголовком (необязательно)
        @param templates список типовых комментариев группы (изменяется на месте)
        @param required комментарий обязателен (причина отказа, возврата, отмены)
        @param heading крупный заголовок, например «Согласовать — заявка № 12»
        @param status строка «Статус», например «На согласовании → Подтверждена»
        @param action подпись кнопки подтверждения
        @param action_style стиль кнопки (Go / Back / Stop — зелёная, голубая, красная)
        @param on_save функция записи изменённого списка; None — список только для выбора"""
        super().__init__(master, title)
        self.required, self.max_len, self.on_save = required, max_len, on_save
        self.templates = templates if templates is not None else []
        self.picked: int | None = None
        self.body.configure(padding=0)
        left = ttk.Frame(self.body, padding=(22, 18, 22, 16))
        left.grid(row=0, column=0, sticky="nsew")
        ttk.Label(left, text=heading or title, style="DialogTitle.TLabel").pack(anchor="w")
        if status:
            ttk.Label(left, text="Статус", style="Caption.TLabel").pack(anchor="w", pady=(14, 0))
            ttk.Label(left, text=status).pack(anchor="w")
        if prompt:
            ttk.Label(left, text=prompt, style="Muted.TLabel", wraplength=430, justify="left").pack(
                anchor="w", pady=(10, 0))
        row = ttk.Frame(left)
        row.pack(fill="x", pady=(16, 4))
        ttk.Label(row, text="Комментарий к статусу (виден заявителю)" + (" *" if required else ""),
                  style="Caption.TLabel").pack(side="left")
        if on_save is not None:
            tip(ttk.Button(row, text="💾 Сохранить как типовой", style="Link.TButton", command=self.save_current),
                "Добавить текст из поля в список типовых комментариев справа.").pack(side="right")
        self.txt = tk.Text(left, width=56, height=8, wrap="word", padx=8, pady=6)
        self.txt.pack(fill="both", expand=True)
        foot = ttk.Frame(left)
        foot.pack(fill="x")
        self.note = ttk.Label(foot, text="", style="Caption.TLabel")
        self.note.pack(side="left")
        self.counter = ttk.Label(foot, text="", style="Caption.TLabel")
        self.counter.pack(side="right")
        self.txt.bind("<KeyRelease>", self._count)
        self._count()
        bar = ttk.Frame(left)
        bar.pack(fill="x", pady=(14, 0))
        ttk.Button(bar, text=action, style=action_style, command=self.ok).pack(side="right")
        ttk.Button(bar, text="Отмена", style="Link.TButton", command=self.destroy).pack(side="right", padx=12)
        self._build_panel()
        self.txt.focus_set()

    # --- панель типовых комментариев -------------------------------------------------
    def _build_panel(self) -> None:
        bg = C["panel"]
        panel = tk.Frame(self.body, background=bg, width=300, padx=16, pady=18)
        panel.grid(row=0, column=1, sticky="nsew")
        self.body.rowconfigure(0, weight=1)
        head = tk.Frame(panel, background=bg)
        head.pack(fill="x")
        tk.Label(head, text="Типовые комментарии", background=bg, foreground=C["text"],
                 font=(FONT, 11, "bold")).pack(side="left")
        tip(tk.Label(head, text="?", background=bg, foreground=C["primary"], font=(FONT, 10, "bold"),
                     cursor="question_arrow"),
            "Щелчок по комментарию вставляет его в поле слева — текст можно поправить перед отправкой. "
            "Значок корзины удаляет комментарий из списка.").pack(side="left", padx=6)
        box = tk.Frame(panel, background=bg)
        box.pack(fill="both", expand=True, pady=(10, 0))
        self.canvas = tk.Canvas(box, background=bg, highlightthickness=0, width=268, height=300)
        sb = ttk.Scrollbar(box, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=sb.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.items = tk.Frame(self.canvas, background=bg)
        self.canvas.create_window(0, 0, window=self.items, anchor="nw", width=262)
        self.items.bind("<Configure>", lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<MouseWheel>", self._wheel)
        self.render_templates()

    def _wheel(self, event):
        self.canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")

    def render_templates(self) -> None:
        bg = C["panel"]
        for w in self.items.winfo_children():
            w.destroy()
        if not self.templates:
            tk.Label(self.items, text="Пока пусто. Напишите комментарий и нажмите «Сохранить как типовой».",
                     background=bg, foreground=C["muted"], wraplength=240, justify="left",
                     font=(FONT, 9)).pack(anchor="w")
            return
        for i, text in enumerate(self.templates):
            short = text if len(text) <= self.PREVIEW else text[:self.PREVIEW - 1].rstrip() + "…"
            fill = C["primary_light"] if i == self.picked else bg
            row = tk.Frame(self.items, background=fill, padx=6, pady=6)
            row.pack(fill="x", pady=(0, 6))
            lbl = tk.Label(row, text=short, background=fill, foreground=C["text"], wraplength=210,
                           justify="left", anchor="w", cursor="hand2", font=(FONT, 10))
            lbl.pack(side="left", fill="x", expand=True)
            for w in (row, lbl):
                w.bind("<Button-1>", functools.partial(self._pick_event, i))
                w.bind("<MouseWheel>", self._wheel)
            lbl.bind("<Enter>", functools.partial(_recolor, lbl, C["primary"]))
            lbl.bind("<Leave>", functools.partial(_recolor, lbl, C["text"]))
            if self.on_save is not None:
                trash = tk.Label(row, text="🗑", background=fill, foreground=C["stop"], cursor="hand2",
                                 font=(FONT, 11))
                trash.pack(side="right", anchor="n", padx=(6, 0))
                trash.bind("<Button-1>", functools.partial(self._remove_event, i))
            if len(text) > self.PREVIEW:
                tip(lbl, text)

    def _pick_event(self, index: int, _event=None):
        self.pick(index)

    def _remove_event(self, index: int, _event=None):
        self.remove(index)
        return "break"

    def pick(self, index: int) -> None:
        """Вставить типовой комментарий в поле."""
        self.picked = index
        self.txt.delete("1.0", "end")
        self.txt.insert("1.0", self.templates[index])
        self._count()
        self.render_templates()

    def save_current(self) -> None:
        """Добавить текст из поля в типовые комментарии."""
        value = self.txt.get("1.0", "end-1c").strip()
        if not value:
            messagebox.showwarning(self.title(), "Сначала напишите комментарий.", parent=self)
            return
        if len(value) > self.max_len:
            messagebox.showwarning(self.title(), f"Не более {self.max_len} символов.", parent=self)
            return
        if value in self.templates:
            self.note.configure(text="Такой типовой комментарий уже есть.")
            return
        self.templates.append(value)
        self.picked = len(self.templates) - 1
        if self.on_save:
            self.on_save()
        self.note.configure(text="Сохранено в типовые комментарии.")
        self.render_templates()

    def remove(self, index: int) -> None:
        """Удалить типовой комментарий из списка (с подтверждением)."""
        text = self.templates[index]
        short = text if len(text) <= 120 else text[:119] + "…"
        if not messagebox.askyesno("Типовые комментарии", f"Удалить типовой комментарий?\n\n{short}", parent=self):
            return
        del self.templates[index]
        self.picked = None
        if self.on_save:
            self.on_save()
        self.render_templates()

    def _count(self, _event=None):
        n = len(self.txt.get("1.0", "end-1c"))
        self.counter.configure(text=f"{n}/{self.max_len}",
                               style="Warn.TLabel" if n > self.max_len else "Caption.TLabel")

    def ok(self):
        value = self.txt.get("1.0", "end-1c").strip()
        if self.required and not value:
            messagebox.showwarning(self.title(), "Напишите комментарий или выберите типовой справа.", parent=self)
            return
        if len(value) > self.max_len:
            messagebox.showwarning(self.title(), f"Не более {self.max_len} символов.", parent=self)
            return
        self.result = value
        self.destroy()


class BackgroundTask:
    """Выполнение длительной операции в фоновом потоке с индикатором (п. 4.1.4 ТЗ).

    work(progress) выполняется в отдельном потоке; progress(i, n) обновляет индикатор.
    on_done(result) и ошибки обрабатываются в потоке интерфейса.
    """

    def __init__(self, master, title: str, work, on_done):
        self.master = master
        self.work = work
        self.on_done = on_done
        self.q: queue.Queue = queue.Queue()
        self.win = tk.Toplevel(master)
        self.win.title(title)
        self.win.transient(master.winfo_toplevel())
        self.win.resizable(False, False)
        self.win.protocol("WM_DELETE_WINDOW", lambda: None)
        frm = ttk.Frame(self.win, padding=12)
        frm.pack(fill="both")
        self.label = ttk.Label(frm, text=title + "…", width=50)
        self.label.pack(anchor="w")
        self.bar = ttk.Progressbar(frm, length=360, mode="indeterminate")
        self.bar.pack(fill="x", pady=8)
        self.bar.start(15)
        grab(self.win)
        threading.Thread(target=self._run, daemon=True).start()
        self.win.after(100, self._poll)

    def _run(self):
        try:
            res = self.work(lambda i, n: self.q.put(("progress", i, n)))
            self.q.put(("done", res))
        except Exception as exc:  # noqa: BLE001
            self.q.put(("error", exc))

    def _poll(self):
        try:
            while True:
                msg = self.q.get_nowait()
                if msg[0] == "progress":
                    _, i, n = msg
                    if n:
                        self.bar.stop()
                        self.bar.configure(mode="determinate", maximum=n, value=i)
                        self.label.configure(text=f"Обработано {i} из {n}")
                else:
                    self.win.grab_release()
                    self.win.destroy()
                    if msg[0] == "done":
                        self.on_done(msg[1])
                    else:
                        show_error(self.master, msg[1])
                    return
        except queue.Empty:
            pass
        self.win.after(100, self._poll)

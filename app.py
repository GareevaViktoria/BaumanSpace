"""Точка входа графического интерфейса."""
from __future__ import annotations

import sys
import tkinter as tk
from tkinter import messagebox


def run() -> int:
    from ..core import AppCore
    root = tk.Tk()
    try:
        core = AppCore()
    except Exception as exc:  # конфигурация или БД недоступны
        root.withdraw()
        messagebox.showerror("BaumanSpace", f"Не удалось запустить программу: {exc}")
        return 1
    core.log.info("Запуск программы")
    from .main_window import AppWindow
    window = AppWindow(root, core)
    try:
        if window.start():
            root.mainloop()
    except Exception:
        core.log.exception("Аварийная ситуация")
        raise
    finally:
        core.log.info("Завершение работы")
        core.db.close()
    return 0


if __name__ == "__main__":
    sys.exit(run())

"""Восстановление доступа администратора: новый пароль без входа в программу.

Запуск из папки программы (нужен доступ к файлу базы данных):
    py -3.13 -m bauman_space.reset_admin

Утилита показывает список администраторов, спрашивает логин и новый пароль, снимает блокировку
входа и записывает действие в журнал изменений. Старый пароль узнать нельзя: в базе хранится
только его хэш (PBKDF2-SHA256).
"""
from __future__ import annotations

import getpass
import sys

from .core import AppCore
from .domain import ValidationError
from .services.auth import hash_password


def reset(core: AppCore, login: str, password: str) -> None:
    """Задать новый пароль администратору login и снять блокировку входа.

    @exception ValidationError нет такого администратора или пароль не подходит по правилам
    """
    r = core.db.one("SELECT id, role FROM users WHERE login = ?", (login.strip(),))
    if r is None or r["role"] != "admin":
        raise ValidationError(f"Администратор с логином «{login}» не найден.")
    core.auth.validate_password(password)
    pwd_hash, salt = hash_password(password)
    with core.db.transaction() as con:
        con.execute("UPDATE users SET pwd_hash = ?, salt = ?, failed_attempts = 0, locked_until = NULL, "
                    "is_blocked = 0, is_active = 1 WHERE id = ?", (pwd_hash, salt, r["id"]))
        core.journal.write(None, "user", r["id"], "сброс пароля администратора",
                           "восстановление доступа с компьютера, где хранится база")


def main() -> int:
    core = AppCore()
    admins = core.db.query("SELECT login, last_name, first_name FROM users WHERE role = 'admin' ORDER BY login")
    if not admins:
        print("Администраторов нет — запустите программу, она предложит создать первого администратора.")
        return 1
    print("Администраторы:")
    for a in admins:
        print(f"  {a['login']}  ({a['last_name']} {a['first_name']})")
    login = input("Логин администратора: ").strip()
    password = getpass.getpass("Новый пароль (символы не отображаются): ")
    if password != getpass.getpass("Повторите пароль: "):
        print("Пароли не совпадают.")
        return 1
    try:
        reset(core, login, password)
    except ValidationError as e:
        print(e)
        return 1
    print("Готово: пароль изменён, блокировка входа снята. Запустите программу и войдите с новым паролем.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

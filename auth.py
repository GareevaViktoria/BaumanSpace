"""Учётные записи: вход, регистрация, смена пароля, управление пользователями."""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from datetime import timedelta

from ..config import Config
from ..database import Database
from ..domain import AccessError, Role, User, ValidationError, fmt_dt, parse_dt
from .journal import Journal

LOGIN_RE = re.compile(r"^[A-Za-z0-9_.]{3,32}$")
PBKDF2_ITERATIONS = 120_000


def hash_password(password: str, salt: str | None = None) -> tuple:
    """Хэш пароля с солью (п. 4.2.4 ТЗ).

    @param password пароль
    @param salt соль (hex); если не задана — создаётся случайная
    @return кортеж (хэш PBKDF2-SHA256 в hex, соль в hex)
    """
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), PBKDF2_ITERATIONS)
    return digest.hex(), salt


def verify_password(password: str, pwd_hash: str, salt: str) -> bool:
    """Проверка пароля сравнением хэшей за постоянное время.

    @param password введённый пароль
    @param pwd_hash сохранённый хэш
    @param salt соль
    @return True, если пароль верный
    """
    return hmac.compare_digest(hash_password(password, salt)[0], pwd_hash)


def row_to_user(r) -> User:
    return User(id=r["id"], login=r["login"], last_name=r["last_name"], first_name=r["first_name"],
                middle_name=r["middle_name"], role=Role(r["role"]),
                is_active=bool(r["is_active"]), is_blocked=bool(r["is_blocked"]))


class AuthService:
    def __init__(self, db: Database, cfg: Config, journal: Journal, clock):
        self.db = db
        self.cfg = cfg
        self.journal = journal
        self.clock = clock

    # --- проверки полей (п. 4.1.2.5) ---------------------------------------
    @staticmethod
    def validate_fields(login: str, password: str | None, last: str, first: str, middle: str) -> None:
        if not LOGIN_RE.match(login or ""):
            raise ValidationError("Логин: 3–32 символа, латинские буквы, цифры, «_» и «.».")
        if password is not None:
            AuthService.validate_password(password)
        for title, value, required in (("Фамилия", last, True), ("Имя", first, True), ("Отчество", middle, False)):
            value = (value or "").strip()
            if required and not value:
                raise ValidationError(f"{title}: поле обязательно.")
            if len(value) > 100:
                raise ValidationError(f"{title}: не более 100 символов.")

    @staticmethod
    def validate_password(password: str) -> None:
        if not 8 <= len(password or "") <= 64:
            raise ValidationError("Пароль должен содержать от 8 до 64 символов.")

    # --- первый запуск ------------------------------------------------------
    def needs_first_admin(self) -> bool:
        return self.db.is_empty()

    def create_first_admin(self, login, password, last, first, middle="") -> User:
        """Создание первой учётной записи администратора (БД пуста).

        @return созданный администратор
        @exception AccessError если пользователи уже есть
        """
        if not self.needs_first_admin():
            raise AccessError("Администратор уже создан.")
        user = self._insert(login, password, last, first, middle, Role.ADMIN, active=True)
        self.journal.write(user, "user", user.id, "создание первой учётной записи администратора")
        return user

    def _insert(self, login, password, last, first, middle, role: Role, active: bool) -> User:
        self.validate_fields(login, password, last, first, middle)
        if self.db.scalar("SELECT 1 FROM users WHERE login = ?", (login,)):
            raise ValidationError("Пользователь с таким логином уже существует.")
        pwd_hash, salt = hash_password(password)
        with self.db.transaction() as con:
            cur = con.execute(
                "INSERT INTO users(login, pwd_hash, salt, last_name, first_name, middle_name, role, is_active, "
                "created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (login, pwd_hash, salt, last.strip(), first.strip(), (middle or "").strip(), role.value,
                 int(active), fmt_dt(self.clock())))
        return self.get(cur.lastrowid)

    # --- регистрация и вход --------------------------------------------------
    def register(self, login, password, last, first, middle, role: Role) -> User:
        """Регистрация студента или преподавателя; вход — после активации администратором.

        @param login логин
        @param password пароль
        @param last фамилия
        @param first имя
        @param middle отчество
        @param role студент или преподаватель
        @return созданный пользователь (неактивен)
        """
        if role == Role.ADMIN:
            raise AccessError("Роль администратора может назначить только администратор.")
        with self.db.transaction():
            user = self._insert(login, password, last, first, middle, role, active=False)
            self.journal.write(user, "user", user.id, "регистрация", role.title)
            for admin_id in self.admin_ids():
                self.journal.notify(admin_id, f"Новая регистрация: {user.full_name} ({role.title}), "
                                              f"логин {user.login} — требуется активация.")
        return user

    def login(self, login: str, password: str) -> User:
        """Вход: после login_attempts неудачных попыток вход блокируется на lockout_minutes.

        @param login логин
        @param password пароль
        @return пользователь User
        @exception AccessError неверный пароль, блокировка, неактивная учётная запись
        """
        r = self.db.one("SELECT * FROM users WHERE login = ?", (login.strip(),))
        now = self.clock()
        if r is None:
            raise AccessError("Неверный логин или пароль.")
        if r["locked_until"] and parse_dt(r["locked_until"]) > now:
            raise AccessError(f"Вход заблокирован до {r['locked_until'][11:]} после "
                              f"{self.cfg.login_attempts} неудачных попыток.")
        if not verify_password(password, r["pwd_hash"], r["salt"]):
            attempts = r["failed_attempts"] + 1
            with self.db.transaction() as con:
                if attempts >= self.cfg.login_attempts:
                    until = now + timedelta(minutes=self.cfg.lockout_minutes)
                    con.execute("UPDATE users SET failed_attempts = 0, locked_until = ? WHERE id = ?",
                                (fmt_dt(until), r["id"]))
                    self.journal.write(None, "user", r["id"], "блокировка входа", f"{attempts} неудачных попыток")
                else:
                    con.execute("UPDATE users SET failed_attempts = ? WHERE id = ?", (attempts, r["id"]))
            left = self.cfg.login_attempts - attempts
            if left <= 0:
                raise AccessError(f"Неверный пароль. Вход заблокирован на {self.cfg.lockout_minutes} мин.")
            raise AccessError(f"Неверный логин или пароль. Осталось попыток: {left}.")
        if r["is_blocked"]:
            raise AccessError("Учётная запись заблокирована администратором.")
        if not r["is_active"]:
            raise AccessError("Учётная запись ещё не активирована администратором.")
        with self.db.transaction() as con:
            con.execute("UPDATE users SET failed_attempts = 0, locked_until = NULL WHERE id = ?", (r["id"],))
        user = row_to_user(r)
        self.journal.write(user, "user", user.id, "вход в систему")
        return user

    def change_password(self, user: User, old: str, new: str) -> None:
        r = self.db.one("SELECT pwd_hash, salt FROM users WHERE id = ?", (user.id,))
        if not verify_password(old, r["pwd_hash"], r["salt"]):
            raise ValidationError("Текущий пароль указан неверно.")
        self.validate_password(new)
        pwd_hash, salt = hash_password(new)
        with self.db.transaction() as con:
            con.execute("UPDATE users SET pwd_hash = ?, salt = ? WHERE id = ?", (pwd_hash, salt, user.id))
            self.journal.write(user, "user", user.id, "смена пароля")

    # --- администрирование ---------------------------------------------------
    def get(self, user_id: int) -> User:
        r = self.db.one("SELECT * FROM users WHERE id = ?", (user_id,))
        if r is None:
            raise ValidationError("Пользователь не найден.")
        return row_to_user(r)

    def list_users(self, text: str = "") -> list:
        sql = "SELECT * FROM users"
        params: tuple = ()
        if text:
            sql += " WHERE login LIKE ? OR last_name LIKE ? OR first_name LIKE ?"
            params = (f"%{text}%",) * 3
        return [row_to_user(r) for r in self.db.query(sql + " ORDER BY last_name, first_name", params)]

    def admin_ids(self) -> list:
        return [r[0] for r in self.db.query(
            "SELECT id FROM users WHERE role = 'admin' AND is_active = 1 AND is_blocked = 0")]

    def _require_admin(self, actor: User) -> None:
        if actor.role != Role.ADMIN:
            raise AccessError("Действие доступно только администратору.")

    def _ensure_other_admin(self, target: User) -> None:
        if target.role == Role.ADMIN and len([i for i in self.admin_ids() if i != target.id]) == 0:
            raise ValidationError("Нельзя лишить системы последнего активного администратора.")

    def set_active(self, actor: User, user_id: int, active: bool) -> None:
        self._require_admin(actor)
        target = self.get(user_id)
        if not active:
            self._ensure_other_admin(target)
        with self.db.transaction() as con:
            con.execute("UPDATE users SET is_active = ? WHERE id = ?", (int(active), user_id))
            self.journal.write(actor, "user", user_id, "активация" if active else "деактивация", target.login)
            if active:
                self.journal.notify(user_id, "Ваша учётная запись активирована.")

    def set_blocked(self, actor: User, user_id: int, blocked: bool) -> None:
        self._require_admin(actor)
        if user_id == actor.id and blocked:
            raise ValidationError("Нельзя заблокировать собственную учётную запись.")
        target = self.get(user_id)
        if blocked:
            self._ensure_other_admin(target)
        with self.db.transaction() as con:
            con.execute("UPDATE users SET is_blocked = ? WHERE id = ?", (int(blocked), user_id))
            self.journal.write(actor, "user", user_id, "блокировка" if blocked else "разблокировка", target.login)

    def set_role(self, actor: User, user_id: int, role: Role) -> None:
        self._require_admin(actor)
        if user_id == actor.id:
            raise ValidationError("Нельзя изменить роль собственной учётной записи.")
        target = self.get(user_id)
        if target.role == Role.ADMIN and role != Role.ADMIN:
            self._ensure_other_admin(target)
        with self.db.transaction() as con:
            con.execute("UPDATE users SET role = ? WHERE id = ?", (role.value, user_id))
            self.journal.write(actor, "user", user_id, "смена роли", f"{target.role.title} → {role.title}")
            self.journal.notify(user_id, f"Ваша роль изменена: {role.title}.")

    def create_by_admin(self, actor: User, login, password, last, first, middle, role: Role) -> User:
        self._require_admin(actor)
        with self.db.transaction():
            user = self._insert(login, password, last, first, middle, role, active=True)
            self.journal.write(actor, "user", user.id, "создание учётной записи", role.title)
        return user

    def reset_password(self, actor: User, user_id: int, new_password: str) -> None:
        self._require_admin(actor)
        self.validate_password(new_password)
        pwd_hash, salt = hash_password(new_password)
        with self.db.transaction() as con:
            con.execute("UPDATE users SET pwd_hash = ?, salt = ?, failed_attempts = 0, locked_until = NULL "
                        "WHERE id = ?", (pwd_hash, salt, user_id))
            self.journal.write(actor, "user", user_id, "сброс пароля")

"""Начальное заполнение базы: реальный справочник учебных аудиторий МГТУ и учебные пользователи.

Справочник аудиторий (data/rooms_mgtu.csv) подготовлен по выгрузке «Помещения» Электронного университета:
учебные аудитории, компьютерные классы, конференц-залы и переговорные корпусов ГУК, Т, Х, К, Э, М, Л.
Вместимость — число стульев из перечня ТСО, а если оно не указано — типовое значение для вида помещения.
Расписание занятий формируется условно (реальное загружается администратором из CSV).
"""
from __future__ import annotations

import csv
import os
import random
import sys
from datetime import date, timedelta

from .domain import BookingRequest, Role, User, ValidationError

ROOM_TYPES = ["Учебная аудитория", "Компьютерный класс", "Конференц-зал", "Переговорная"]
EQUIPMENT = ["Проектор", "Экран", "Интерактивная доска", "Маркерная доска", "Меловая доска", "Компьютеры",
             "TV-монитор", "Ноутбук", "Аудиосистема"]
EVENT_TYPES = ["Консультация", "Репетиция", "Заседание студсовета", "Защита работы", "Факультатив",
               "Собрание", "Прочее"]

# код, название, адрес (по данным ЭУ «Помещения»)
BUILDINGS = [
    ("ГУК", "Главный учебный корпус", "105005, Москва, 2-я Бауманская ул., д. 5"),
    ("Т", "Корпус «Технологический» (МНОК)", "105005, Москва, 2-я Бауманская ул., д. 5/10"),
    ("Х", "ХимЛаб", "105005, Москва, Бригадирский пер., д. 13, стр. 1"),
    ("К", "Конгресс-центр («Конгресс-холл»)", "105005, Москва, Бригадирский пер., д. 13"),
    ("Э", "Корпус «Энергомашиностроение»", "105005, Москва, Лефортовская наб., д. 1"),
    ("М", "Корпус «Специальное машиностроение»", "105005, Москва, Госпитальный пер., д. 10"),
    ("Л", "Учебно-лабораторный корпус (УЛК)", "105082, Москва, Рубцовская наб., д. 2/18"),
]

DEMO_USERS = [
    ("student", "Студент123", "Иванова", "Анна", "Сергеевна", Role.STUDENT),
    ("student2", "Студент123", "Петров", "Илья", "", Role.STUDENT),
    ("teacher", "Препод1234", "Смирнов", "Олег", "Петрович", Role.TEACHER),
]

# время пар МГТУ им. Н.Э. Баумана (то же, что параметр pairs в config.json); 3-я пара — вариант до обеда
PAIRS = [("08:30", "10:00"), ("10:10", "11:40"), ("11:50", "13:20"), ("14:05", "15:35"),
         ("15:55", "17:25"), ("17:35", "19:05"), ("19:15", "20:45")]
DISCIPLINES = ["Технология разработки программных систем", "Базы данных", "Математический анализ", "Физика",
               "Сети и телекоммуникации", "Схемотехника", "Теоретическая механика", "Инженерная графика",
               "Иностранный язык", "Философия", "Электротехника", "Сопротивление материалов", "Химия",
               "Программирование на основе классов и шаблонов", "Операционные системы"]
TEACHERS = ["Иванов И. И.", "Петрова Е. А.", "Сидоров К. В.", "Кузнецова М. Н.", "Орлов Д. С.", "Волкова Т. П.",
            "Лебедев А. Ю.", "Морозова Н. В.", "Соколов П. Р.", "Новикова О. Г."]


def data_path(name: str) -> str:
    """Путь к файлу данных пакета (в т. ч. в собранном PyInstaller дистрибутиве)."""
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return os.path.join(base, "bauman_space", "data", name)
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", name)


def read_rooms(path: str | None = None) -> list:
    """Строки справочника аудиторий: словари с ключами корпус, этаж, номер, тип, вместимость, оборудование,
    подразделение."""
    with open(path or data_path("rooms_mgtu.csv"), encoding="utf-8") as f:
        return list(csv.DictReader(f, delimiter=";"))


def seed_demo(core, admin: User, rnd_seed: int = 7, with_activity: bool = False) -> str:
    """Заполнить пустую базу справочником аудиторий МГТУ, справочниками и учебными пользователями.

    @param core фасад приложения
    @param admin администратор, от имени которого добавляются записи
    @param rnd_seed начальное значение генератора (для расписания и заявок)
    @param with_activity дополнительно сформировать расписание на 2 недели и несколько броней и заявок
    @return текст сообщения о результате
    """
    if core.catalog.room_count():
        raise ValidationError("Справочник аудиторий уже заполнен — начальные данные не загружаются.")
    with core.db.transaction():
        type_ids = {}
        for n in ROOM_TYPES:
            type_ids[n] = _ensure_item(core, admin, "room_types", n)
        eq_ids = {n: _ensure_item(core, admin, "equipment", n) for n in EQUIPMENT}
        for n in EVENT_TYPES:
            _ensure_item(core, admin, "event_types", n)
        existing = set(core.catalog.buildings())
        for code, name, address in BUILDINGS:
            if code not in existing:
                core.catalog.save_building(admin, None, code, name, address)
        count = 0
        for r in read_rooms():
            eq = [eq_ids[e] for e in r["оборудование"].split("; ") if e in eq_ids]
            dep = r["подразделение"]
            core.catalog.save_room(admin, None, r["корпус"], int(r["этаж"]), r["номер"], type_ids[r["тип"]],
                                   int(r["вместимость"]), False, dep, eq,
                                   requires_approval=bool(dep) and not dep.startswith("Учебное управление"))
            count += 1
    users = 0
    for login, pwd, last, first, middle, role in DEMO_USERS:
        try:
            core.auth.create_by_admin(admin, login, pwd, last, first, middle, role)
            users += 1
        except ValidationError:
            pass
    extra = seed_activity(core, admin, rnd_seed) if with_activity else ""
    return (f"Загружен справочник МГТУ: {len(BUILDINGS)} корпусов, {count} аудиторий, {len(ROOM_TYPES)} вида "
            f"помещений, {len(EQUIPMENT)} видов оборудования, {len(EVENT_TYPES)} типов мероприятий; "
            f"учебных пользователей: {users}.\n"
            f"{extra}Логины: student / Студент123, student2 / Студент123, teacher / Препод1234.")


def _ensure_item(core, admin, table: str, name: str) -> int:
    for r in core.catalog.items(table):
        if r["name"] == name:
            return r["id"]
    return core.catalog.add_item(admin, table, name)


def next_working_day(cfg, start: date, n: int = 1) -> date:
    """n-й рабочий день после даты start (с учётом выходных и праздников из конфигурации)."""
    d = start
    while n > 0:
        d += timedelta(days=1)
        if cfg.is_working_day(d):
            n -= 1
    return d


def seed_activity(core, admin: User, rnd_seed: int = 7) -> str:
    """Условное расписание занятий (с прошлой недели до конца семестра) и несколько броней —
    чтобы календари, отчёты и заявки не были пустыми."""
    import tempfile
    today = core.clock().date()
    monday = today - timedelta(days=today.weekday())
    rooms = [(r.building, r.number) for r in core.catalog.rooms()
             if r.type_name in ("Учебная аудитория", "Компьютерный класс")]
    fd, path = tempfile.mkstemp(suffix=".csv")
    os.close(fd)
    last = max(core.cfg.semester_last_day(), monday + timedelta(days=13))
    imported, chunk = 0, monday - timedelta(days=7)
    try:
        # файлами по 3 недели (ограничение импорта — 20 000 строк); сетка занятий одна и та же (тот же rnd_seed)
        while chunk <= last:
            write_sample_schedule(path, chunk, rooms=rooms, cfg=core.cfg, rnd_seed=rnd_seed, busy=0.6,
                                  end=min(last, chunk + timedelta(days=20)), alternate=0.35)
            imported += core.importer.run(admin, path).accepted
            chunk += timedelta(days=21)
    finally:
        os.remove(path)
    users = {u.login: u for u in core.auth.list_users()}
    event = {r["name"]: r["id"] for r in core.catalog.items("event_types")}
    plan = [  # (логин, через сколько рабочих дней, начало, конец, мероприятие, участников, корпус)
        ("teacher", 1, "14:05", "15:35", "Консультация", 25, "ГУК"),
        ("teacher", 2, "17:35", "19:05", "Факультатив", 20, "Л"),
        ("student", 1, "15:55", "17:25", "Репетиция", 10, "ГУК"),
        ("student", 3, "17:35", "19:05", "Заседание студсовета", 15, "К"),
        ("student2", 2, "12:25", "13:55", "Защита работы", 8, "Т"),
    ]
    made = 0
    for login, days, start, end, ev, n, building in plan:
        user = users.get(login)
        if user is None:
            continue
        day = next_working_day(core.cfg, today, days)
        free = core.bookings.search_free(day, start, end, participants=n, building=building)
        if not free:
            continue
        try:
            core.bookings.create(user, BookingRequest(free[0].id, day, start, end, n, event[ev],
                                                      comment="Учебная запись для демонстрации"))
            made += 1
        except ValidationError:
            pass
    return (f"Сформировано условное расписание до {last:%d.%m.%Y}: {imported} занятий; "
            f"создано броней и заявок: {made}.\n")


def write_sample_schedule(path: str, start: date, weeks: int = 2, rooms=None, cfg=None, rnd_seed: int = 1,
                          busy: float = 1.0, pairs_per_day: int = 2, end: date | None = None,
                          alternate: float = 0.0) -> int:
    """Сформировать CSV-файл расписания (формат импорта) по реальным парам МГТУ.

    Расписание устроено как настоящее: у каждой аудитории своя сетка занятий на неделю, которая
    повторяется каждую неделю; часть занятий идёт только по числителю или только по знаменателю.
    Для аудиторий корпусов Т, Х, К и Южного крыла ГУК колонка «корпус» оставляется пустой —
    корпус определяется программой по букве в номере.
    @param path файл CSV
    @param start первый день
    @param weeks число недель (если не задан последний день end)
    @param rooms список (корпус, номер); по умолчанию — аудитории справочника МГТУ
    @param cfg конфигурация (выходные, праздники, числитель/знаменатель); без неё пропускаются воскресенья
    @param busy доля дней недели, в которые в аудитории есть занятия
    @param pairs_per_day число пар в такой день
    @param end последний день (включительно), например конец семестра
    @param alternate доля занятий только по числителю или только по знаменателю
    @return число строк с занятиями
    """
    rnd = random.Random(rnd_seed)
    if rooms is None:
        lesson_types = ("Учебная аудитория", "Компьютерный класс")
        rooms = [(r["корпус"], r["номер"]) for r in read_rooms() if r["тип"] in lesson_types]
    last = end or start + timedelta(days=weeks * 7 - 1)
    # недельная сетка: (корпус для файла, номер) -> день недели -> [(начало, конец, неделя, дисциплина, преподаватель)]
    grid = {}
    for building, number in rooms:
        low = number.lower()
        show = "" if (low[-1:] in "тхю" or low.startswith("к")) and building != "Л" else building
        days = {}
        for wd in range(6):
            if rnd.random() > busy:
                continue
            lessons = []
            for s, e in rnd.sample(PAIRS, pairs_per_day):
                week = rnd.choice(("числитель", "знаменатель")) if rnd.random() < alternate else ""
                lessons.append((s, e, week, rnd.choice(DISCIPLINES), rnd.choice(TEACHERS)))
            days[wd] = sorted(lessons)
        grid[(show, number)] = days
    lines = ["дата;время начала;время окончания;корпус;номер аудитории;дисциплина;преподаватель"]
    d = start
    while d <= last:
        working = cfg.is_working_day(d) if cfg is not None else d.weekday() < 6
        if working:
            if cfg is not None:
                kind = cfg.week_kind(d)
            else:
                kind = "числитель" if (d - start).days // 7 % 2 == 0 else "знаменатель"
            for (show, number), days in grid.items():
                for s, e, week, subject, teacher in days.get(d.weekday(), ()):
                    if not week or week == kind:
                        lines.append(f"{d:%d.%m.%Y};{s};{e};{show};{number};{subject};{teacher}")
        d += timedelta(days=1)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return len(lines) - 1

"""Отчёты о загрузке аудиторий и экспорт в CSV/XLSX (п. 4.1.1.4, подпункт 7)."""
from __future__ import annotations

from datetime import date, timedelta

from ..config import Config
from ..database import Database
from ..domain import STATUS_TITLES, Status, ValidationError

GROUPINGS = {
    "room": "по аудитории",
    "building": "по корпусу",
    "room_type": "по типу помещения",
    "day": "по дню",
    "week": "по неделе",
    "month": "по месяцу",
}
MAX_PERIOD_DAYS = 366


class ReportService:
    def __init__(self, db: Database, cfg: Config):
        self.db = db
        self.cfg = cfg

    def _frame(self, table: str, date_from: date, date_to: date, extra: str = ""):
        import pandas as pd
        start_col = "occ_start" if table == "bookings" else "start_dt"
        sql = (f"SELECT x.room_id, x.{start_col} AS start_dt, x.end_dt, r.building, "
               f"r.number AS room, COALESCE(t.name, 'без типа') AS room_type "
               f"FROM {table} x JOIN rooms r ON r.id = x.room_id "
               f"LEFT JOIN room_types t ON t.id = r.type_id "
               f"WHERE x.{start_col} >= ? AND x.{start_col} < ? {extra}")
        rows = self.db.query(sql, (date_from.isoformat(), (date_to + timedelta(days=1)).isoformat()))
        df = pd.DataFrame([dict(r) for r in rows],
                          columns=["room_id", "start_dt", "end_dt", "building", "room", "room_type"])
        if len(df):
            df["start_dt"] = pd.to_datetime(df["start_dt"])
            df["end_dt"] = pd.to_datetime(df["end_dt"])
            df["hours"] = (df["end_dt"] - df["start_dt"]).dt.total_seconds() / 3600
        else:
            df["hours"] = []
        return df

    def load_report(self, date_from: date, date_to: date, grouping: str):
        """Таблица загрузки: число броней, часы по броням и расписанию, доступные часы, загрузка, %.

        @param date_from начало периода
        @param date_to конец периода
        @param grouping ключ из GROUPINGS
        @return pandas.DataFrame с колонками отчёта
        """
        import pandas as pd
        if grouping not in GROUPINGS:
            raise ValidationError("Неизвестный тип группировки.")
        if date_to < date_from:
            raise ValidationError("Дата окончания периода раньше даты начала.")
        if (date_to - date_from).days + 1 > MAX_PERIOD_DAYS:
            raise ValidationError("Период отчёта — не более одного года.")
        bookings = self._frame("bookings", date_from, date_to,
                               "AND x.is_deleted = 0 AND x.status IN ('approved','completed')")
        schedule = self._frame("schedule", date_from, date_to)
        rooms = pd.DataFrame([dict(r) for r in self.db.query(
            "SELECT r.id AS room_id, r.building, r.number AS room, COALESCE(t.name,'без типа') AS room_type "
            "FROM rooms r LEFT JOIN room_types t ON t.id = r.type_id")],
            columns=["room_id", "building", "room", "room_type"])
        day_hours = (self.cfg.work_end_min - self.cfg.work_start_min) / 60
        days = [d for d in pd.date_range(date_from, date_to, freq="D") if self.cfg.is_working_day(d.date())]
        if not days:
            raise ValidationError("В выбранном периоде нет рабочих дней.")

        def key_of(df):
            if grouping == "room":
                return df["building"] + ", ауд. " + df["room"]
            if grouping == "building":
                return df["building"]
            if grouping == "room_type":
                return df["room_type"]
            dt = df["start_dt"]
            if grouping == "day":
                return dt.dt.strftime("%Y-%m-%d")
            if grouping == "week":
                iso = dt.dt.isocalendar()
                return iso["year"].astype(str) + "-W" + iso["week"].astype(str).str.zfill(2)
            return dt.dt.strftime("%Y-%m")

        # доступные часы по группам
        if grouping in ("room", "building", "room_type"):
            if len(rooms) == 0:
                avail = pd.Series(dtype=float)
            else:
                avail = rooms.assign(k=key_of(rooms)).groupby("k").size() * day_hours * len(days)
        else:
            cal = pd.DataFrame({"start_dt": pd.to_datetime(days)})
            avail = cal.assign(k=key_of(cal)).groupby("k").size() * day_hours * len(rooms)

        def agg(df, name):
            if len(df) == 0:
                return pd.DataFrame(columns=[f"{name}_cnt", f"{name}_h"])
            g = df.assign(k=key_of(df)).groupby("k")["hours"]
            return pd.DataFrame({f"{name}_cnt": g.size(), f"{name}_h": g.sum()})

        res = pd.DataFrame({"avail": avail}).join(agg(bookings, "b"), how="outer") \
            .join(agg(schedule, "s"), how="outer").fillna(0)
        res["busy"] = res["b_h"] + res["s_h"]
        res["load"] = (res["busy"] / res["avail"].where(res["avail"] > 0) * 100).fillna(0).round(1)
        res = res.reset_index().rename(columns={"index": "k"})
        out = pd.DataFrame({
            GROUPINGS[grouping].replace("по ", "").capitalize(): res["k"],
            "Число броней": res["b_cnt"].astype(int),
            "Часы по броням": res["b_h"].round(2),
            "Занятий по расписанию": res["s_cnt"].astype(int),
            "Часы по расписанию": res["s_h"].round(2),
            "Доступно часов": res["avail"].round(2),
            "Загрузка, %": res["load"],
        }).sort_values(by=GROUPINGS[grouping].replace("по ", "").capitalize()).reset_index(drop=True)
        return out

    def bookings_frame(self, rows):
        """Список броней для экспорта."""
        import pandas as pd
        data = [{
            "№": r["id"],
            "Корпус": r["building"],
            "Аудитория": r["room_number"],
            "Дата": r["start_dt"][:10],
            "Начало": r["start_dt"][11:],
            "Окончание": r["end_dt"][11:],
            "Подготовка": "да" if r["prep"] else "нет",
            "Участников": r["participants"],
            "Тип мероприятия": r["event_type"],
            "Автор": f"{r['last_name']} {r['first_name']}",
            "Статус": STATUS_TITLES[Status(r["status"])],
            "Причина отклонения": r["reject_reason"],
            "Комментарий": r["comment"],
        } for r in rows]
        return pd.DataFrame(data, columns=["№", "Корпус", "Аудитория", "Дата", "Начало", "Окончание",
                                           "Подготовка", "Участников", "Тип мероприятия", "Автор", "Статус",
                                           "Причина отклонения", "Комментарий"])

    @staticmethod
    def export(df, path: str, title: str = "Отчёт") -> None:
        """Экспорт в CSV (UTF-8, «;») или XLSX — по расширению файла.

        @param df таблица
        @param path путь к файлу .csv или .xlsx
        @param title имя листа XLSX
        """
        if path.lower().endswith(".xlsx"):
            import pandas as pd
            from openpyxl.styles import Font, PatternFill
            from openpyxl.utils import get_column_letter
            with pd.ExcelWriter(path, engine="openpyxl") as xw:
                df.to_excel(xw, index=False, sheet_name=title[:31])
                ws = xw.sheets[title[:31]]
                for cell in ws[1]:
                    cell.font = Font(bold=True)
                    cell.fill = PatternFill("solid", fgColor="DDEBF7")
                for i, col in enumerate(df.columns, start=1):
                    width = max([len(str(col))] + [len(str(v)) for v in df[col].head(500)]) + 2
                    ws.column_dimensions[get_column_letter(i)].width = min(width, 60)
                ws.freeze_panes = "A2"
        elif path.lower().endswith(".csv"):
            df.to_csv(path, sep=";", index=False, encoding="utf-8-sig")
        else:
            raise ValidationError("Поддерживаются форматы CSV и XLSX.")

    def archive(self, path: str) -> tuple:
        """Архив журнала броней и журнала изменений в XLSX (п. 4.3.2 ТЗ).

        В архив попадают все брони, включая отменённые и удалённые.
        @param path путь к файлу .xlsx
        @return (число броней, число записей журнала)
        """
        import pandas as pd
        if not path.lower().endswith(".xlsx"):
            raise ValidationError("Архив сохраняется в формате XLSX.")
        rows = self.db.query(
            "SELECT b.*, r.building, r.number AS room_number, u.login, u.last_name, u.first_name, "
            "COALESCE(e.name, '') AS event_type FROM bookings b JOIN rooms r ON r.id = b.room_id "
            "JOIN users u ON u.id = b.user_id LEFT JOIN event_types e ON e.id = b.event_type_id ORDER BY b.start_dt")
        bookings = self.bookings_frame(rows)
        bookings["Удалена"] = ["да" if r["is_deleted"] else "" for r in rows]
        audit = pd.DataFrame([dict(r) for r in self.db.query("SELECT * FROM audit ORDER BY id")],
                             columns=["id", "ts", "user_id", "user_login", "entity", "entity_id", "action", "details"])
        audit.columns = ["№", "Время", "id пользователя", "Пользователь", "Объект", "id объекта", "Действие",
                         "Подробности"]
        with pd.ExcelWriter(path, engine="openpyxl") as xw:
            bookings.to_excel(xw, index=False, sheet_name="Брони")
            audit.to_excel(xw, index=False, sheet_name="Журнал изменений")
        return len(bookings), len(audit)

    def export_week(self, path: str, room, monday: date, items: list) -> None:
        """Расписание аудитории на неделю в XLSX, подготовленное к печати на листе А4 (альбомная ориентация).

        @param path путь к файлу .xlsx
        @param room аудитория (Room)
        @param monday первый день недели
        @param items интервалы занятости из BookingService.occupancy(): (room_id, начало, конец, вид, подпись)
        """
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
        from openpyxl.utils import get_column_letter

        if not path.lower().endswith(".xlsx"):
            raise ValidationError("Расписание для печати сохраняется в формате XLSX.")
        step = 15
        ws_start, ws_end = self.cfg.work_start_min, self.cfg.work_end_min
        nrows = (ws_end - ws_start) // step
        days = [monday + timedelta(days=i) for i in range(7)]
        names = ["Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье"]
        colors = {"schedule": "BDD7EE", "block": "D9D9D9", "booking": "C6EFCE", "pending": "FFE699"}
        thin = Side(style="thin", color="999999")
        border = Border(left=thin, right=thin, top=thin, bottom=thin)
        wb = Workbook()
        ws = wb.active
        ws.title = "Неделя"
        ws["A1"] = (f"Аудитория {room.number}, корпус {room.building} ({room.type_name or 'без типа'}, "
                    f"{room.capacity} мест) — неделя {days[0]:%d.%m.%Y} – {days[-1]:%d.%m.%Y}")
        ws["A1"].font = Font(bold=True, size=13)
        ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=8)
        head = 3
        ws.cell(head, 1, "Время").font = Font(bold=True)
        for j, d in enumerate(days, start=2):
            off = self.cfg.day_off_reason(d)
            c = ws.cell(head, j, f"{names[d.weekday()]}\n{d:%d.%m}" + ("\nнерабочий день" if off else ""))
            c.font = Font(bold=True)
            c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            if off:
                c.fill = PatternFill("solid", fgColor="EEEEEE")
        ws.row_dimensions[head].height = 42
        for i in range(nrows):
            m = ws_start + i * step
            row = head + 1 + i
            ws.row_dimensions[row].height = 12
            if m % 60 == 0 or m % 30 == 0:
                ws.cell(row, 1, f"{m // 60:02d}:{m % 60:02d}").font = Font(size=8)
            for j in range(1, 9):
                ws.cell(row, j).border = border
        ws.column_dimensions["A"].width = 8
        for j in range(2, 9):
            ws.column_dimensions[get_column_letter(j)].width = 24
        used: dict = {}
        for _rid, s, e, kind, text in sorted(items, key=lambda x: x[1]):
            if not monday <= s.date() <= days[-1]:
                continue
            col = 2 + (s.date() - monday).days
            s_min = s.hour * 60 + s.minute
            e_min = e.hour * 60 + e.minute if e.date() == s.date() else 24 * 60
            r1 = max(0, (s_min - ws_start) // step)
            r2 = min(nrows, -(-(e_min - ws_start) // step))  # округление вверх
            if r2 <= r1:
                continue
            cells = [(head + 1 + r, col) for r in range(r1, r2)]
            label = f"{s:%H:%M}–{e:%H:%M} {text}"
            fill = PatternFill("solid", fgColor=colors.get(kind, "FFFFFF"))
            if any(c in used for c in cells):  # наложение — без объединения ячеек, дописываем подпись
                top = used.get(cells[0], cells[0])
                cell = ws.cell(*top)
                cell.value = f"{cell.value}\n{label}" if cell.value else label
                for c in cells:
                    if c not in used:
                        ws.cell(*c).fill = fill
                continue
            for c in cells:
                used[c] = cells[0]
                ws.cell(*c).fill = fill
            ws.merge_cells(start_row=cells[0][0], start_column=col, end_row=cells[-1][0], end_column=col)
            cell = ws.cell(*cells[0])
            cell.value = label
            cell.alignment = Alignment(vertical="top", wrap_text=True)
            cell.font = Font(size=8)
        legend = head + nrows + 2
        for k, (kind, title) in enumerate((("schedule", "занятие по расписанию"), ("booking", "подтверждённая бронь"),
                                           ("pending", "заявка на согласовании"), ("block", "блокировка"))):
            c = ws.cell(legend, 2 + k, title)
            c.fill = PatternFill("solid", fgColor=colors[kind])
            c.font = Font(size=8)
            c.alignment = Alignment(horizontal="center")
        ws.page_setup.orientation = "landscape"
        ws.page_setup.paperSize = ws.PAPERSIZE_A4
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 1
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.print_area = f"A1:H{legend}"
        ws.page_margins.left = ws.page_margins.right = 0.4
        ws.page_margins.top = ws.page_margins.bottom = 0.5
        ws.print_options.horizontalCentered = True
        wb.save(path)

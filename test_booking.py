"""Изолированные проверки BaumanSpace. База и настройки удаляются после каждого теста."""
import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
from datetime import datetime, date
from dataclasses import replace
from bauman_space.core import AppCore, load_config
from bauman_space.demo import seed_demo
from bauman_space.domain import Role, BookingRequest, Recurrence, ValidationError, AccessError
from bauman_space.services.booking import series_dates

class TestBooking(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)
        self.now = datetime(2026, 12, 19, 8)
        self.c = c = AppCore(load_config(base_dir=folder.name), clock=lambda: self.now, log=False)
        self.addCleanup(c.db.close)
        self.a = c.auth.create_first_admin("testadmin", "Example_123", "Петров", "Иван")
        seed_demo(c, self.a)
        self.s = next(u for u in c.auth.list_users() if u.role == Role.STUDENT)
        self.t = next(u for u in c.auth.list_users() if u.role == Role.TEACHER)
        self.r = c.catalog.room(c.catalog.resolve_room("ГУК", "232"))
        self.ev = c.db.scalar("SELECT id FROM event_types WHERE name='Консультация'")
        self.d = date(2026, 12, 21)
        self.q = BookingRequest(self.r.id, self.d, "10:00", "11:00", 20, self.ev)
        self.b = c.bookings

    def resize(self, n):
        r = self.r
        self.c.catalog.save_room(self.a, r.id, r.building, r.floor, r.number, r.type_id,
                                 n, r.accessible, r.department, self.c.catalog.room_equipment_ids(r.id),
                                 r.requires_approval)

    def test_capacity_recheck(self):
        i = self.b.create(self.s, self.q)[0]
        for n in (10, 19):
            self.resize(n)
            with self.assertRaisesRegex(ValidationError, "Вместимость"):
                self.b.approve(self.a, i)
            self.assertEqual(self.b.get(i)["status"], "pending")
            self.assertTrue(self.b.problems(i))
        self.resize(20)
        self.b.approve(self.a, i)
        self.assertEqual(self.b.get(i)["status"], "approved")
        self.b.cancel(self.s, i)
        self.resize(21)
        i = self.b.create(self.s, self.q)[0]
        self.b.approve(self.a, i)
        self.assertEqual(self.b.get(i)["status"], "approved")

    def test_revision_and_draft(self):
        for draft in (True, False):
            i = self.b.create(self.s, self.q, as_draft=draft)[0]
            if not draft:
                self.b.return_for_revision(self.a, i, "Проверьте число мест")
            self.resize(19)
            with self.assertRaises(ValidationError):
                self.b.submit_draft(self.s, i)
            self.assertEqual(self.b.get(i)["status"], "draft" if draft else "returned")
            self.resize(30)
            self.assertEqual(self.b.submit_draft(self.s, i).value, "pending")

    def test_time_bounds(self):
        self.b.create(self.t, self.q)
        for start, end, prep, bad in [
                ("09:00","10:00",False,False), ("11:00","12:00",False,False),
                ("11:00","12:00",True,True), ("10:55","11:05",False,True),
                ("09:00","12:00",False,True), ("10:00","11:00",False,True)]:
            check = self.b.check_series(self.s, replace(self.q,start=start,end=end,prep=prep))
            self.assertEqual(bool(check.conflicts), bad)

    def test_paths(self):
        # Один запрос, три поочерёдно добавленных источника занятости.
        x, y = datetime(2026,12,21,10), datetime(2026,12,21,11)
        def check(skip=None):
            return self.b.conflicts(self.r.id, x, y, exclude_id=skip)
        self.assertEqual(check(), [])
        i = self.b.create(self.t, self.q)[0]
        self.assertEqual(len(check()), 1)
        self.assertEqual(check(i), [])
        self.c.catalog.add_block(self.a, self.r.id, x, y, "Ремонт")
        self.assertEqual(len(check(i)), 1)
        self.c.db.con.execute("INSERT INTO schedule(room_id,start_dt,end_dt) VALUES (?,?,?)",
                              (self.r.id, "2026-12-21 10:00", "2026-12-21 11:00"))
        self.assertEqual(len(check()), 3)
        self.assertEqual(len(check(i)), 2)

    def test_pending_collision(self):
        i, j = [self.b.create(self.s, self.q)[0] for _ in range(2)]
        self.b.approve(self.a, i)
        with self.assertRaises(ValidationError):
            self.b.approve(self.a, j)
        self.assertEqual(self.b.get(j)["status"], "pending")

    def test_authorization(self):
        i = self.b.create(self.s, self.q)[0]
        with self.assertRaises(AccessError):
            self.b.approve(self.t, i)
        with self.assertRaises(AccessError):
            self.b.cancel(self.t, i)
        self.assertEqual(self.b.get(i)["status"], "pending")

    def test_teacher(self):
        room = next(r for r in self.c.catalog.rooms() if r.requires_approval)
        for rid, state in [(self.r.id, "approved"), (room.id, "pending")]:
            i = self.b.create(self.t, replace(self.q,room_id=rid,participants=1))[0]
            self.assertEqual(self.b.get(i)["status"], state)

    def test_interval_and_input(self):
        for args in [dict(start="10:03"),dict(start="08:00",prep=True),dict(end="10:00"),
                     dict(participants=31),dict(participants=0),dict(day=date(2026,12,20)),
                     dict(comment="х"*501),dict(event_type_id=None)]:
            with self.subTest(args=args), self.assertRaises(ValidationError):
                self.b.create(self.s,replace(self.q,**args))
        self.assertEqual(self.b.active_count(self.s.id), 0)

    def test_series_rollback(self):
        self.c.catalog.add_block(self.a,self.r.id,datetime(2026,12,28,10),datetime(2026,12,28,12),"Ремонт")
        q = replace(self.q,recurrence=Recurrence.WEEKLY,repeats=2)
        result = self.b.check_series(self.s, q)
        self.assertEqual(result.ok_dates, [self.d])
        self.assertEqual(result.conflicts[0].day,date(2026,12,28))
        with self.assertRaises(ValidationError):
            self.b.create(self.s, q)
        self.assertEqual(self.b.active_count(self.s.id),0)
        self.assertEqual(len(self.b.create(self.s,q,result.ok_dates)),1)

    def test_weeks(self):
        self.assertEqual(series_dates(self.d,Recurrence.EVEN_WEEKS,2,self.c.cfg.study_week),
                         [date(2026,12,28), date(2027,1,11)])

    def test_cancellation(self):
        i = self.b.create(self.s, self.q)[0]
        self.now = datetime(2026,12,21,8,1)
        with self.assertRaises(ValidationError):
            self.b.cancel(self.s, i)
        self.now = datetime(2026,12,21,8)
        self.b.cancel(self.s, i)
        self.assertEqual(self.b.get(i)["status"], "cancelled")

    def test_equipment(self):
        i = self.b.create(self.s, self.q)[0]
        eq = self.c.equipment
        items = {eq.missing_equipment(self.r.id)[0]["id"]:1}
        k = eq.create(self.s, i, items)
        with self.assertRaises(ValidationError):
            eq.create(self.s, i, items)
        eq.approve(self.a,k)
        with self.assertRaises(ValidationError):
            eq.create(self.s, i, items)
        self.b.cancel(self.s,i)
        self.assertEqual(eq.get(k)["status"], "cancelled")

    def test_import(self):
        p = self.path / "schedule.csv"
        header = "дата;время начала;время окончания;корпус;номер аудитории;дисциплина;преподаватель"
        row = "21.12.2026;10:00;11:00;ГУК;232;Алгебра;Иванов"
        p.write_text("\n".join([header,row,row,row.replace("10:00","11:20")]), encoding="cp1251")
        result = self.c.importer.run(self.a,str(p))
        self.assertEqual((result.accepted,result.rejected_count),(1,2))
        self.assertEqual(self.c.importer.run(self.a,str(p)).accepted,0)

    def test_restore(self):
        p = str(self.path / "backup.db")
        self.c.backup.create(self.a,p)
        self.b.create(self.s,self.q)
        self.c.backup.restore(self.a,p)
        self.assertEqual(self.b.active_count(self.s.id),0)
        self.assertEqual(self.c.backup.check_integrity(),[])

if __name__ == "__main__":
    unittest.main()

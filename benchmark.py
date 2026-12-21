"""Локальный замер без интерфейса. Запуск из каталога с пакетом bauman_space."""
import csv
import platform
import tempfile
import statistics
import time
from pathlib import Path
from datetime import datetime, date, timedelta
from dataclasses import replace
import pandas
import openpyxl
from bauman_space.core import AppCore,load_config
from bauman_space.domain import BookingRequest,Recurrence
from bauman_space.demo import seed_demo

def bench(count):
    with tempfile.TemporaryDirectory() as folder:
        c = AppCore(load_config(base_dir=folder), clock=lambda: datetime(2026,12,19,8), log=False)
        a = c.auth.create_first_admin("admin","Sample123","Петров","Иван")
        seed_demo(c,a)
        db = c.db
        with db.transaction() as con:
            con.execute("DELETE FROM rooms WHERE id>?",(count,))
            rooms = db.query("SELECT id,building,number FROM rooms ORDER BY id")
            assert len(rooms)==count
            # Синтетические строки справочника без входа в систему.
            con.executemany("INSERT INTO users(login,pwd_hash,salt,last_name,first_name,role,created_at) "
                            "VALUES (?,'','','Иванов','Пётр','student','2026-01-01 08:00')",
                            [(f"sample{i}",) for i in range(5000-len(c.auth.list_users()))])
            days = [date(2026,1,1)+timedelta(days=i) for i in range(330)]
            days = [d for d in days if c.cfg.is_working_day(d)]
            data=[]
            for j in range(20000):
                d = days[j//count].isoformat()
                data.append((rooms[j%count][0],1+j%5000,d+' 10:00',d+' 11:00',d+' 10:00'))
            con.executemany("INSERT INTO bookings(room_id,user_id,start_dt,end_dt,occ_start,participants,status,created_at,updated_at) "
                            "VALUES (?,?,?,?,?,1,'completed','2026-01-01 08:00','2026-01-01 08:00')",data)
        assert [db.scalar("SELECT count(*) FROM "+t) for t in ("rooms","users","bookings")]==[count,5000,20000]
        day=date(2027,1,13)
        q=BookingRequest(rooms[0][0],day,"10:10","11:40",1,db.scalar("select min(id) from event_types"))
        file=Path(folder)/"schedule.csv"
        with file.open("w",encoding="utf-8",newline="") as out:
            w=csv.writer(out,delimiter=";")
            w.writerow(["дата","время начала","время окончания","корпус","номер аудитории","дисциплина","преподаватель"])
            for i in range(20000):
                _,building,room=rooms[i%count]
                w.writerow([days[i//count],"12:25","13:55",building,room,"Физика","Петров"])
        def timed(name,call,check,reset=lambda:None):
            ts=[]
            for _ in range(3):
                start=time.perf_counter()
                res=call()
                ts.append((time.perf_counter()-start)*1000)
                assert check(res)
                reset()
            print(count,name,*[f'{t:.3f}' for t in ts],f'{statistics.median(ts):.3f}',sep=';')
        def clear():
            db.con.execute("delete from bookings where id>20000")
        timed("search",lambda:c.bookings.search_free(day,q.start,q.end),lambda r:len(r)==count)
        for k in (1,16):
            req=q if k==1 else replace(q,recurrence=Recurrence.WEEKLY,repeats=k)
            timed("create"+str(k),lambda:c.bookings.create(a,req),lambda ids:len(ids)==k,clear)
        timed("import",lambda:c.importer.run(a,str(file)),lambda r:r.accepted==20000,lambda:db.con.execute("delete from schedule"))
        assert c.importer.run(a,str(file)).accepted==20000
        timed("report",lambda:c.reports.load_report(date(2026,1,1),date(2026,12,31),"room"),
              lambda df:df["Число броней"].sum()==20000 and df["Занятий по расписанию"].sum()==20000)
        db.close()

if __name__=="__main__":
    print("ОС",platform.system(),"Python",platform.python_version(),"pandas",pandas.__version__,"openpyxl",openpyxl.__version__)
    print("аудитории;операция;мс 1;мс 2;мс 3;медиана, мс")
    for n in (200,521):
        bench(n)

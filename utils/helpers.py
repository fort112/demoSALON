from __future__ import annotations
import datetime as dt
import secrets

def to_date_label(d: dt.date) -> str:
    weekday = ["Пн","Вт","Ср","Чт","Пт","Сб","Вс"][d.weekday()]
    return f"{d:%d.%m} ({weekday})"

def dt_to_iso(x: dt.datetime) -> str:
    return x.strftime("%Y-%m-%d %H:%M")

def iso_to_dt(s: str) -> dt.datetime:
    return dt.datetime.strptime(s, "%Y-%m-%d %H:%M")

def parse_hhmm(s: str) -> dt.time:
    h, m = s.split(":")
    return dt.time(int(h), int(m))

def gen_ref_code() -> str:
    return secrets.token_hex(4)

from __future__ import annotations
import os
from dataclasses import dataclass
from dotenv import load_dotenv

load_dotenv()

def _parse_admin_ids(s: str | None) -> set[int]:
    if not s:
        return set()
    out: set[int] = set()
    for part in s.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            out.add(int(part))
        except ValueError:
            pass
    return out

@dataclass(frozen=True)
class Config:
    bot_token: str
    admin_ids: set[int]
    timezone: str
    db_path: str
    log_path: str
    master_name: str
    master_address: str
    master_map_url: str
    master_working_hours: str
    master_contact: str

def load_config() -> Config:
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token:
        raise RuntimeError("BOT_TOKEN is empty. Put it into .env")
    return Config(
        bot_token=token,
        admin_ids=_parse_admin_ids(os.getenv("ADMIN_IDS")),
        timezone=os.getenv("TIMEZONE", "Europe/Moscow"),
        db_path=os.getenv("DB_PATH", "data/database.db"),
        log_path=os.getenv("LOG_PATH", "logs/bot.log"),
        master_name=os.getenv("MASTER_NAME", "Анна"),
        master_address=os.getenv("MASTER_ADDRESS", "Адрес не указан"),
        master_map_url=os.getenv("MASTER_MAP_URL", ""),
        master_working_hours=os.getenv("MASTER_WORKING_HOURS", "График не указан"),
        master_contact=os.getenv("MASTER_CONTACT", ""),
    )

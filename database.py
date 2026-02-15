from __future__ import annotations

import os
import aiosqlite
from typing import Optional, Any, Iterable


SCHEMA_SQL = """PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    telegram_id INTEGER UNIQUE,
    full_name TEXT,
    phone TEXT,
    rating INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'novice',
    ref_code TEXT UNIQUE,
    blocked_until TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_users_telegram_id ON users(telegram_id);

CREATE TABLE IF NOT EXISTS services (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    category TEXT,
    price INTEGER NOT NULL,
    duration_min INTEGER NOT NULL,
    description TEXT,
    is_active INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_services_active ON services(is_active);

CREATE TABLE IF NOT EXISTS schedule (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day_of_week INTEGER NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    is_working INTEGER NOT NULL DEFAULT 1
);


CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);


CREATE TABLE IF NOT EXISTS appointments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    service_id INTEGER NOT NULL,
    start_dt TEXT NOT NULL,
    end_dt TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', -- pending/confirmed/completed/cancelled/no_show
    notes TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    confirm_deadline TEXT,
    cancel_deadline TEXT,
    reschedule_count INTEGER NOT NULL DEFAULT 0,
    cancelled_by TEXT,
    cancel_reason TEXT,
    FOREIGN KEY (user_id) REFERENCES users(id),
    FOREIGN KEY (service_id) REFERENCES services(id)
);
CREATE INDEX IF NOT EXISTS idx_appt_start ON appointments(start_dt);
CREATE INDEX IF NOT EXISTS idx_appt_status ON appointments(status);


CREATE TABLE IF NOT EXISTS move_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    appt_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    new_start_dt TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', -- pending/approved/declined
    client_msg_id INTEGER,
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
    decided_at TEXT,
    FOREIGN KEY (appt_id) REFERENCES appointments(id),
    FOREIGN KEY (user_id) REFERENCES users(id)
);
CREATE INDEX IF NOT EXISTS idx_move_req_appt ON move_requests(appt_id);
CREATE INDEX IF NOT EXISTS idx_move_req_status ON move_requests(status);

CREATE TABLE IF NOT EXISTS portfolio (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_id TEXT NOT NULL,
    caption TEXT,
    category TEXT,
    likes INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS referrals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    referrer_id INTEGER NOT NULL,
    referred_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    bonus_given INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (referrer_id) REFERENCES users(id),
    FOREIGN KEY (referred_id) REFERENCES users(id)
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_referrals_pair ON referrals(referrer_id, referred_id);

CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    appointment_id INTEGER,
    user_id INTEGER,
    target TEXT NOT NULL,         -- client/master
    kind TEXT NOT NULL,
    run_at TEXT NOT NULL,
    payload_json TEXT,
    status TEXT NOT NULL DEFAULT 'pending', -- pending/sent/failed/cancelled
    tries INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_notif_run ON notifications(run_at, status);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor TEXT NOT NULL,          -- client/master/system
    actor_telegram_id INTEGER,
    action TEXT NOT NULL,
    entity_type TEXT,
    entity_id INTEGER,
    details_json TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


class Database:
    def __init__(self, db_path: str):
        self.db_path = db_path
        self._conn: Optional[aiosqlite.Connection] = None

    async def connect(self) -> None:
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._conn = await aiosqlite.connect(self.db_path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA foreign_keys = ON;")
        await self._conn.commit()

        # migrate: add client_msg_id to move_requests (if older db)
        try:
            await self._conn.execute("ALTER TABLE move_requests ADD COLUMN client_msg_id INTEGER")
            await self._conn.commit()
        except Exception:
            pass


    async def close(self) -> None:
        if self._conn:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if not self._conn:
            raise RuntimeError("DB is not connected")
        return self._conn

    async def init_schema(self) -> None:
        await self.conn.executescript(SCHEMA_SQL)
        await self.conn.commit()
        await self._migrate_users_nullable_telegram_id()

    async def _migrate_users_nullable_telegram_id(self) -> None:
        # Старые версии схемы делали users.telegram_id NOT NULL.
        # Для админской записи по телефону (без Telegram ID) нам нужен NULL.
        try:
            rows = await self.fetchall("PRAGMA table_info(users)")
            cols = {r["name"]: r for r in rows}
            tg = cols.get("telegram_id")
            # PRAGMA table_info: notnull=1 если NOT NULL
            if not tg or int(tg["notnull"]) == 0:
                return
        except Exception:
            return

        await self.conn.execute("PRAGMA foreign_keys = OFF;")
        try:
            await self.conn.execute("BEGIN;")
            await self.conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users_new (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    telegram_id INTEGER UNIQUE,
                    full_name TEXT,
                    phone TEXT,
                    rating INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'novice',
                    ref_code TEXT UNIQUE,
                    blocked_until TEXT,
                    created_at TEXT NOT NULL DEFAULT (datetime('now'))
                );
                """
            )
            await self.conn.execute(
                """
                INSERT INTO users_new(id, telegram_id, full_name, phone, rating, status, ref_code, blocked_until, created_at)
                SELECT id, telegram_id, full_name, phone, rating, status, ref_code, blocked_until, created_at
                FROM users;
                """
            )
            await self.conn.execute("DROP TABLE users;")
            await self.conn.execute("ALTER TABLE users_new RENAME TO users;")
            await self.conn.execute("CREATE INDEX IF NOT EXISTS idx_users_telegram_id ON users(telegram_id);")
            await self.conn.execute("COMMIT;")
        except Exception:
            await self.conn.execute("ROLLBACK;")
            raise
        finally:
            await self.conn.execute("PRAGMA foreign_keys = ON;")
            await self.conn.commit()


    async def wipe_database(self) -> None:
        """Полный сброс БД (тестовый режим).

        Важно: на Windows часто остаются WAL/SHM файлы, и при неудачной очистке
        могут "всплывать" старые данные. Поэтому делаем «жёсткий» сброс:
        1) закрываем соединение
        2) удаляем файл БД + -wal/-shm
        3) создаём заново БД и схему
        """
        # Закрываем соединение, чтобы можно было удалить файл БД
        try:
            await self.close()
        except Exception:
            pass

        # Удаляем файлы БД
        for p in (self.db_path, self.db_path + "-wal", self.db_path + "-shm"):
            try:
                if os.path.exists(p):
                    os.remove(p)
            except Exception:
                pass

        # Пересоздаём подключение и схему
        await self.connect()
        await self.init_schema()
        await self.conn.execute("PRAGMA foreign_keys = ON;")
        await self.conn.commit()

    async def fetchone(self, query: str, params: Iterable[Any] = ()):
        async with self.conn.execute(query, tuple(params)) as cur:
            return await cur.fetchone()

    async def fetchall(self, query: str, params: Iterable[Any] = ()):
        async with self.conn.execute(query, tuple(params)) as cur:
            return await cur.fetchall()

    async def execute(self, query: str, params: Iterable[Any] = ()):
        cur = await self.conn.execute(query, tuple(params))
        await self.conn.commit()
        return cur.lastrowid

    async def executemany(self, query: str, seq_of_params):
        await self.conn.executemany(query, list(seq_of_params))
        await self.conn.commit()


    async def set_move_request_client_msg_id(self, move_request_id: int, msg_id: int):
        await self._conn.execute(
            "UPDATE move_requests SET client_msg_id=? WHERE id=?",
            (msg_id, move_request_id),
        )
        await self._conn.commit()


    async def get_move_request_with_client(self, move_request_id: int):
        cur = await self._conn.execute(
            """
            SELECT mr.*, u.telegram_id AS client_telegram_id
            FROM move_requests mr
            JOIN appointments a ON a.id = mr.appt_id
            JOIN users u ON u.id = a.user_id
            WHERE mr.id = ?
            """,
            (move_request_id,),
        )
        return await cur.fetchone()



    async def get_setting(self, key: str) -> Optional[str]:
        """Чтение значения настройки из таблицы settings."""
        cur = await self._conn.execute("SELECT value FROM settings WHERE key = ?", (key,))
        row = await cur.fetchone()
        return row["value"] if row else None

    async def set_setting(self, key: str, value: str) -> None:
        """Запись значения настройки в таблицу settings (upsert)."""
        await self._conn.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        await self._conn.commit()

    async def get_all_client_telegram_ids(self) -> list[int]:
        """Все клиенты, которые хоть раз попадали в users (telegram_id != NULL)."""
        cur = await self._conn.execute(
            "SELECT telegram_id FROM users WHERE telegram_id IS NOT NULL"
        )
        rows = await cur.fetchall()
        return [int(r["telegram_id"]) for r in rows if r and r["telegram_id"] is not None]
    
    async def mark_user_blocked(self, telegram_id: int) -> None:
        """Помечаем, что пользователь заблокировал бота (чтобы не слать ему повторно)."""
        await self._conn.execute(
            "UPDATE users SET blocked_until = datetime('now', '+10 years') WHERE telegram_id = ?",
            (telegram_id,),
        )
        await self._conn.commit()

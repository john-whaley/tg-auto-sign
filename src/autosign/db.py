import sqlite3
import json
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 7


class Database:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")

    def close(self) -> None:
        self.conn.close()

    def migrate(self) -> None:
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        applied = {
            row["version"]
            for row in self.conn.execute("SELECT version FROM schema_migrations")
        }

        if 1 not in applied:
            self._apply_v1()
            self.conn.execute("INSERT INTO schema_migrations(version) VALUES (1)")

        if 2 not in applied:
            self._apply_v2()
            self.conn.execute("INSERT INTO schema_migrations(version) VALUES (2)")

        if 3 not in applied:
            self._apply_v3()
            self.conn.execute("INSERT INTO schema_migrations(version) VALUES (3)")

        if 4 not in applied:
            self._apply_v4()
            self.conn.execute("INSERT INTO schema_migrations(version) VALUES (4)")

        if 5 not in applied:
            self._apply_v5()
            self.conn.execute("INSERT INTO schema_migrations(version) VALUES (5)")

        if 6 not in applied:
            self._apply_v6()
            self.conn.execute("INSERT INTO schema_migrations(version) VALUES (6)")

        if 7 not in applied:
            self._apply_v7()
            self.conn.execute("INSERT INTO schema_migrations(version) VALUES (7)")

        self.conn.commit()

    def _apply_v1(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS task_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL,
                run_date TEXT NOT NULL,
                scheduled_time TEXT NOT NULL,
                status TEXT NOT NULL,
                message TEXT,
                started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                finished_at TEXT,
                UNIQUE(task_id, run_date)
            );

            CREATE TABLE IF NOT EXISTS action_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_run_id INTEGER NOT NULL,
                action_index INTEGER NOT NULL,
                action_type TEXT NOT NULL,
                status TEXT NOT NULL,
                request_text TEXT,
                response_text TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(task_run_id) REFERENCES task_runs(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS message_state (
                task_id TEXT PRIMARY KEY,
                next_index INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            """
        )

    def _apply_v2(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS schedule_state (
                task_id TEXT PRIMARY KEY,
                next_run_at TEXT,
                last_interval_value INTEGER,
                last_interval_unit TEXT,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            """
        )

    def _apply_v3(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS chat_message_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL,
                chat_key TEXT NOT NULL,
                sent_at TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE INDEX IF NOT EXISTS idx_chat_message_events_chat_sent
            ON chat_message_events(chat_key, sent_at);
            """
        )

    def _apply_v4(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS chat_state (
                task_id TEXT PRIMARY KEY,
                next_index INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            """
        )

    def _apply_v5(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS quota_schedule_state (
                task_id TEXT PRIMARY KEY,
                period_start_at TEXT NOT NULL,
                period_end_at TEXT NOT NULL,
                period_seconds INTEGER NOT NULL,
                count INTEGER NOT NULL,
                current_index INTEGER NOT NULL DEFAULT 0,
                planned_times TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            """
        )

    def _apply_v6(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS text_cycle_state (
                task_id TEXT NOT NULL,
                action_index INTEGER NOT NULL,
                source_key TEXT NOT NULL,
                cycle_texts TEXT NOT NULL,
                next_index INTEGER NOT NULL DEFAULT 0,
                lease_id TEXT,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(task_id, action_index)
            );
            """
        )

    def _apply_v7(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS growth_schedule_state (
                task_id TEXT PRIMARY KEY,
                plan_start_date TEXT NOT NULL,
                effective_days INTEGER NOT NULL,
                max_count INTEGER NOT NULL,
                min_gap_minutes INTEGER NOT NULL,
                growth_plan TEXT NOT NULL,
                current_date TEXT NOT NULL,
                current_count INTEGER NOT NULL DEFAULT 0,
                current_index INTEGER NOT NULL DEFAULT 0,
                planned_times TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            """
        )

    def has_run(self, task_id: str, run_key: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM task_runs WHERE task_id = ? AND run_date = ?",
            (task_id, run_key),
        ).fetchone()
        return row is not None

    def get_next_run_at(self, task_id: str) -> str | None:
        row = self.conn.execute(
            "SELECT next_run_at FROM schedule_state WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        return str(row["next_run_at"]) if row and row["next_run_at"] else None

    def set_next_run_at(
        self,
        task_id: str,
        next_run_at: str,
        interval_value: int | None = None,
        interval_unit: str | None = None,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO schedule_state(
                task_id, next_run_at, last_interval_value, last_interval_unit, updated_at
            ) VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(task_id) DO UPDATE SET
                next_run_at = excluded.next_run_at,
                last_interval_value = excluded.last_interval_value,
                last_interval_unit = excluded.last_interval_unit,
                updated_at = CURRENT_TIMESTAMP
            """,
            (task_id, next_run_at, interval_value, interval_unit),
        )
        self.conn.commit()

    def clear_next_run_at(self, task_id: str) -> None:
        self.conn.execute(
            """
            UPDATE schedule_state
            SET next_run_at = NULL, updated_at = CURRENT_TIMESTAMP
            WHERE task_id = ?
            """,
            (task_id,),
        )
        self.conn.commit()

    def has_chat_message_between(self, chat_key: str, start_at: str, end_at: str) -> bool:
        row = self.conn.execute(
            """
            SELECT 1 FROM chat_message_events
            WHERE chat_key = ? AND sent_at >= ? AND sent_at <= ?
            LIMIT 1
            """,
            (chat_key, start_at, end_at),
        ).fetchone()
        return row is not None

    def add_chat_message_event(self, task_id: str, chat_key: str, sent_at: str) -> None:
        self.conn.execute(
            """
            INSERT INTO chat_message_events(task_id, chat_key, sent_at)
            VALUES (?, ?, ?)
            """,
            (task_id, chat_key, sent_at),
        )
        self.conn.commit()

    def get_chat_index(self, task_id: str, chats_count: int) -> int:
        row = self.conn.execute(
            "SELECT next_index FROM chat_state WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        current = int(row["next_index"]) if row else 0
        return current % max(chats_count, 1)

    def advance_chat_index(self, task_id: str, chats_count: int) -> None:
        current = self.get_chat_index(task_id, chats_count)
        next_index = (current + 1) % max(chats_count, 1)
        self.conn.execute(
            """
            INSERT INTO chat_state(task_id, next_index, updated_at)
            VALUES (?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(task_id) DO UPDATE SET
                next_index = excluded.next_index,
                updated_at = CURRENT_TIMESTAMP
            """,
            (task_id, next_index),
        )
        self.conn.commit()

    def get_quota_state(self, task_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            """
            SELECT task_id, period_start_at, period_end_at, period_seconds, count,
                   current_index, planned_times
            FROM quota_schedule_state
            WHERE task_id = ?
            """,
            (task_id,),
        ).fetchone()
        if not row:
            return None
        data = dict(row)
        data["planned_times"] = json.loads(data["planned_times"])
        return data

    def set_quota_state(
        self,
        task_id: str,
        period_start_at: str,
        period_end_at: str,
        period_seconds: int,
        count: int,
        current_index: int,
        planned_times: list[str],
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO quota_schedule_state(
                task_id, period_start_at, period_end_at, period_seconds, count,
                current_index, planned_times, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(task_id) DO UPDATE SET
                period_start_at = excluded.period_start_at,
                period_end_at = excluded.period_end_at,
                period_seconds = excluded.period_seconds,
                count = excluded.count,
                current_index = excluded.current_index,
                planned_times = excluded.planned_times,
                updated_at = CURRENT_TIMESTAMP
            """,
            (
                task_id,
                period_start_at,
                period_end_at,
                period_seconds,
                count,
                current_index,
                json.dumps(planned_times),
            ),
        )
        self.conn.commit()

    def advance_quota_index(self, task_id: str, next_index: int) -> None:
        self.conn.execute(
            """
            UPDATE quota_schedule_state
            SET current_index = ?, updated_at = CURRENT_TIMESTAMP
            WHERE task_id = ?
            """,
            (next_index, task_id),
        )
        self.conn.commit()

    def update_quota_planned_time(self, task_id: str, index: int, planned_at: str) -> None:
        state = self.get_quota_state(task_id)
        if not state:
            return
        planned_times = list(state["planned_times"])
        if index < 0 or index >= len(planned_times):
            return
        planned_times[index] = planned_at
        self.conn.execute(
            """
            UPDATE quota_schedule_state
            SET planned_times = ?, updated_at = CURRENT_TIMESTAMP
            WHERE task_id = ?
            """,
            (json.dumps(planned_times), task_id),
        )
        self.conn.commit()

    def get_growth_state(self, task_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            """
            SELECT task_id, plan_start_date, effective_days, max_count, min_gap_minutes,
                   growth_plan, current_date, current_count, current_index, planned_times
            FROM growth_schedule_state
            WHERE task_id = ?
            """,
            (task_id,),
        ).fetchone()
        if not row:
            return None
        data = dict(row)
        data["growth_plan"] = json.loads(data["growth_plan"])
        data["planned_times"] = json.loads(data["planned_times"])
        return data

    def set_growth_state(
        self,
        task_id: str,
        plan_start_date: str,
        effective_days: int,
        max_count: int,
        min_gap_minutes: int,
        growth_plan: list[dict[str, Any]],
        current_date: str,
        current_count: int,
        current_index: int,
        planned_times: list[str],
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO growth_schedule_state(
                task_id, plan_start_date, effective_days, max_count, min_gap_minutes,
                growth_plan, current_date, current_count, current_index, planned_times, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(task_id) DO UPDATE SET
                plan_start_date = excluded.plan_start_date,
                effective_days = excluded.effective_days,
                max_count = excluded.max_count,
                min_gap_minutes = excluded.min_gap_minutes,
                growth_plan = excluded.growth_plan,
                current_date = excluded.current_date,
                current_count = excluded.current_count,
                current_index = excluded.current_index,
                planned_times = excluded.planned_times,
                updated_at = CURRENT_TIMESTAMP
            """,
            (
                task_id,
                plan_start_date,
                effective_days,
                max_count,
                min_gap_minutes,
                json.dumps(growth_plan),
                current_date,
                current_count,
                current_index,
                json.dumps(planned_times),
            ),
        )
        self.conn.commit()

    def advance_growth_index(self, task_id: str, next_index: int) -> None:
        self.conn.execute(
            """
            UPDATE growth_schedule_state
            SET current_index = ?, updated_at = CURRENT_TIMESTAMP
            WHERE task_id = ?
            """,
            (next_index, task_id),
        )
        self.conn.commit()

    def update_growth_planned_time(self, task_id: str, index: int, planned_at: str) -> None:
        state = self.get_growth_state(task_id)
        if not state:
            return
        planned_times = list(state["planned_times"])
        if index < 0 or index >= len(planned_times):
            return
        planned_times[index] = planned_at
        self.conn.execute(
            """
            UPDATE growth_schedule_state
            SET planned_times = ?, updated_at = CURRENT_TIMESTAMP
            WHERE task_id = ?
            """,
            (json.dumps(planned_times), task_id),
        )
        self.conn.commit()

    def get_text_cycle(self, task_id: str, action_index: int) -> dict[str, Any] | None:
        row = self.conn.execute(
            """
            SELECT task_id, action_index, source_key, cycle_texts, next_index, lease_id
            FROM text_cycle_state
            WHERE task_id = ? AND action_index = ?
            """,
            (task_id, action_index),
        ).fetchone()
        if not row:
            return None
        data = dict(row)
        data["cycle_texts"] = json.loads(data["cycle_texts"])
        return data

    def set_text_cycle(
        self,
        task_id: str,
        action_index: int,
        source_key: str,
        cycle_texts: list[str],
        next_index: int = 0,
        lease_id: str | None = None,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO text_cycle_state(
                task_id, action_index, source_key, cycle_texts, next_index, lease_id, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(task_id, action_index) DO UPDATE SET
                source_key = excluded.source_key,
                cycle_texts = excluded.cycle_texts,
                next_index = excluded.next_index,
                lease_id = excluded.lease_id,
                updated_at = CURRENT_TIMESTAMP
            """,
            (task_id, action_index, source_key, json.dumps(cycle_texts), next_index, lease_id),
        )
        self.conn.commit()

    def advance_text_cycle(self, task_id: str, action_index: int, next_index: int) -> None:
        self.conn.execute(
            """
            UPDATE text_cycle_state
            SET next_index = ?, updated_at = CURRENT_TIMESTAMP
            WHERE task_id = ? AND action_index = ?
            """,
            (next_index, task_id, action_index),
        )
        self.conn.commit()

    def start_run(self, task_id: str, run_key: str, scheduled_time: str) -> int | None:
        try:
            cur = self.conn.execute(
                """
                INSERT INTO task_runs(task_id, run_date, scheduled_time, status)
                VALUES (?, ?, ?, 'running')
                """,
                (task_id, run_key, scheduled_time),
            )
            self.conn.commit()
            return int(cur.lastrowid)
        except sqlite3.IntegrityError:
            return None

    def finish_run(self, run_id: int, status: str, message: str = "") -> None:
        self.conn.execute(
            """
            UPDATE task_runs
            SET status = ?, message = ?, finished_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (status, message[:2000], run_id),
        )
        self.conn.commit()

    def log_action(
        self,
        run_id: int,
        action_index: int,
        action_type: str,
        status: str,
        request_text: str = "",
        response_text: str = "",
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO action_logs(
                task_run_id, action_index, action_type, status, request_text, response_text
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (run_id, action_index, action_type, status, request_text, response_text[:4000]),
        )
        self.conn.commit()

    def next_message_index(self, task_id: str, texts_count: int) -> int:
        row = self.conn.execute(
            "SELECT next_index FROM message_state WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        current = int(row["next_index"]) if row else 0
        next_index = (current + 1) % max(texts_count, 1)
        self.conn.execute(
            """
            INSERT INTO message_state(task_id, next_index, updated_at)
            VALUES (?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(task_id) DO UPDATE SET
                next_index = excluded.next_index,
                updated_at = CURRENT_TIMESTAMP
            """,
            (task_id, next_index),
        )
        self.conn.commit()
        return current % texts_count

    def recent_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT task_id, run_date, scheduled_time, status, message, started_at, finished_at
            FROM task_runs
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(row) for row in rows]

"""sqlite_engineering_store.py — Durable SQLite-backed engineering storage."""

from __future__ import annotations

import json
import math
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from zcoder.core.sqlite import sqlite_connection
from zcoder.domain.interfaces.engineering_store import EngineeringStore
from zcoder.domain.models.engineering import Attempt, Checkpoint, EngineeringTask, TaskStatus


class SQLiteEngineeringStore(EngineeringStore):
    """SQLite-backed persistent store for engineering tasks."""

    def __init__(self, db_path: Path | None = None):
        self.db_path = db_path or (Path.home() / ".zcoder" / "engineering.db")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def _connection(self):
        """Short-lived connection with WAL enabled; always closed on exit."""
        with sqlite_connection(
            self.db_path,
            timeout=30.0,
            pragmas=("PRAGMA journal_mode=WAL",),
        ) as conn:
            yield conn

    def _init_db(self):
        with self._connection() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY,
                    task_description TEXT,
                    status TEXT,
                    created_at REAL,
                    updated_at REAL,
                    metadata TEXT,
                    claimed_by TEXT,
                    claim_generation INTEGER NOT NULL DEFAULT 0,
                    lease_expires_at REAL NOT NULL DEFAULT 0
                )
            """)
            # Defensive migration for pre-existing database files created before
            # lease-claim columns were introduced.
            for column_def in (
                "claimed_by TEXT",
                "claim_generation INTEGER NOT NULL DEFAULT 0",
                "lease_expires_at REAL NOT NULL DEFAULT 0",
            ):
                try:
                    conn.execute(f"ALTER TABLE tasks ADD COLUMN {column_def}")
                except sqlite3.OperationalError:
                    pass  # Column already exists.
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_tasks_status_created
                ON tasks (status, created_at)
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS attempts (
                    id TEXT PRIMARY KEY,
                    task_id TEXT,
                    generation INTEGER,
                    status TEXT,
                    started_at REAL,
                    completed_at REAL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS checkpoints (
                    id TEXT PRIMARY KEY,
                    task_id TEXT,
                    attempt_id TEXT,
                    sequence INTEGER,
                    phase TEXT,
                    state_snapshot TEXT,
                    timestamp REAL
                )
            """)

    def claim_task(
        self,
        task_id: str | None = None,
        claimed_by: str = "default-worker",
        lease_seconds: float = 60.0,
    ) -> EngineeringTask | None:
        """Atomically claim a CREATED task (or reclaim an expired RUNNING lease).

        Uses BEGIN IMMEDIATE plus a compare-and-set on claim_generation so two
        concurrent processes can never claim the same task. The incremented
        generation acts as a fencing token; stale claimers are rejected.
        """
        if not math.isfinite(lease_seconds) or lease_seconds <= 0:
            raise ValueError("lease_seconds must be finite and positive")
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                # The lock may block. Do not mint a lease using a pre-lock timestamp.
                now = time.time()
                query = """
                    SELECT id, task_description, status, created_at, updated_at, metadata, claim_generation
                    FROM tasks
                    WHERE status = 'CREATED'
                       OR (status = 'RUNNING' AND lease_expires_at < ?)
                """
                params: list[object] = [now]
                if task_id is not None:
                    query += " AND id = ?"
                    params.append(task_id)
                query += " ORDER BY created_at ASC LIMIT 1"
                row = conn.execute(query, params).fetchone()
                if not row:
                    conn.commit()
                    return None

                task_id_found, description, _, created_at, updated_at, metadata_json, generation = row
                new_generation = int(generation or 0) + 1
                cur = conn.execute(
                    """
                    UPDATE tasks
                    SET status = 'RUNNING', claimed_by = ?, claim_generation = ?,
                        lease_expires_at = ?, updated_at = ?
                    WHERE id = ? AND claim_generation = ?
                """,
                    (
                        claimed_by,
                        new_generation,
                        now + lease_seconds,
                        now,
                        task_id_found,
                        int(generation or 0),
                    ),
                )
                if cur.rowcount != 1:
                    conn.commit()
                    return None  # Lost the claim race.
                conn.commit()
                return EngineeringTask(
                    id=task_id_found,
                    task_description=description,
                    status=TaskStatus.RUNNING,
                    created_at=created_at,
                    updated_at=now,
                    metadata=json.loads(metadata_json) if metadata_json else {},
                    claim_generation=new_generation,
                )
            except Exception:
                conn.rollback()
                raise

    def finalize_claimed_task(
        self,
        task: EngineeringTask,
        attempt: Attempt,
        claimed_by: str,
        checkpoint: Checkpoint | None = None,
    ) -> bool:
        """Atomically fence task completion and its attempt/checkpoint writes."""
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                # Sample after acquiring the write lock so a blocked stale worker
                # cannot complete against a lease that expired while waiting.
                now = time.time()
                cur = conn.execute(
                    """UPDATE tasks SET status = ?, metadata = ?, updated_at = ?,
                       claimed_by = NULL, lease_expires_at = 0
                       WHERE id = ? AND status = 'RUNNING' AND claimed_by = ?
                         AND claim_generation = ? AND lease_expires_at > ?""",
                    (
                        task.status,
                        json.dumps(task.metadata),
                        now,
                        task.id,
                        claimed_by,
                        task.claim_generation,
                        now,
                    ),
                )
                if cur.rowcount != 1:
                    conn.commit()
                    return False
                conn.execute(
                    """INSERT INTO attempts (id, task_id, generation, status, started_at, completed_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (
                        attempt.id,
                        attempt.task_id,
                        attempt.generation,
                        attempt.status,
                        attempt.started_at,
                        attempt.completed_at,
                    ),
                )
                if checkpoint is not None:
                    conn.execute(
                        """INSERT INTO checkpoints
                           (id, task_id, attempt_id, sequence, phase, state_snapshot, timestamp)
                           VALUES (?, ?, ?, ?, ?, ?, ?)""",
                        (
                            checkpoint.id,
                            checkpoint.task_id,
                            checkpoint.attempt_id,
                            checkpoint.sequence,
                            checkpoint.phase,
                            json.dumps(checkpoint.state_snapshot),
                            checkpoint.timestamp,
                        ),
                    )
                conn.commit()
                task.updated_at = now
                return True
            except Exception:
                conn.rollback()
                raise

    def create_task_with_limit(self, task: EngineeringTask, max_tasks: int) -> bool:
        """Insert a queued task only when retained task count is below the cap."""
        if max_tasks < 1:
            raise ValueError("max_tasks must be positive")
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                count = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
                if count >= max_tasks:
                    conn.commit()
                    return False
                conn.execute(
                    """INSERT INTO tasks (id, task_description, status, created_at, updated_at, metadata)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (
                        task.id,
                        task.task_description,
                        task.status,
                        task.created_at,
                        task.updated_at,
                        json.dumps(task.metadata),
                    ),
                )
                conn.commit()
                return True
            except Exception:
                conn.rollback()
                raise

    def renew_task_lease(
        self, task_id: str, claimed_by: str, lease_seconds: float, *, claim_generation: int
    ) -> bool:
        """Renew only the active claim generation, even when worker IDs are reused."""
        if claim_generation < 1:
            raise ValueError("claim_generation must be positive")
        if not math.isfinite(lease_seconds) or lease_seconds <= 0:
            raise ValueError("lease_seconds must be finite and positive")
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            # Lease expiry is evaluated at the time the write lock is held.
            now = time.time()
            cur = conn.execute(
                """UPDATE tasks SET lease_expires_at = ?, updated_at = ?
                   WHERE id = ? AND status = 'RUNNING' AND claimed_by = ?
                     AND claim_generation = ? AND lease_expires_at > ?""",
                (now + lease_seconds, now, task_id, claimed_by, claim_generation, now),
            )
            return cur.rowcount == 1

    def cancel_queued_task(self, task_id: str) -> bool:
        now = time.time()
        with self._connection() as conn:
            cur = conn.execute(
                """UPDATE tasks SET status = 'CANCELLED', updated_at = ?,
                   claimed_by = NULL, lease_expires_at = 0 WHERE id = ? AND status = 'CREATED'""",
                (now, task_id),
            )
            return cur.rowcount == 1

    def retry_failed_task(self, task_id: str) -> bool:
        now = time.time()
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT metadata FROM tasks WHERE id = ? AND status = 'FAILED'", (task_id,)
                ).fetchone()
                if row is None:
                    conn.commit()
                    return False
                metadata = json.loads(row[0] or "{}")
                for key in ("result", "error", "result_truncated"):
                    metadata.pop(key, None)
                conn.execute(
                    """UPDATE tasks SET status = 'CREATED', updated_at = ?, metadata = ?,
                       claimed_by = NULL, lease_expires_at = 0 WHERE id = ? AND status = 'FAILED'""",
                    (now, json.dumps(metadata), task_id),
                )
                conn.commit()
                return True
            except Exception:
                conn.rollback()
                raise

    def delete_terminal_task(self, task_id: str) -> bool:
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT 1 FROM tasks WHERE id = ? AND status IN ('SUCCEEDED', 'FAILED', 'CANCELLED')",
                    (task_id,),
                ).fetchone()
                if row is None:
                    conn.commit()
                    return False
                conn.execute("DELETE FROM checkpoints WHERE task_id = ?", (task_id,))
                conn.execute("DELETE FROM attempts WHERE task_id = ?", (task_id,))
                conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
                conn.commit()
                return True
            except Exception:
                conn.rollback()
                raise

    def save_task(self, task: EngineeringTask) -> None:
        task.updated_at = time.time()
        with self._connection() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO tasks (id, task_description, status, created_at, updated_at, metadata)
                VALUES (?, ?, ?, ?, ?, ?)
            """,
                (
                    task.id,
                    task.task_description,
                    task.status,
                    task.created_at,
                    task.updated_at,
                    json.dumps(task.metadata),
                ),
            )

    def get_task(self, task_id: str) -> EngineeringTask | None:
        with self._connection() as conn:
            cur = conn.cursor()
            cur.execute("SELECT * FROM tasks WHERE id = ?", (task_id,))
            row = cur.fetchone()
            if not row:
                return None
            return EngineeringTask(
                id=row[0],
                task_description=row[1],
                status=TaskStatus(row[2]),
                created_at=row[3],
                updated_at=row[4],
                metadata=json.loads(row[5]),
            )

    def create_attempt(self, attempt: Attempt) -> None:
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO attempts (id, task_id, generation, status, started_at, completed_at)
                VALUES (?, ?, ?, ?, ?, ?)
            """,
                (
                    attempt.id,
                    attempt.task_id,
                    attempt.generation,
                    attempt.status,
                    attempt.started_at,
                    attempt.completed_at,
                ),
            )

    def save_checkpoint(self, checkpoint: Checkpoint) -> None:
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO checkpoints (id, task_id, attempt_id, sequence, phase, state_snapshot, timestamp)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    checkpoint.id,
                    checkpoint.task_id,
                    checkpoint.attempt_id,
                    checkpoint.sequence,
                    checkpoint.phase,
                    json.dumps(checkpoint.state_snapshot),
                    checkpoint.timestamp,
                ),
            )

    def get_latest_checkpoint(self, attempt_id: str) -> Checkpoint | None:
        with self._connection() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT * FROM checkpoints 
                WHERE attempt_id = ? 
                ORDER BY sequence DESC LIMIT 1
            """,
                (attempt_id,),
            )
            row = cur.fetchone()
            if not row:
                return None
            return Checkpoint(
                id=row[0],
                task_id=row[1],
                attempt_id=row[2],
                sequence=row[3],
                phase=row[4],
                state_snapshot=json.loads(row[5]),
                timestamp=row[6],
            )

    def list_tasks(self, status: str | None = None) -> list[EngineeringTask]:
        with self._connection() as conn:
            cur = conn.cursor()
            if status:
                cur.execute("SELECT * FROM tasks WHERE status = ? ORDER BY created_at DESC", (status,))
            else:
                cur.execute("SELECT * FROM tasks ORDER BY created_at DESC")
            return [
                EngineeringTask(
                    id=row[0],
                    task_description=row[1],
                    status=TaskStatus(row[2]),
                    created_at=row[3],
                    updated_at=row[4],
                    metadata=json.loads(row[5]),
                )
                for row in cur.fetchall()
            ]

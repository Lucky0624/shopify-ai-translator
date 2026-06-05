# -*- coding: utf-8 -*-
"""
数据库模块 - 用于持久化任务状态和日志
使用内存缓冲 + 批量写入策略，减少 SQLite 连接开销
"""
import sqlite3
import json
import threading
from typing import Dict, List, Optional
import os
from datetime import datetime, timezone

JOB_USAGE_METRICS = (
    "google_chars",
    "deepl_chars",
    "mymemory_words",
    "gemini_requests",
    "groq_requests",
    "openai_requests",
)


class DatabaseManager:
    """数据库管理器，用于任务状态持久化"""

    _instance = None
    _lock = threading.Lock()

    def __new__(cls, db_path: str = "data/translator.db"):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance.db_path = db_path
                    cls._instance._log_buffer: List[tuple] = []
                    cls._instance._log_buffer_lock = threading.Lock()
                    cls._instance._buffer_size = 50
                    cls._instance._init_db()
        return cls._instance

    def _init_db(self):
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS jobs (
                    job_id TEXT PRIMARY KEY,
                    store_domain TEXT NOT NULL,
                    config TEXT NOT NULL,
                    status TEXT NOT NULL,
                    progress INTEGER DEFAULT 0,
                    total INTEGER DEFAULT 0,
                    summary TEXT,
                    error TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS job_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL,
                    log_type TEXT NOT NULL,
                    message TEXT NOT NULL,
                    data TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (job_id) REFERENCES jobs(job_id)
                )
            ''')
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS job_usage (
                    job_id TEXT NOT NULL,
                    metric TEXT NOT NULL,
                    amount INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (job_id, metric),
                    FOREIGN KEY (job_id) REFERENCES jobs(job_id)
                )
            ''')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at)')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_logs_job_id ON job_logs(job_id)')
            conn.commit()

    def create_job(self, job_id: str, store_domain: str, config: Dict) -> str:
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute(
                'INSERT OR REPLACE INTO jobs (job_id, store_domain, config, status, progress, total, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)',
                (job_id, store_domain, json.dumps(config), 'pending', 0, 0)
            )
            cursor.executemany(
                'INSERT OR IGNORE INTO job_usage (job_id, metric, amount) VALUES (?, ?, 0)',
                [(job_id, metric) for metric in JOB_USAGE_METRICS],
            )
            conn.commit()
        return job_id

    def add_job_usage(self, job_id: str, metric: str, amount: int) -> None:
        """Atomically persist usage attributed to a single task."""
        if metric not in JOB_USAGE_METRICS or amount <= 0:
            return
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                '''
                INSERT INTO job_usage (job_id, metric, amount)
                VALUES (?, ?, ?)
                ON CONFLICT(job_id, metric)
                DO UPDATE SET amount = job_usage.amount + excluded.amount
                ''',
                (job_id, metric, int(amount)),
            )
            conn.commit()

    def get_job_usage(self, job_id: str) -> Optional[Dict[str, int]]:
        """Return None for legacy tasks that predate per-task accounting."""
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                'SELECT metric, amount FROM job_usage WHERE job_id = ?',
                (job_id,),
            ).fetchall()
        if not rows:
            return None
        usage = {metric: 0 for metric in JOB_USAGE_METRICS}
        usage.update({metric: amount for metric, amount in rows})
        return usage

    def update_job_status(self, job_id: str, status: str, progress: Optional[int] = None,
                          total: Optional[int] = None, summary: Optional[Dict] = None,
                          error: Optional[str] = None):
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            update_parts = ['status = ?', 'updated_at = CURRENT_TIMESTAMP']
            values = [status]
            if progress is not None:
                update_parts.append('progress = ?')
                values.append(progress)
            if total is not None:
                update_parts.append('total = ?')
                values.append(total)
            if summary is not None:
                update_parts.append('summary = ?')
                values.append(json.dumps(summary))
            if error is not None:
                update_parts.append('error = ?')
                values.append(error)
            values.append(job_id)
            cursor.execute(
                'UPDATE jobs SET ' + ', '.join(update_parts) + ' WHERE job_id = ?',
                values
            )
            conn.commit()

    def mark_unfinished_jobs_interrupted(self) -> int:
        """Mark jobs left active by a previous process as safe to resume."""
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                UPDATE jobs
                SET status = 'interrupted',
                    error = COALESCE(error, ?),
                    updated_at = CURRENT_TIMESTAMP
                WHERE status IN ('pending', 'running')
                """,
                ("程序上次退出前任务未正常结束，可从面板续跑。",),
            )
            conn.commit()
            return cursor.rowcount

    def backfill_stopped_job_summaries(self) -> int:
        """Add an interrupted-resource count for older stopped job summaries."""
        updated = 0
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT job_id, summary FROM jobs WHERE status = 'stopped' AND summary IS NOT NULL"
            ).fetchall()
            for row in rows:
                summary = json.loads(row["summary"])
                if "resources_interrupted" in summary:
                    continue
                entries = conn.execute(
                    "SELECT data FROM job_logs WHERE job_id = ? AND log_type = 'product_done'",
                    (row["job_id"],),
                ).fetchall()
                interrupted = 0
                for entry in entries:
                    data = json.loads(entry["data"]) if entry["data"] else {}
                    if data.get("interrupted"):
                        interrupted += 1
                    elif not data.get("success") and not data.get("failed") and not data.get("skipped"):
                        interrupted += 1
                summary["resources_interrupted"] = interrupted
                conn.execute(
                    "UPDATE jobs SET summary = ? WHERE job_id = ?",
                    (json.dumps(summary), row["job_id"]),
                )
                updated += 1
            conn.commit()
        return updated

    def add_log(
        self,
        job_id: str,
        log_type: str,
        message: str,
        data: Optional[Dict] = None,
        created_at: Optional[str] = None,
    ):
        event_time = created_at or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        with self._log_buffer_lock:
            self._log_buffer.append((
                job_id, log_type, message,
                json.dumps(data) if data else None,
                event_time,
            ))
            if len(self._log_buffer) >= self._buffer_size:
                self._flush_log_buffer()

    def _flush_log_buffer(self):
        if not self._log_buffer:
            return
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.executemany(
                'INSERT INTO job_logs (job_id, log_type, message, data, created_at) VALUES (?, ?, ?, ?, ?)',
                self._log_buffer
            )
            conn.commit()
        self._log_buffer.clear()

    def flush(self):
        with self._log_buffer_lock:
            self._flush_log_buffer()

    def get_job(self, job_id: str) -> Optional[Dict]:
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute('SELECT * FROM jobs WHERE job_id = ?', (job_id,))
            row = cursor.fetchone()
            if row:
                return self._row_to_job_dict(row)
        return None

    def get_job_logs(self, job_id: str, limit: int = 1000, offset: int = 0) -> List[Dict]:
        self.flush()
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute(
                'SELECT * FROM job_logs WHERE job_id = ? ORDER BY id LIMIT ? OFFSET ?',
                (job_id, limit, offset)
            )
            logs = []
            for row in cursor.fetchall():
                logs.append({
                    'type': row['log_type'],
                    'message': row['message'],
                    'data': json.loads(row['data']) if row['data'] else None,
                    'created_at': row['created_at']
                })
        return logs

    def list_jobs(self, limit: int = 20, offset: int = 0) -> List[Dict]:
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute(
                'SELECT * FROM jobs ORDER BY created_at DESC LIMIT ? OFFSET ?',
                (limit, offset)
            )
            return [self._row_to_job_dict(row) for row in cursor.fetchall()]

    def _row_to_job_dict(self, row) -> Dict:
        return {
            'job_id': row['job_id'],
            'store_domain': row['store_domain'],
            'config': json.loads(row['config']),
            'status': row['status'],
            'progress': row['progress'],
            'total': row['total'],
            'summary': json.loads(row['summary']) if row['summary'] else None,
            'error': row['error'],
            'created_at': row['created_at'],
            'updated_at': row['updated_at'],
            'usage': self.get_job_usage(row['job_id']),
        }


db = DatabaseManager()

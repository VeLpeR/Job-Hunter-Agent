"""SQLite persistence for resumes, scored job runs, and tailored resume drafts."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any

from app.config import DB_PATH


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    """Create database tables if they do not already exist."""
    with _connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS resumes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                filename TEXT NOT NULL,
                raw_text TEXT NOT NULL,
                profile_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS search_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                resume_id INTEGER NOT NULL,
                queries_json TEXT NOT NULL,
                max_age_days INTEGER NOT NULL,
                location TEXT NOT NULL,
                remote_only INTEGER NOT NULL,
                source_reports_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS scored_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id INTEGER NOT NULL,
                job_id TEXT NOT NULL,
                score INTEGER NOT NULL,
                verdict TEXT NOT NULL,
                job_json TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS tailored_resumes (
                job_id TEXT PRIMARY KEY,
                resume_id INTEGER NOT NULL,
                tailored_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS applied_jobs (
                job_id TEXT PRIMARY KEY,
                apply_url TEXT NOT NULL,
                title TEXT NOT NULL,
                company TEXT NOT NULL,
                applied_at TEXT NOT NULL
            );
            """
        )


def save_resume(filename: str, raw_text: str, profile: dict[str, Any]) -> int:
    now = datetime.now(timezone.utc).isoformat()
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO resumes (filename, raw_text, profile_json, created_at) VALUES (?, ?, ?, ?)",
            (filename, raw_text, json.dumps(profile), now),
        )
        return int(cur.lastrowid)


def get_latest_resume() -> dict[str, Any] | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM resumes ORDER BY id DESC LIMIT 1").fetchone()
        if not row:
            return None
        return {
            "id": row["id"],
            "filename": row["filename"],
            "raw_text": row["raw_text"],
            "profile": json.loads(row["profile_json"]),
            "created_at": row["created_at"],
        }


def get_resume(resume_id: int) -> dict[str, Any] | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM resumes WHERE id = ?", (resume_id,)).fetchone()
        if not row:
            return None
        return {
            "id": row["id"],
            "filename": row["filename"],
            "raw_text": row["raw_text"],
            "profile": json.loads(row["profile_json"]),
            "created_at": row["created_at"],
        }


def save_search_run(
    resume_id: int,
    queries: list[str],
    max_age_days: int,
    location: str,
    remote_only: bool,
    source_reports: list[dict[str, Any]],
    jobs: list[dict[str, Any]],
) -> int:
    now = datetime.now(timezone.utc).isoformat()
    with _connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO search_runs (resume_id, queries_json, max_age_days, location, remote_only, source_reports_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                resume_id,
                json.dumps(queries),
                max_age_days,
                location,
                1 if remote_only else 0,
                json.dumps(source_reports),
                now,
            ),
        )
        run_id = int(cur.lastrowid)
        conn.executemany(
            "INSERT INTO scored_jobs (run_id, job_id, score, verdict, job_json) VALUES (?, ?, ?, ?, ?)",
            [
                (run_id, j["job_id"], int(j["score"]), j["verdict"], json.dumps(j))
                for j in jobs
            ],
        )
        return run_id


def get_latest_run() -> dict[str, Any] | None:
    with _connect() as conn:
        run_row = conn.execute("SELECT * FROM search_runs ORDER BY id DESC LIMIT 1").fetchone()
        if not run_row:
            return None
        job_rows = conn.execute(
            "SELECT job_json FROM scored_jobs WHERE run_id = ? ORDER BY score DESC",
            (run_row["id"],),
        ).fetchall()
        applied_rows = conn.execute("SELECT job_id, applied_at FROM applied_jobs").fetchall()
        applied_map = {r["job_id"]: r["applied_at"] for r in applied_rows}
        jobs = []
        for r in job_rows:
            j = json.loads(r["job_json"])
            if j["job_id"] in applied_map:
                j["applied"] = True
                j["applied_at"] = applied_map[j["job_id"]]
            else:
                j.setdefault("applied", False)
                j.setdefault("applied_at", None)
            jobs.append(j)
        return {
            "run_id": run_row["id"],
            "resume_id": run_row["resume_id"],
            "queries": json.loads(run_row["queries_json"]),
            "max_age_days": run_row["max_age_days"],
            "location": run_row["location"],
            "remote_only": bool(run_row["remote_only"]),
            "source_reports": json.loads(run_row["source_reports_json"]),
            "created_at": run_row["created_at"],
            "jobs": jobs,
        }


def get_job_from_latest(job_id: str) -> dict[str, Any] | None:
    with _connect() as conn:
        row = conn.execute(
            "SELECT job_json FROM scored_jobs WHERE job_id = ? ORDER BY id DESC LIMIT 1",
            (job_id,),
        ).fetchone()
        if not row:
            return None
        return json.loads(row["job_json"])


def save_tailored_resume(job_id: str, resume_id: int, tailored: dict[str, Any]) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO tailored_resumes (job_id, resume_id, tailored_json, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(job_id) DO UPDATE SET
                resume_id = excluded.resume_id,
                tailored_json = excluded.tailored_json,
                updated_at = excluded.updated_at
            """,
            (job_id, resume_id, json.dumps(tailored), now),
        )


def get_tailored_resume(job_id: str) -> dict[str, Any] | None:
    with _connect() as conn:
        row = conn.execute(
            "SELECT tailored_json FROM tailored_resumes WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        if not row:
            return None
        return json.loads(row["tailored_json"])


def mark_job_applied(job_id: str, apply_url: str = "", title: str = "", company: str = "") -> str:
    now = datetime.now(timezone.utc).isoformat()
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO applied_jobs (job_id, apply_url, title, company, applied_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(job_id) DO UPDATE SET
                applied_at = excluded.applied_at
            """,
            (job_id, apply_url, title, company, now),
        )
    return now


def unmark_job_applied(job_id: str) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM applied_jobs WHERE job_id = ?", (job_id,))


def get_applied_jobs_map() -> dict[str, str]:
    with _connect() as conn:
        rows = conn.execute("SELECT job_id, applied_at FROM applied_jobs").fetchall()
        return {r["job_id"]: r["applied_at"] for r in rows}

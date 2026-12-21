"""SQLite storage for admission batches (Đợt/Năm) and student exemption records with shareable links."""
from __future__ import annotations

import json
import secrets
import shutil
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

from core.config import HISTORY_DB_PATH, HISTORY_IMAGES_DIR
from core.schemas import ExemptionReport, TranscriptData


@dataclass
class AdmissionBatch:
    id: str
    name: str
    year: int
    is_active: bool
    created_at: str
    record_count: int = 0

    @property
    def label(self) -> str:
        return f"{self.name} — Năm {self.year}"


@dataclass
class HistorySummary:
    id: str
    access_token: str
    created_at: str
    updated_at: str
    verified_at: Optional[str]
    student_name: str
    student_email: str
    student_phone: str
    student_id: str
    source_school: str
    program_label: str
    batch_id: str
    batch_name: str
    batch_year: int
    total_courses: int
    exempt_credits: float
    remaining_credits: float
    review_count: int
    status: str  # "Chờ xác thực" | "Đã xác thực"
    version: int
    admin_note: str


@dataclass
class HistoryRecord:
    summary: HistorySummary
    transcript: TranscriptData
    report: ExemptionReport
    image_bytes_list: list[bytes]


class HistoryStore:
    def __init__(
        self,
        db_path: Path = HISTORY_DB_PATH,
        images_dir: Path = HISTORY_IMAGES_DIR,
    ):
        self.db_path = db_path
        self.images_dir = images_dir
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS admission_batches (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    year INTEGER NOT NULL,
                    is_active INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS history_records (
                    id TEXT PRIMARY KEY,
                    access_token TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    verified_at TEXT,
                    student_name TEXT,
                    student_email TEXT DEFAULT '',
                    student_phone TEXT DEFAULT '',
                    student_id TEXT,
                    source_school TEXT,
                    program_label TEXT,
                    batch_id TEXT DEFAULT '',
                    batch_name TEXT DEFAULT '',
                    batch_year INTEGER DEFAULT 0,
                    total_courses INTEGER,
                    exempt_credits REAL,
                    remaining_credits REAL,
                    review_count INTEGER,
                    status TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 1,
                    admin_note TEXT DEFAULT '',
                    transcript_json TEXT NOT NULL,
                    report_json TEXT NOT NULL,
                    image_paths_json TEXT NOT NULL
                )
                """
            )
            # Safe schema migration for existing history.db files
            existing_cols = {
                r["name"]
                for r in conn.execute("PRAGMA table_info(history_records)").fetchall()
            }
            migrations = [
                ("access_token", "TEXT NOT NULL DEFAULT ''"),
                ("verified_at", "TEXT"),
                ("student_email", "TEXT DEFAULT ''"),
                ("student_phone", "TEXT DEFAULT ''"),
                ("batch_id", "TEXT DEFAULT ''"),
                ("batch_name", "TEXT DEFAULT ''"),
                ("batch_year", "INTEGER DEFAULT 0"),
                ("version", "INTEGER NOT NULL DEFAULT 1"),
                ("admin_note", "TEXT DEFAULT ''"),
            ]
            for col_name, col_def in migrations:
                if col_name not in existing_cols:
                    conn.execute(f"ALTER TABLE history_records ADD COLUMN {col_name} {col_def}")

            # Ensure at least 1 default active batch exists
            cnt = conn.execute("SELECT COUNT(*) FROM admission_batches").fetchone()[0]
            if cnt == 0:
                cur_year = datetime.now().year
                default_id = f"BATCH_{cur_year}_DOT1"
                conn.execute(
                    """
                    INSERT INTO admission_batches (id, name, year, is_active, created_at)
                    VALUES (?, ?, ?, 1, ?)
                    """,
                    (default_id, "Đợt 1", cur_year, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
                )
            conn.commit()

    # === BATCH (ĐỢT & NĂM) MANAGEMENT ===
    def list_batches(self) -> list[AdmissionBatch]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT b.id, b.name, b.year, b.is_active, b.created_at,
                       (SELECT COUNT(*) FROM history_records h WHERE h.batch_id = b.id) AS rec_cnt
                FROM admission_batches b
                ORDER BY b.year DESC, b.created_at DESC
                """
            ).fetchall()
        return [
            AdmissionBatch(
                id=r["id"],
                name=r["name"],
                year=int(r["year"]),
                is_active=bool(r["is_active"]),
                created_at=r["created_at"],
                record_count=int(r["rec_cnt"] or 0),
            )
            for r in rows
        ]

    def get_active_batch(self) -> AdmissionBatch:
        batches = self.list_batches()
        for b in batches:
            if b.is_active:
                return b
        return batches[0]

    def create_batch(self, name: str, year: int, set_active: bool = True) -> AdmissionBatch:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        bid = f"BATCH_{year}_{uuid.uuid4().hex[:6].upper()}"
        with self._connect() as conn:
            if set_active:
                conn.execute("UPDATE admission_batches SET is_active = 0")
            conn.execute(
                """
                INSERT INTO admission_batches (id, name, year, is_active, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (bid, name.strip(), int(year), 1 if set_active else 0, now),
            )
            conn.commit()
        return AdmissionBatch(id=bid, name=name.strip(), year=int(year), is_active=set_active, created_at=now)

    def set_active_batch(self, batch_id: str) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE admission_batches SET is_active = 0")
            conn.execute("UPDATE admission_batches SET is_active = 1 WHERE id = ?", (batch_id,))
            conn.commit()

    def update_batch(self, batch_id: str, new_name: str, new_year: int) -> None:
        """Rename/update a batch and cascade updated name/year to its records."""
        clean_name = new_name.strip()
        with self._connect() as conn:
            conn.execute(
                "UPDATE admission_batches SET name = ?, year = ? WHERE id = ?",
                (clean_name, int(new_year), batch_id),
            )
            conn.execute(
                "UPDATE history_records SET batch_name = ?, batch_year = ? WHERE batch_id = ?",
                (clean_name, int(new_year), batch_id),
            )
            conn.commit()

    def delete_batch(self, batch_id: str) -> bool:
        with self._connect() as conn:
            cnt = conn.execute(
                "SELECT COUNT(*) FROM history_records WHERE batch_id = ?", (batch_id,)
            ).fetchone()[0]
            if cnt > 0:
                return False
            conn.execute("DELETE FROM admission_batches WHERE id = ?", (batch_id,))
            conn.commit()
        return True

    # === STUDENT RECORDS ===
    def _row_to_summary(self, r: sqlite3.Row) -> HistorySummary:
        return HistorySummary(
            id=r["id"],
            access_token=r["access_token"] or "",
            created_at=r["created_at"],
            updated_at=r["updated_at"],
            verified_at=r["verified_at"],
            student_name=r["student_name"] or "",
            student_email=r["student_email"] or "",
            student_phone=r["student_phone"] or "",
            student_id=r["student_id"] or "",
            source_school=r["source_school"] or "",
            program_label=r["program_label"] or "",
            batch_id=r["batch_id"] or "",
            batch_name=r["batch_name"] or "",
            batch_year=int(r["batch_year"] or 0),
            total_courses=int(r["total_courses"] or 0),
            exempt_credits=float(r["exempt_credits"] or 0.0),
            remaining_credits=float(r["remaining_credits"] or 0.0),
            review_count=int(r["review_count"] or 0),
            status=r["status"] or "Chờ xác thực",
            version=int(r["version"] or 1),
            admin_note=r["admin_note"] or "",
        )

    def save_new_record(
        self,
        transcript: TranscriptData,
        report: ExemptionReport,
        image_bytes_list: list[bytes],
        student_email: str = "",
        student_phone: str = "",
        student_name_override: str = "",
        batch: Optional[AdmissionBatch] = None,
        status: str = "Chờ xác thực",
    ) -> tuple[str, str]:
        """Save a new student record and return (record_id, access_token)."""
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        rec_id = f"HS{datetime.now().strftime('%Y%m%d%H%M%S')}{uuid.uuid4().hex[:4].upper()}"
        token = secrets.token_urlsafe(12)
        active_batch = batch or self.get_active_batch()

        rec_img_dir = self.images_dir / rec_id
        saved_paths: list[str] = []
        if image_bytes_list:
            rec_img_dir.mkdir(parents=True, exist_ok=True)
            for idx, img_bytes in enumerate(image_bytes_list, start=1):
                fpath = rec_img_dir / f"page_{idx:02d}.jpg"
                fpath.write_bytes(img_bytes)
                saved_paths.append(str(fpath))

        stu = transcript.student_info
        final_name = (student_name_override or "").strip() or stu.ho_ten or "(Chưa rõ họ tên)"
        if not stu.ho_ten and student_name_override.strip():
            stu.ho_ten = student_name_override.strip()
            report.student_info.ho_ten = student_name_override.strip()

        prog = report.program
        review_cnt = sum(1 for d in report.decisions if d.status == "REVIEW")

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO history_records (
                    id, access_token, created_at, updated_at, verified_at,
                    student_name, student_email, student_phone, student_id,
                    source_school, program_label,
                    batch_id, batch_name, batch_year,
                    total_courses, exempt_credits, remaining_credits, review_count,
                    status, version, admin_note,
                    transcript_json, report_json, image_paths_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec_id,
                    token,
                    now,
                    now,
                    None,
                    final_name,
                    student_email.strip(),
                    student_phone.strip(),
                    stu.ma_sv or "",
                    stu.truong_cap_bang or "",
                    f"{prog.ten_nganh} — {prog.he_dao_tao}",
                    active_batch.id,
                    active_batch.name,
                    active_batch.year,
                    len(transcript.courses),
                    float(report.total_exempt_credits),
                    float(report.total_remaining_credits),
                    review_cnt,
                    status,
                    1,
                    "",
                    transcript.model_dump_json(),
                    report.model_dump_json(),
                    json.dumps(saved_paths, ensure_ascii=False),
                ),
            )
            conn.commit()
        return rec_id, token

    def verify_and_update_record(
        self,
        rec_id: str,
        report: ExemptionReport,
        admin_note: str = "",
        status: str = "Đã xác thực",
    ) -> Optional[HistoryRecord]:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        review_cnt = sum(1 for d in report.decisions if d.status == "REVIEW")
        verified_at = now if status == "Đã xác thực" else None
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE history_records
                SET updated_at = ?,
                    verified_at = COALESCE(?, verified_at),
                    exempt_credits = ?,
                    remaining_credits = ?,
                    review_count = ?,
                    status = ?,
                    version = version + 1,
                    admin_note = ?,
                    report_json = ?
                WHERE id = ?
                """,
                (
                    now,
                    verified_at,
                    float(report.total_exempt_credits),
                    float(report.total_remaining_credits),
                    review_cnt,
                    status,
                    admin_note.strip(),
                    report.model_dump_json(),
                    rec_id,
                ),
            )
            conn.commit()
        return self.get_record(rec_id)

    def update_record_batch(self, rec_id: str, batch: AdmissionBatch) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE history_records
                SET batch_id = ?, batch_name = ?, batch_year = ?
                WHERE id = ?
                """,
                (batch.id, batch.name, batch.year, rec_id),
            )
            conn.commit()

    def list_records(
        self,
        year: Optional[int] = None,
        batch_id: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 500,
    ) -> list[HistorySummary]:
        clauses: list[str] = []
        params: list[object] = []
        if year is not None:
            clauses.append("batch_year = ?")
            params.append(int(year))
        if batch_id:
            clauses.append("batch_id = ?")
            params.append(batch_id)
        if status:
            clauses.append("status = ?")
            params.append(status)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT id, access_token, created_at, updated_at, verified_at,
                       student_name, student_email, student_phone, student_id,
                       source_school, program_label, batch_id, batch_name, batch_year,
                       total_courses, exempt_credits, remaining_credits, review_count,
                       status, version, admin_note
                FROM history_records
                {where_sql}
                ORDER BY created_at DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        return [self._row_to_summary(r) for r in rows]

    def get_record(self, rec_id: str, token: Optional[str] = None) -> Optional[HistoryRecord]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM history_records WHERE id = ?", (rec_id,)
            ).fetchone()
        if row is None:
            return None
        if token is not None and (row["access_token"] or "") != token:
            return None

        summary = self._row_to_summary(row)
        transcript = TranscriptData.model_validate_json(row["transcript_json"])
        report = ExemptionReport.model_validate_json(row["report_json"])

        image_bytes_list: list[bytes] = []
        try:
            paths = json.loads(row["image_paths_json"] or "[]")
            for p_str in paths:
                p = Path(p_str)
                if p.exists():
                    image_bytes_list.append(p.read_bytes())
        except Exception:
            pass

        return HistoryRecord(
            summary=summary,
            transcript=transcript,
            report=report,
            image_bytes_list=image_bytes_list,
        )

    def delete_record(self, rec_id: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM history_records WHERE id = ?", (rec_id,))
            conn.commit()
        rec_img_dir = self.images_dir / rec_id
        if rec_img_dir.exists():
            shutil.rmtree(rec_img_dir, ignore_errors=True)

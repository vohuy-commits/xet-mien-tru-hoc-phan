"""SQLite-backed history store saving extracted transcripts, exemption reports & original images."""
from __future__ import annotations

import json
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
class HistorySummary:
    id: str
    created_at: str
    updated_at: str
    student_name: str
    student_id: str
    source_school: str
    program_label: str
    total_courses: int
    exempt_credits: float
    remaining_credits: float
    review_count: int
    status: str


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
                CREATE TABLE IF NOT EXISTS history_records (
                    id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    student_name TEXT,
                    student_id TEXT,
                    source_school TEXT,
                    program_label TEXT,
                    total_courses INTEGER,
                    exempt_credits REAL,
                    remaining_credits REAL,
                    review_count INTEGER,
                    status TEXT NOT NULL,
                    transcript_json TEXT NOT NULL,
                    report_json TEXT NOT NULL,
                    image_paths_json TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def save_new_record(
        self,
        transcript: TranscriptData,
        report: ExemptionReport,
        image_bytes_list: list[bytes],
        status: str = "Mới đọc",
    ) -> str:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        rec_id = f"HS_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:5].upper()}"

        rec_img_dir = self.images_dir / rec_id
        saved_rel_paths: list[str] = []
        if image_bytes_list:
            rec_img_dir.mkdir(parents=True, exist_ok=True)
            for idx, img_bytes in enumerate(image_bytes_list, start=1):
                fpath = rec_img_dir / f"page_{idx:02d}.jpg"
                fpath.write_bytes(img_bytes)
                saved_rel_paths.append(str(fpath))

        stu = transcript.student_info
        prog = report.program
        review_cnt = sum(1 for d in report.decisions if d.status == "REVIEW")

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO history_records (
                    id, created_at, updated_at,
                    student_name, student_id, source_school, program_label,
                    total_courses, exempt_credits, remaining_credits, review_count,
                    status, transcript_json, report_json, image_paths_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec_id,
                    now,
                    now,
                    stu.ho_ten or "(Chưa rõ họ tên)",
                    stu.ma_sv or "",
                    stu.truong_cap_bang or "",
                    f"{prog.ten_nganh} — {prog.he_dao_tao}",
                    len(transcript.courses),
                    float(report.total_exempt_credits),
                    float(report.total_remaining_credits),
                    review_cnt,
                    status,
                    transcript.model_dump_json(),
                    report.model_dump_json(),
                    json.dumps(saved_rel_paths, ensure_ascii=False),
                ),
            )
            conn.commit()
        return rec_id

    def update_record_report(
        self,
        rec_id: str,
        report: ExemptionReport,
        status: str = "Đã duyệt",
    ) -> None:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        review_cnt = sum(1 for d in report.decisions if d.status == "REVIEW")
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE history_records
                SET updated_at = ?,
                    exempt_credits = ?,
                    remaining_credits = ?,
                    review_count = ?,
                    status = ?,
                    report_json = ?
                WHERE id = ?
                """,
                (
                    now,
                    float(report.total_exempt_credits),
                    float(report.total_remaining_credits),
                    review_cnt,
                    status,
                    report.model_dump_json(),
                    rec_id,
                ),
            )
            conn.commit()

    def list_records(self, limit: int = 200) -> list[HistorySummary]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, created_at, updated_at, student_name, student_id,
                       source_school, program_label, total_courses,
                       exempt_credits, remaining_credits, review_count, status
                FROM history_records
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [
            HistorySummary(
                id=r["id"],
                created_at=r["created_at"],
                updated_at=r["updated_at"],
                student_name=r["student_name"] or "",
                student_id=r["student_id"] or "",
                source_school=r["source_school"] or "",
                program_label=r["program_label"] or "",
                total_courses=int(r["total_courses"] or 0),
                exempt_credits=float(r["exempt_credits"] or 0.0),
                remaining_credits=float(r["remaining_credits"] or 0.0),
                review_count=int(r["review_count"] or 0),
                status=r["status"] or "Mới đọc",
            )
            for r in rows
        ]

    def get_record(self, rec_id: str) -> Optional[HistoryRecord]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM history_records WHERE id = ?", (rec_id,)
            ).fetchone()
        if row is None:
            return None

        summary = HistorySummary(
            id=row["id"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            student_name=row["student_name"] or "",
            student_id=row["student_id"] or "",
            source_school=row["source_school"] or "",
            program_label=row["program_label"] or "",
            total_courses=int(row["total_courses"] or 0),
            exempt_credits=float(row["exempt_credits"] or 0.0),
            remaining_credits=float(row["remaining_credits"] or 0.0),
            review_count=int(row["review_count"] or 0),
            status=row["status"] or "Mới đọc",
        )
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

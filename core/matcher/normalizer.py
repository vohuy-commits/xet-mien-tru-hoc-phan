"""Text normalization, credit conversion (ĐVHT -> TC), and score resolution."""
from __future__ import annotations

import re
import unicodedata
from typing import Optional

from core.schemas import ExemptionRules, TranscriptCourse

LETTER_TO_10 = {
    "A+": 9.5,
    "A": 8.5,
    "B+": 7.8,
    "B": 7.0,
    "C+": 6.3,
    "C": 5.5,
    "D+": 5.0,
    "D": 4.5,
    "F": 3.0,
}


def normalize_course_name(name: str) -> str:
    """Normalize Vietnamese course name to accent-stripped, lowercase, single-spaced key."""
    if not name:
        return ""
    s = unicodedata.normalize("NFC", name).strip().lower()
    # Remove trailing (*) markers
    s = re.sub(r"\(\s*\*\s*\)", "", s)
    # Replace Vietnamese Đ/đ before NFKD stripping
    s = s.replace("đ", "d")
    nfkd = unicodedata.normalize("NFKD", s)
    no_accent = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    # Replace punctuation except hyphen and digits/letters
    cleaned = re.sub(r"[^a-z0-9\s\-&+]", " ", no_accent)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def convert_credits(course: TranscriptCourse, rules: ExemptionRules) -> tuple[float, Optional[str]]:
    """Convert transcript course volume to standard credits (TC).

    Returns (converted_tc, optional_warning_flag).
    """
    if course.khoi_luong is None:
        return 0.0, "Thiếu thông tin số tín chỉ/ĐVHT"

    if course.don_vi == "TC":
        return float(course.khoi_luong), None

    if course.don_vi == "DVHT":
        converted = round(float(course.khoi_luong) / rules.dvht_per_tc, 2)
        return (
            converted,
            f"Quy đổi từ {course.khoi_luong:g} ĐVHT → {converted:g} TC (tỷ lệ {rules.dvht_per_tc:g} ĐVHT/TC)",
        )

    if course.don_vi == "HE_SO":
        return (
            float(course.khoi_luong),
            f"Đơn vị gốc là Hệ số môn học Trung cấp ({course.khoi_luong:g}) — cần Hội đồng xác nhận quy đổi",
        )

    return float(course.khoi_luong), "Không rõ đơn vị khối lượng (TC hay ĐVHT)"


def resolve_effective_score_10(course: TranscriptCourse) -> Optional[float]:
    """Resolve effective 10-point score (considering retake L2, 4-point, or letter grade)."""
    if course.la_mon_mien:
        return None
    if course.diem_he_10 is not None:
        return float(course.diem_he_10)
    candidates = [s for s in (course.diem_thi_lai, course.diem_lan_1) if s is not None]
    if candidates:
        return float(max(candidates))
    if course.diem_chu:
        key = course.diem_chu.strip().upper()
        if key in LETTER_TO_10:
            return LETTER_TO_10[key]
    return None

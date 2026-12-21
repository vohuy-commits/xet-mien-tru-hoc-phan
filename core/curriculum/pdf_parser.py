"""Parse university curriculum PDFs (e.g. NNA 2026 VB1/VB2/Liên thông) & Excel files."""
from __future__ import annotations

import io
import json
import re
import unicodedata
from pathlib import Path
from typing import Optional

import pandas as pd
import pdfplumber

from core.config import CURRICULUM_STORE_PATH
from core.schemas import CurriculumCourse, CurriculumProgram


def _clean_text(val: Optional[str]) -> str:
    if not val:
        return ""
    s = unicodedata.normalize("NFC", str(val))
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _parse_credit_cell(raw: str) -> tuple[Optional[float], bool]:
    """Parse credit cell like '3', '1(*)', '3 (*)' -> (float|None, khong_tinh_gpa)."""
    s = _clean_text(raw)
    if not s:
        return None, False
    khong_tinh_gpa = "(*)" in s or "*" in s
    m = re.search(r"\d+(?:[.,]\d+)?", s)
    if not m:
        return None, khong_tinh_gpa
    return float(m.group(0).replace(",", ".")), khong_tinh_gpa


def _slugify(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text)
    ascii_str = "".join(c for c in nfkd if not unicodedata.combining(c))
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", ascii_str.lower()).strip("-")
    return slug or "curriculum"


def _extract_header_info(page_text: str) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """Extract (truong, ten_nganh, he_dao_tao) from a curriculum PDF page."""
    lines = [_clean_text(ln) for ln in page_text.splitlines() if _clean_text(ln)]
    truong: Optional[str] = None
    ten_nganh: Optional[str] = None
    he_dao_tao: Optional[str] = None

    for ln in lines[:10]:
        upper = ln.upper()
        if "TRƯỜNG ĐẠI HỌC" in upper or "HỌC VIỆN" in upper or "TRƯỜNG CAO ĐẲNG" in upper:
            truong = ln
        m = re.search(r"NGÀNH\s*:\s*(.+)", ln, flags=re.IGNORECASE)
        if m:
            raw_nganh = m.group(1).strip()
            parts = re.split(r"\s*[–—\-]\s*", raw_nganh, maxsplit=1)
            ten_nganh = parts[0].strip()
            he_dao_tao = parts[1].strip() if len(parts) > 1 else "Chính quy"

    return truong, ten_nganh, he_dao_tao


def parse_curriculum_pdf(pdf_source: bytes | str | Path) -> list[CurriculumProgram]:
    """Parse a multi-program curriculum PDF into structured CurriculumProgram objects."""
    stream = io.BytesIO(pdf_source) if isinstance(pdf_source, bytes) else open(pdf_source, "rb")
    programs: list[CurriculumProgram] = []
    current_prog: Optional[CurriculumProgram] = None
    current_semester = "Học kì 1"
    in_thesis_replacement_block = False
    elective_group_counter = 0
    # Remember column indices per program so continuation pages without headers still map cleanly
    col_idx_stt = 0
    col_idx_name = 1
    col_idx_tc = 2
    col_idx_note = 3

    try:
        with pdfplumber.open(stream) as pdf:
            for page in pdf.pages:
                page_text = page.extract_text() or ""
                truong, ten_nganh, he_dao_tao = _extract_header_info(page_text)

                if ten_nganh:
                    prog_id = _slugify(f"{ten_nganh}-{he_dao_tao or ''}")
                    current_prog = CurriculumProgram(
                        id=prog_id,
                        truong=truong or "",
                        ten_nganh=ten_nganh,
                        he_dao_tao=he_dao_tao or "Chính quy",
                        courses=[],
                        warnings=[],
                    )
                    programs.append(current_prog)
                    current_semester = "Học kì 1"
                    in_thesis_replacement_block = False
                    elective_group_counter = 0

                if current_prog is None:
                    continue

                tables = page.extract_tables() or []
                for table in tables:
                    for row in table:
                        if not row:
                            continue
                        cells = [_clean_text(c) for c in row]
                        non_empty = [c for c in cells if c]
                        if not non_empty:
                            continue

                        joined_upper = " ".join(non_empty).upper()

                        # Detect header row & dynamically map column indices (handles merged Word spacer columns)
                        if any(c.upper() in ("TT", "STT") for c in non_empty) and "HỌC PHẦN" in joined_upper:
                            for idx, val in enumerate(cells):
                                vu = val.upper()
                                if vu in ("TT", "STT"):
                                    col_idx_stt = idx
                                elif "HỌC PHẦN" in vu or "TÊN MÔN" in vu:
                                    col_idx_name = idx
                                elif "TÍN CHỈ" in vu or "SỐ TC" in vu:
                                    col_idx_tc = idx
                                elif "GHI CHÚ" in vu:
                                    col_idx_note = idx
                            continue

                        # Total row
                        if "TỔNG CỘNG" in joined_upper:
                            for val in reversed(non_empty):
                                tc_val, _ = _parse_credit_cell(val)
                                if tc_val is not None:
                                    current_prog.tong_tin_chi = tc_val
                                    break
                            in_thesis_replacement_block = False
                            continue

                        # Semester banner row (e.g., "Học kì 1")
                        sem_match = re.search(
                            r"Học\s*k[ìiỳ]\s*\d+", " ".join(non_empty), flags=re.IGNORECASE
                        )
                        if sem_match and len(non_empty) <= 3:
                            current_semester = sem_match.group(0)
                            in_thesis_replacement_block = False
                            continue

                        def _pick(idx: int, fallback_start: int, fallback_end: int) -> str:
                            if idx < len(cells) and cells[idx]:
                                return cells[idx]
                            for k in range(max(0, fallback_start), min(len(cells), fallback_end)):
                                if cells[k]:
                                    return cells[k]
                            return ""

                        col_stt = _pick(col_idx_stt, 0, col_idx_name)
                        col_name = _pick(col_idx_name, col_idx_stt + 1, col_idx_tc)
                        col_tc = _pick(col_idx_tc, col_idx_tc, col_idx_note if col_idx_note > col_idx_tc else len(cells))
                        col_note = _pick(col_idx_note, col_idx_note, len(cells)) if col_idx_note > col_idx_tc else ""

                        # Fallback if row has different column count than header page (e.g. page 2 continuation)
                        if not col_name and len(non_empty) >= 2:
                            if re.fullmatch(r"\d+", non_empty[0]):
                                col_stt = non_empty[0]
                                col_name = non_empty[1]
                                col_tc = non_empty[2] if len(non_empty) > 2 else ""
                            else:
                                col_stt = ""
                                col_name = non_empty[0]
                                col_tc = non_empty[1] if len(non_empty) > 1 else ""

                        if not col_name:
                            continue

                        tc_val, khong_tinh_gpa = _parse_credit_cell(col_tc)
                        name_lower = col_name.lower()

                        # Detect GDQP / GDTC even if (*) missing
                        if "giáo dục quốc phòng" in name_lower or "giáo dục thể chất" in name_lower:
                            khong_tinh_gpa = True

                        # Detect thesis / replacement block
                        is_thesis_header = (
                            "khóa luận" in name_lower or "khoá luận" in name_lower
                        )
                        if is_thesis_header:
                            in_thesis_replacement_block = True
                            current_prog.courses.append(
                                CurriculumCourse(
                                    hoc_ki=current_semester,
                                    stt=col_stt or None,
                                    ten_hoc_phan=col_name,
                                    so_tin_chi=tc_val,
                                    khong_tinh_gpa=khong_tinh_gpa,
                                    la_khoa_luan_hoac_thay_the=True,
                                    ghi_chu=col_note or None,
                                )
                            )
                            continue

                        la_tu_chon = False
                        nhom_tu_chon: Optional[str] = None
                        la_thay_the = False

                        # Empty STT means either continuation of merged elective group or thesis replacement
                        if not col_stt:
                            if in_thesis_replacement_block:
                                la_thay_the = True
                            elif current_prog.courses:
                                prev = current_prog.courses[-1]
                                if not prev.nhom_tu_chon:
                                    elective_group_counter += 1
                                    group_id = f"{current_semester}-TC{elective_group_counter}"
                                    prev.la_tu_chon = True
                                    prev.nhom_tu_chon = group_id
                                la_tu_chon = True
                                nhom_tu_chon = prev.nhom_tu_chon
                        else:
                            # Numbered row inside thesis block (e.g., STT 4 in HK8 NNA VB1)
                            if in_thesis_replacement_block:
                                la_thay_the = True

                        current_prog.courses.append(
                            CurriculumCourse(
                                hoc_ki=current_semester,
                                stt=col_stt or None,
                                ten_hoc_phan=col_name,
                                so_tin_chi=tc_val,
                                khong_tinh_gpa=khong_tinh_gpa,
                                la_tu_chon=la_tu_chon,
                                nhom_tu_chon=nhom_tu_chon,
                                la_khoa_luan_hoac_thay_the=la_thay_the,
                                ghi_chu=col_note or None,
                            )
                        )
    finally:
        if not isinstance(pdf_source, bytes):
            stream.close()

    # Deduplicate identical course names within the same semester (e.g. duplicate rows in source PDF)
    for prog in programs:
        deduped: list[CurriculumCourse] = []
        seen_in_sem: set[tuple[str, str]] = set()
        seen_global: dict[str, str] = {}
        for c in prog.courses:
            name_key = c.ten_hoc_phan.lower().strip()
            sem_key = (c.hoc_ki.lower().strip(), name_key)
            if sem_key in seen_in_sem:
                prog.warnings.append(
                    f"Đã tự động bỏ dòng trùng lặp trong PDF gốc: '{c.ten_hoc_phan}' ({c.hoc_ki})."
                )
                continue
            seen_in_sem.add(sem_key)
            if name_key in seen_global:
                prog.warnings.append(
                    f"Phát hiện học phần trùng tên ở 2 học kì: '{c.ten_hoc_phan}' ({seen_global[name_key]} và {c.hoc_ki})."
                )
            else:
                seen_global[name_key] = c.hoc_ki
            deduped.append(c)
        prog.courses = deduped

    return programs


def parse_curriculum_excel(
    file_bytes: bytes,
    ten_nganh: str,
    he_dao_tao: str,
    truong: str = "",
) -> CurriculumProgram:
    """Import a curriculum from an Excel (.xlsx) table with columns: Học kì, Học phần, Số tín chỉ."""
    df = pd.read_excel(io.BytesIO(file_bytes))
    cols_lower = {c.lower().strip(): c for c in df.columns}

    def _find_col(candidates: list[str]) -> Optional[str]:
        for cand in candidates:
            for k, orig in cols_lower.items():
                if cand in k:
                    return orig
        return None

    col_hk = _find_col(["học kì", "hoc ki", "học kỳ", "hoc ky", "semester"])
    col_name = _find_col(["học phần", "hoc phan", "tên môn", "ten mon", "môn học", "course"])
    col_tc = _find_col(["tín chỉ", "tin chi", "tc", "credit"])
    col_stt = _find_col(["stt", "tt"])
    col_note = _find_col(["ghi chú", "ghi chu", "note"])

    if not col_name:
        raise ValueError("File Excel cần có cột tên học phần (VD: 'Học phần' hoặc 'Tên môn').")

    courses: list[CurriculumCourse] = []
    for _, row in df.iterrows():
        name = _clean_text(row.get(col_name))
        if not name or name.lower() == "nan":
            continue
        hk = _clean_text(row.get(col_hk)) if col_hk else "Học kì 1"
        if not hk or hk.lower() == "nan":
            hk = "Học kì 1"
        raw_tc = "" if (not col_tc or pd.isna(row.get(col_tc))) else str(row.get(col_tc))
        tc_val, khong_tinh_gpa = _parse_credit_cell(raw_tc)
        stt = "" if (not col_stt or pd.isna(row.get(col_stt))) else _clean_text(row.get(col_stt))
        note = "" if (not col_note or pd.isna(row.get(col_note))) else _clean_text(row.get(col_note))
        courses.append(
            CurriculumCourse(
                hoc_ki=hk,
                stt=stt or None,
                ten_hoc_phan=name,
                so_tin_chi=tc_val,
                khong_tinh_gpa=khong_tinh_gpa,
                ghi_chu=note or None,
            )
        )

    total_tc = sum(c.so_tin_chi for c in courses if c.so_tin_chi and not c.khong_tinh_gpa)
    return CurriculumProgram(
        id=_slugify(f"{ten_nganh}-{he_dao_tao}"),
        truong=truong,
        ten_nganh=ten_nganh,
        he_dao_tao=he_dao_tao,
        tong_tin_chi=total_tc or None,
        courses=courses,
    )


def is_vb1_program(program: CurriculumProgram) -> bool:
    """Return True if the program is Văn bằng 1 (excludes Văn bằng 2 & Liên thông)."""
    he_norm = unicodedata.normalize("NFKD", program.he_dao_tao or "").lower()
    he_ascii = "".join(c for c in he_norm if not unicodedata.combining(c))
    if "van bang 2" in he_ascii or "vb2" in he_ascii or "lien thong" in he_ascii:
        return False
    return True


def filter_vb1_only(programs: list[CurriculumProgram]) -> list[CurriculumProgram]:
    """Filter curricula to keep only Văn bằng 1 programs."""
    return [p for p in programs if is_vb1_program(p)]


def load_saved_curricula(path: Path = CURRICULUM_STORE_PATH) -> list[CurriculumProgram]:
    if not path.exists():
        return []
    raw = json.loads(path.read_text(encoding="utf-8"))
    return [CurriculumProgram.model_validate(item) for item in raw]


def save_curricula(
    programs: list[CurriculumProgram], path: Path = CURRICULUM_STORE_PATH
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = [p.model_dump() for p in programs]
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

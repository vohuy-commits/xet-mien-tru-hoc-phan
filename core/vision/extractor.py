"""Multi-page transcript extraction orchestrator with post-validation sanity checks."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

from core.ai_providers import get_ai_provider
from core.config import AIConfig
from core.schemas import StudentInfo, TranscriptCourse, TranscriptData
from core.vision.preprocessor import (
    PreprocessOptions,
    PreprocessResult,
    preprocess_transcript_image,
)


@dataclass
class ExtractionOutput:
    transcript: TranscriptData
    preprocessed_pages: list[PreprocessResult]


def _merge_student_info(base: StudentInfo, incoming: StudentInfo) -> StudentInfo:
    merged = base.model_dump()
    for field_name, val in incoming.model_dump().items():
        if merged.get(field_name) in (None, "") and val not in (None, ""):
            merged[field_name] = val
    return StudentInfo.model_validate(merged)


def _normalize_course_scores(course: TranscriptCourse) -> TranscriptCourse:
    """Resolve final 10-point score from L1/L2 retake columns and detect M (exempt) markers."""
    if course.diem_chu and course.diem_chu.strip().upper() == "M":
        course.la_mon_mien = True

    if course.diem_he_10 is None and not course.la_mon_mien:
        candidates = [s for s in (course.diem_thi_lai, course.diem_lan_1) if s is not None]
        if candidates:
            course.diem_he_10 = max(candidates)
    elif course.diem_thi_lai is not None and course.diem_he_10 is not None:
        if course.diem_thi_lai > course.diem_he_10:
            course.diem_he_10 = course.diem_thi_lai

    return course


def run_sanity_checks(transcript: TranscriptData) -> list[str]:
    """Cross-validate extracted courses: missing STT numbers, credit sum, occluded cells."""
    warnings: list[str] = list(transcript.validation_warnings)

    if not transcript.courses:
        warnings.append("Không trích xuất được môn học nào từ ảnh tải lên.")
        return warnings

    # 1. Check STT continuity per section (phan)
    by_section: dict[str, list[int]] = {}
    for c in transcript.courses:
        if c.stt is not None:
            sec = c.phan or "default"
            by_section.setdefault(sec, []).append(c.stt)

    for sec, stts in by_section.items():
        unique_stts = sorted(set(stts))
        if len(unique_stts) >= 3:
            expected = set(range(unique_stts[0], unique_stts[-1] + 1))
            missing = sorted(expected - set(unique_stts))
            if missing and len(missing) <= 10:
                sec_label = f" ({sec})" if sec != "default" else ""
                warnings.append(
                    f"Phát hiện khả năng thiếu dòng STT{sec_label}: {', '.join(map(str, missing))}. Hãy đối chiếu lại ảnh gốc."
                )

    # 2. Check reported total credits vs extracted sum (only for non-GPA-excluded TC courses)
    if transcript.reported_total_credits is not None:
        extracted_sum = sum(
            c.khoi_luong
            for c in transcript.courses
            if c.khoi_luong is not None and not c.khong_tinh_gpa
        )
        diff = abs(extracted_sum - transcript.reported_total_credits)
        if diff > 3.0:
            warnings.append(
                f"Tổng khối lượng đọc được ({extracted_sum:.1f}) chênh lệch so với tổng ghi trên bảng điểm ({transcript.reported_total_credits:.1f}). Vui lòng kiểm tra có thiếu trang hoặc môn không tính GPA."
            )

    # 3. Check occluded / noisy rows
    noisy_rows = [c for c in transcript.courses if c.canh_bao_nhieu]
    if noisy_rows:
        warnings.append(
            f"Có {len(noisy_rows)} môn có dấu hiệu bị dấu mộc/mờ che khuất — vui lòng rà soát ở bảng đối chiếu."
        )

    # 4. Check DVHT or M courses present
    dvht_count = sum(1 for c in transcript.courses if c.don_vi == "DVHT")
    if dvht_count > 0:
        warnings.append(
            f"Bảng điểm có {dvht_count} môn tính theo Đơn vị học trình (ĐVHT) — hệ thống sẽ tự động quy đổi sang Tín chỉ theo hệ số cấu hình."
        )

    m_count = sum(1 for c in transcript.courses if c.la_mon_mien)
    if m_count > 0:
        warnings.append(
            f"Bảng điểm có {m_count} môn ghi điểm 'M' (đã miễn ở trường trước)."
        )

    return warnings


def extract_transcript_from_images(
    image_bytes_list: list[bytes],
    ai_config: AIConfig,
    preprocess_options: Optional[PreprocessOptions] = None,
    progress_callback: Optional[Callable[[int, int, str], None]] = None,
) -> ExtractionOutput:
    """Preprocess and extract structured transcript data from 1 or more page images."""
    provider = get_ai_provider(ai_config)
    preprocessed_pages: list[PreprocessResult] = []
    merged_info = StudentInfo()
    all_courses: list[TranscriptCourse] = []
    reported_total_credits: Optional[float] = None
    reported_gpa_10: Optional[float] = None
    reported_gpa_4: Optional[float] = None
    xep_loai: Optional[str] = None
    page_warnings: list[str] = []

    total = len(image_bytes_list)
    for idx, raw_bytes in enumerate(image_bytes_list, start=1):
        if progress_callback:
            progress_callback(idx, total, f"Đang tiền xử lý ảnh trang {idx}/{total}...")

        prep = preprocess_transcript_image(raw_bytes, preprocess_options)
        preprocessed_pages.append(prep)
        for w in prep.warnings:
            page_warnings.append(f"[Trang {idx}] {w}")

        if progress_callback:
            progress_callback(idx, total, f"Đang đọc bảng điểm trang {idx}/{total} bằng AI...")

        # Send dual image (original + stamp-cleaned) when noticeable red stamps are detected
        use_dual = prep.red_stamp_ratio > 0.6
        page_data = provider.extract_transcript_page(
            original_image_bytes=prep.original_bytes,
            cleaned_image_bytes=prep.cleaned_bytes,
            page_num=idx,
            use_dual_image=use_dual,
        )

        merged_info = _merge_student_info(merged_info, page_data.student_info)
        for c in page_data.courses:
            all_courses.append(_normalize_course_scores(c))

        if page_data.reported_total_credits is not None:
            reported_total_credits = page_data.reported_total_credits
        if page_data.reported_gpa_10 is not None:
            reported_gpa_10 = page_data.reported_gpa_10
        if page_data.reported_gpa_4 is not None:
            reported_gpa_4 = page_data.reported_gpa_4
        if page_data.xep_loai:
            xep_loai = page_data.xep_loai

    transcript = TranscriptData(
        student_info=merged_info,
        courses=all_courses,
        reported_total_credits=reported_total_credits,
        reported_gpa_10=reported_gpa_10,
        reported_gpa_4=reported_gpa_4,
        xep_loai=xep_loai,
        validation_warnings=page_warnings,
    )
    transcript.validation_warnings = run_sanity_checks(transcript)

    return ExtractionOutput(
        transcript=transcript,
        preprocessed_pages=preprocessed_pages,
    )

"""End-to-end verification script for CV preprocessing, PDF curriculum parsing, exemption engine & Excel export."""
from __future__ import annotations

import io
import sys
from pathlib import Path

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.curriculum.pdf_parser import parse_curriculum_pdf
from core.export.excel_exporter import export_exemption_report_excel
from core.matcher.exemption_engine import evaluate_exemptions
from core.schemas import ExemptionRules, StudentInfo, TranscriptCourse, TranscriptData
from core.vision.preprocessor import PreprocessOptions, preprocess_transcript_image


def test_opencv_on_all_sample_images() -> None:
    sample_dir = ROOT / "bang-diem-mau"
    images = sorted(sample_dir.glob("*.jpg"))
    assert len(images) > 0, "No sample images found in bang-diem-mau/"
    print(f"\n[1/3] Testing OpenCV preprocessing on {len(images)} real transcript images:")
    for img_path in images:
        res = preprocess_transcript_image(
            img_path.read_bytes(),
            PreprocessOptions(remove_red_stamps=True, enhance_contrast=True),
        )
        assert res.width > 500 and res.height > 500
        assert len(res.cleaned_bytes) > 10_000
        print(
            f"  - {img_path.name[:24]}... | {res.width}x{res.height} | blur={res.blur_score:.1f} | red_stamp={res.red_stamp_ratio:.2f}% | warnings={len(res.warnings)}"
        )


def test_curriculum_pdf_parser() -> list:
    pdf_path = ROOT / "chuong-trinh-dao-tao" / "Chương trình đào tạo ngành NNA - 2026.pdf"
    assert pdf_path.exists(), f"Missing curriculum PDF: {pdf_path}"
    programs = parse_curriculum_pdf(pdf_path)
    print(f"\n[2/3] Testing Curriculum PDF parser on {pdf_path.name}:")
    assert len(programs) == 3, f"Expected 3 programs (VB1, VB2, Liên thông), got {len(programs)}"
    for p in programs:
        electives = sum(1 for c in p.courses if c.la_tu_chon)
        print(
            f"  - {p.ten_nganh} | {p.he_dao_tao} | {len(p.courses)} học phần | Tổng TC={p.tong_tin_chi} | Tự chọn={electives} | Warnings={len(p.warnings)}"
        )
        for w in p.warnings:
            print(f"      ! {w}")
    return programs


def test_exemption_engine_and_excel(programs: list) -> None:
    print("\n[3/3] Testing 3-Tier Exemption Engine + Guardrails + Excel Export:")
    vb1 = programs[0]
    transcript = TranscriptData(
        student_info=StudentInfo(
            ho_ten="NGUYỄN VĂN KIỂM THỬ",
            ngay_sinh="01/01/1995",
            truong_cap_bang="Trường ĐH Mẫu",
            nganh_dao_tao="Sư phạm Tiểu học",
            trinh_do="Đại học",
            nam_tot_nghiep=2023,
        ),
        courses=[
            TranscriptCourse(stt=1, ten_mon="Triết học Mác - Lênin", khoi_luong=3, don_vi="TC", diem_he_10=7.5),
            TranscriptCourse(stt=2, ten_mon="Kinh tế chính trị Mác Lênin", khoi_luong=2, don_vi="TC", diem_chu="M", la_mon_mien=True),
            TranscriptCourse(stt=3, ten_mon="CNXHKH", khoi_luong=2, don_vi="TC", diem_he_10=8.0),
            TranscriptCourse(stt=4, ten_mon="Tâm lý học ĐC", khoi_luong=3, don_vi="DVHT", diem_he_10=6.5),
            TranscriptCourse(stt=5, ten_mon="Giáo dục quốc phòng HP1 (*)", khoi_luong=3, don_vi="TC", diem_he_10=7.0, khong_tinh_gpa=True),
            TranscriptCourse(stt=6, ten_mon="Giáo dục quốc phòng HP2 (*)", khoi_luong=2, don_vi="TC", diem_he_10=7.5, khong_tinh_gpa=True),
            TranscriptCourse(stt=7, ten_mon="Cầu lông 1", khoi_luong=2, don_vi="TC", diem_he_10=7.7, khong_tinh_gpa=True),
            # Guardrail test: MUST NOT match English courses!
            TranscriptCourse(stt=8, ten_mon="NGỮ ÂM TIẾNG VIỆT", khoi_luong=2, don_vi="TC", diem_he_10=6.0),
            TranscriptCourse(stt=9, ten_mon="NGỮ PHÁP", khoi_luong=4, don_vi="TC", diem_he_10=5.0),
            # Low score test: MUST NOT be exempted
            TranscriptCourse(stt=10, ten_mon="Pháp luật đại cương", khoi_luong=2, don_vi="TC", diem_he_10=4.0),
        ],
    )
    rules = ExemptionRules(
        min_score_10=5.0,
        dvht_per_tc=1.5,
        allow_previously_exempted_m=False,
        use_llm_reasoning=False,  # Deterministic offline verification
    )
    report = evaluate_exemptions(transcript, vb1, rules)

    by_name = {d.curriculum_course.ten_hoc_phan: d for d in report.decisions}

    assert by_name["Triết học Mác-Lênin"].status == "EXEMPT"
    assert by_name["Chủ nghĩa xã hội khoa học"].status == "EXEMPT"
    assert by_name["Kinh tế chính trị Mác-Lênin"].status == "REVIEW"  # Because of 'M'
    assert by_name["Tâm Lý học đại cương"].status == "EXEMPT"  # 3 DVHT / 1.5 = 2 TC >= 2 TC
    assert by_name["Giáo dục quốc phòng"].status == "EXEMPT"  # N-to-1 merge HP1 + HP2
    assert by_name["Giáo dục thể chất 1"].status == "EXEMPT"  # Cầu lông 1
    assert by_name["Pháp luật đại cương"].status == "NOT_EXEMPT"  # Score 4.0 < 5.0
    assert by_name["Ngữ âm và âm vị học"].status == "NOT_EXEMPT"  # Guardrail blocked Ngữ âm tiếng Việt
    assert by_name["Ngữ pháp & Viết"].status == "NOT_EXEMPT"  # Guardrail blocked Ngữ pháp

    print(
        f"  - Exemption summary: {report.total_exempt_credits:g} TC exempt ({report.exemption_percent}%), {report.total_review_credits:g} TC review"
    )

    xlsx_bytes = export_exemption_report_excel(report, transcript)
    wb = load_workbook(io.BytesIO(xlsx_bytes))
    assert wb.sheetnames == ["Phieu Xet Mien Tru", "Bang Diem Trich Xuat"]
    assert wb["Phieu Xet Mien Tru"].max_row > 20
    assert wb["Bang Diem Trich Xuat"].max_row == 11
    print(f"  - Excel export verified ({len(xlsx_bytes):,} bytes, 2 sheets)")


if __name__ == "__main__":
    test_opencv_on_all_sample_images()
    progs = test_curriculum_pdf_parser()
    test_exemption_engine_and_excel(progs)
    print("\nALL VERIFICATION CHECKS PASSED!")

"""Export ExemptionReport and extracted TranscriptData to formatted Excel (.xlsx)."""
from __future__ import annotations

import io
from datetime import datetime

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from core.schemas import ExemptionReport, TranscriptData

STATUS_LABELS = {
    "EXEMPT": "Đề xuất Miễn",
    "REVIEW": "Cần xem xét",
    "NOT_EXEMPT": "Không miễn",
}

STATUS_FILLS = {
    "EXEMPT": PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid"),
    "REVIEW": PatternFill(start_color="FEF9C3", end_color="FEF9C3", fill_type="solid"),
    "NOT_EXEMPT": PatternFill(start_color="F3F4F6", end_color="F3F4F6", fill_type="solid"),
}

HEADER_FILL = PatternFill(start_color="1D4ED8", end_color="1D4ED8", fill_type="solid")
HEADER_FONT = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
TITLE_FONT = Font(name="Calibri", size=14, bold=True, color="1E3A8A")
SUBTITLE_FONT = Font(name="Calibri", size=11, bold=True)
BODY_FONT = Font(name="Calibri", size=10)
THIN_BORDER = Border(
    left=Side(style="thin", color="D1D5DB"),
    right=Side(style="thin", color="D1D5DB"),
    top=Side(style="thin", color="D1D5DB"),
    bottom=Side(style="thin", color="D1D5DB"),
)


def export_exemption_report_excel(
    report: ExemptionReport,
    transcript: TranscriptData,
) -> bytes:
    """Generate a 2-sheet Excel workbook: (1) Phiếu xét miễn trừ, (2) Bảng điểm trích xuất."""
    wb = Workbook()

    # === Sheet 1: Phiếu xét miễn trừ ===
    ws = wb.active
    ws.title = "Phieu Xet Mien Tru"

    ws.merge_cells("A1:K1")
    ws["A1"] = "PHIẾU ĐỀ XUẤT XÉT MIỄN TRỪ HỌC PHẦN"
    ws["A1"].font = TITLE_FONT
    ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 28

    stu = report.student_info
    prog = report.program
    info_rows = [
        ("Họ và tên sinh viên:", stu.ho_ten or "—", "Ngành xét tuyển:", f"{prog.ten_nganh} ({prog.he_dao_tao})"),
        ("Ngày sinh / Mã SV:", f"{stu.ngay_sinh or '—'} / {stu.ma_sv or '—'}", "Trường cấp bằng cũ:", stu.truong_cap_bang or "—"),
        ("Ngành cũ / Trình độ:", f"{stu.nganh_dao_tao or '—'} ({stu.trinh_do or '—'})", "Năm tốt nghiệp:", str(stu.nam_tot_nghiep or "—")),
        (
            "Tổng TC được miễn:",
            f"{report.total_exempt_credits:g} TC ({report.exemption_percent}%)",
            "TỔNG TC CẦN PHẢI HỌC:",
            f"{report.total_remaining_credits:g} TC (Cần xem xét: {report.total_review_credits:g} TC | Ngày xuất: {datetime.now().strftime('%d/%m/%Y')})",
        ),
    ]

    for r_idx, (l1, v1, l2, v2) in enumerate(info_rows, start=3):
        ws.cell(row=r_idx, column=1, value=l1).font = SUBTITLE_FONT
        ws.merge_cells(start_row=r_idx, start_column=2, end_row=r_idx, end_column=5)
        ws.cell(row=r_idx, column=2, value=v1).font = BODY_FONT
        ws.cell(row=r_idx, column=6, value=l2).font = SUBTITLE_FONT
        ws.merge_cells(start_row=r_idx, start_column=7, end_row=r_idx, end_column=11)
        ws.cell(row=r_idx, column=7, value=v2).font = BODY_FONT

    headers = [
        "STT",
        "Học kì",
        "Học phần trong CTĐT",
        "TC CTĐT",
        "Môn tương đương trên bảng điểm",
        "TC quy đổi",
        "Điểm (thang 10)",
        "Tầng khớp",
        "Độ tin cậy",
        "Kết quả xét",
        "Giải trình & Ghi chú",
    ]
    header_row = 8
    ws.row_dimensions[header_row].height = 26
    for c_idx, h in enumerate(headers, start=1):
        cell = ws.cell(row=header_row, column=c_idx, value=h)
        cell.font = HEADER_FONT
        cell.fill = HEADER_FILL
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = THIN_BORDER

    for idx, dec in enumerate(report.decisions, start=1):
        row_num = header_row + idx
        cur = dec.curriculum_course
        matched_names = (
            "; ".join(
                f"{m.ten_mon} ({m.khoi_luong:g} {m.don_vi})"
                if m.khoi_luong is not None
                else m.ten_mon
                for m in dec.matched_transcript_courses
            )
            if dec.matched_transcript_courses
            else "—"
        )
        score_display = (
            "M (Miễn)"
            if any(m.la_mon_mien for m in dec.matched_transcript_courses)
            else (f"{dec.effective_score_10:g}" if dec.effective_score_10 is not None else "—")
        )
        notes = dec.reason
        if dec.flags:
            notes += " | Lưu ý: " + "; ".join(dec.flags)

        values = [
            idx,
            cur.hoc_ki,
            cur.ten_hoc_phan + (" (*)" if cur.khong_tinh_gpa else ""),
            cur.so_tin_chi if cur.so_tin_chi is not None else "",
            matched_names,
            dec.converted_credits if dec.matched_transcript_courses else "",
            score_display,
            dec.match_tier,
            f"{int(dec.confidence * 100)}%" if dec.confidence > 0 else "—",
            STATUS_LABELS.get(dec.status, dec.status),
            notes,
        ]
        fill = STATUS_FILLS.get(dec.status)
        for c_idx, val in enumerate(values, start=1):
            cell = ws.cell(row=row_num, column=c_idx, value=val)
            cell.font = BODY_FONT
            cell.border = THIN_BORDER
            if c_idx in (1, 4, 6, 7, 8, 9, 10):
                cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            else:
                cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
            if c_idx == 10 and fill is not None:
                cell.fill = fill
                cell.font = Font(name="Calibri", size=10, bold=True)

    col_widths = [6, 11, 34, 9, 34, 11, 13, 12, 11, 16, 46]
    for i, w in enumerate(col_widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w

    # === Sheet 2: Bảng điểm trích xuất ===
    ws2 = wb.create_sheet(title="Bang Diem Trich Xuat")
    tr_headers = [
        "STT",
        "Trang",
        "Phần",
        "Mã môn",
        "Tên môn gốc",
        "Khối lượng",
        "Đơn vị",
        "Điểm L1",
        "Thi lại",
        "Điểm hệ 10",
        "Điểm hệ 4",
        "Điểm chữ",
        "Miễn (M)",
        "Cảnh báo nhiễu",
    ]
    for c_idx, h in enumerate(tr_headers, start=1):
        cell = ws2.cell(row=1, column=c_idx, value=h)
        cell.font = HEADER_FONT
        cell.fill = HEADER_FILL
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = THIN_BORDER

    for r_idx, tc in enumerate(transcript.courses, start=2):
        vals = [
            tc.stt if tc.stt is not None else r_idx - 1,
            tc.trang,
            tc.phan or "",
            tc.ma_mon or "",
            tc.ten_mon,
            tc.khoi_luong if tc.khoi_luong is not None else "",
            tc.don_vi,
            tc.diem_lan_1 if tc.diem_lan_1 is not None else "",
            tc.diem_thi_lai if tc.diem_thi_lai is not None else "",
            tc.diem_he_10 if tc.diem_he_10 is not None else "",
            tc.diem_he_4 if tc.diem_he_4 is not None else "",
            tc.diem_chu or "",
            "Có" if tc.la_mon_mien else "",
            tc.canh_bao_nhieu or "",
        ]
        for c_idx, val in enumerate(vals, start=1):
            cell = ws2.cell(row=r_idx, column=c_idx, value=val)
            cell.font = BODY_FONT
            cell.border = THIN_BORDER
            cell.alignment = Alignment(
                horizontal="left" if c_idx in (3, 5, 14) else "center",
                vertical="center",
                wrap_text=True,
            )

    tr_widths = [6, 7, 18, 12, 36, 11, 9, 9, 9, 11, 10, 10, 10, 30]
    for i, w in enumerate(tr_widths, start=1):
        ws2.column_dimensions[get_column_letter(i)].width = w

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()

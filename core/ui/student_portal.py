"""Read-only personal record view for students accessing via their unique link (?record=...&token=...)."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from core.export.excel_exporter import export_exemption_report_excel
from core.notifications.email_queue import build_student_record_link
from core.storage.history_store import HistoryRecord


def render_student_record_view(record: HistoryRecord, base_url: str = "") -> None:
    """Render official read-only exemption record page for a student's personal link."""
    s = record.summary
    report = record.report
    transcript = record.transcript
    prog = report.program

    is_verified = s.status == "Đã xác thực"
    if is_verified:
        note_html = (
            f"<div style='margin-top:0.35rem;'><strong>Ghi chú cán bộ đào tạo:</strong> {s.admin_note}</div>"
            if s.admin_note
            else ""
        )
        st.markdown(
            f"""
            <div style="background:#F0FDF4; border:1px solid #86EFAC; border-left:4px solid #15803D;
                        border-radius:6px; padding:1rem 1.25rem; margin-bottom:1rem; color:#14532D;">
                <div style="font-weight:700; font-size:0.98rem;">
                    ĐÃ XÁC THỰC CHÍNH THỨC — Phiên bản v{s.version}
                </div>
                <div style="font-size:0.86rem; margin-top:0.2rem;">
                    Hồ sơ mã <strong>{s.id}</strong> ({s.batch_name} · Năm {s.batch_year}) đã được cán bộ Phòng Đào tạo kiểm tra và xác thực lúc <strong>{s.verified_at or s.updated_at}</strong>.
                </div>
                {note_html}
            </div>
            """,
            unsafe_allow_html=True,
        )
    else:
        st.markdown(
            f"""
            <div style="background:#FFFBEB; border:1px solid #FCD34D; border-left:4px solid #D97706;
                        border-radius:6px; padding:1rem 1.25rem; margin-bottom:1rem; color:#78350F;">
                <div style="font-weight:700; font-size:0.98rem;">
                    KẾT QUẢ DỰ KIẾN (Phiên bản v{s.version}) — ĐANG CHỜ PHÒNG ĐÀO TẠO XÁC THỰC
                </div>
                <div style="font-size:0.86rem; margin-top:0.2rem;">
                    Hồ sơ mã <strong>{s.id}</strong> ({s.batch_name} · Năm {s.batch_year}) đã được tiếp nhận lúc {s.created_at}.
                    Sau khi quản trị viên kiểm tra và xác thực số tín chỉ, kết quả chính thức sẽ tự động cập nhật ngay tại đường link này và gửi thông báo về email <strong>{s.student_email}</strong>.
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )

    # Student banner + Excel download
    top_l, top_r = st.columns([2.8, 1], vertical_alignment="center")
    with top_l:
        meta = [
            x
            for x in [
                f"Email: {s.student_email}" if s.student_email else None,
                s.source_school or None,
                f"Đợt: {s.batch_name} ({s.batch_year})" if s.batch_name else None,
            ]
            if x
        ]
        st.markdown(
            f"""
            <div class="student-bar">
                <div>
                    <div class="student-bar-name">{s.student_name}</div>
                    <div class="student-bar-meta">{" | ".join(meta)}</div>
                </div>
                <div style="font-size:0.84rem; font-weight:600; color:#1B365D;">
                    CTĐT: {prog.ten_nganh} ({prog.he_dao_tao})
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
    with top_r:
        excel_bytes = export_exemption_report_excel(report, transcript)
        safe_name = (s.student_name or s.id).replace(" ", "_")
        st.download_button(
            label="Tải phiếu Excel (.xlsx)",
            data=excel_bytes,
            file_name=f"Phieu_Mien_Tru_{safe_name}.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            type="primary",
            use_container_width=True,
        )

    exempt_cnt = sum(1 for d in report.decisions if d.status == "EXEMPT")
    review_cnt = sum(1 for d in report.decisions if d.status == "REVIEW")
    not_cnt = sum(1 for d in report.decisions if d.status == "NOT_EXEMPT")
    total_prog_tc = prog.tong_tin_chi or sum((c.so_tin_chi or 0.0) for c in prog.courses)

    st.markdown(
        f"""
        <div class="summary-strip">
            <div class="summary-cell highlight">
                <div class="summary-label">Tổng tín chỉ cần phải học</div>
                <div class="summary-num">{report.total_remaining_credits:g} TC</div>
                <div class="summary-note">CTĐT {total_prog_tc:g} TC − Miễn {report.total_exempt_credits:g} TC</div>
            </div>
            <div class="summary-cell">
                <div class="summary-label">{"Đã xác thực miễn" if is_verified else "Dự kiến miễn"}</div>
                <div class="summary-num">{report.total_exempt_credits:g} TC</div>
                <div class="summary-note">{exempt_cnt} môn ({report.exemption_percent}%)</div>
            </div>
            <div class="summary-cell">
                <div class="summary-label">Chờ xem xét</div>
                <div class="summary-num">{review_cnt} môn</div>
                <div class="summary-note">{report.total_review_credits:g} tín chỉ</div>
            </div>
            <div class="summary-cell">
                <div class="summary-label">Học phần cần học</div>
                <div class="summary-num">{not_cnt} môn</div>
                <div class="summary-note">Đã đọc {len(transcript.courses)} môn từ ảnh</div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    # Read-only 2-table view
    f_col, s_col = st.columns([2.2, 1.2])
    with f_col:
        st_filter = st.radio(
            "Lọc",
            options=["ALL", "EXEMPT", "NOT_EXEMPT"],
            format_func=lambda x: {
                "ALL": f"Tất cả ({len(report.decisions)})",
                "EXEMPT": f"Được miễn ({exempt_cnt})",
                "NOT_EXEMPT": f"Cần học ({not_cnt + review_cnt})",
            }[x],
            horizontal=True,
            label_visibility="collapsed",
        )
    with s_col:
        kw = st.text_input(
            "Tìm môn",
            placeholder="Tìm tên môn học...",
            label_visibility="collapsed",
        ).strip().lower()

    matched_tr_names = {
        m.ten_mon
        for d in report.decisions
        if d.matched_transcript_courses
        for m in d.matched_transcript_courses
    }

    c_left, c_right = st.columns([1.45, 1.0], gap="medium")
    with c_left:
        st.markdown(
            f'<div class="tbl-heading">Bảng 1: Chương trình đào tạo ({prog.ten_nganh} — {prog.he_dao_tao})</div>',
            unsafe_allow_html=True,
        )
        rows = []
        for dec in report.decisions:
            if st_filter == "EXEMPT" and dec.status != "EXEMPT":
                continue
            if st_filter == "NOT_EXEMPT" and dec.status == "EXEMPT":
                continue
            if kw:
                if kw not in dec.curriculum_course.ten_hoc_phan.lower() and not any(
                    kw in m.ten_mon.lower() for m in dec.matched_transcript_courses
                ):
                    continue
            cur_tc = dec.curriculum_course.so_tin_chi
            rows.append(
                {
                    "Học phần (CTĐT)": dec.curriculum_course.ten_hoc_phan,
                    "TC": f"{cur_tc:g}" if cur_tc is not None else "ĐK",
                    "Môn tương đương": " + ".join(m.ten_mon for m in dec.matched_transcript_courses)
                    if dec.matched_transcript_courses
                    else "—",
                    "Kết quả": "Miễn" if dec.status == "EXEMPT" else ("Xem xét" if dec.status == "REVIEW" else "Học"),
                }
            )
        st.dataframe(
            pd.DataFrame(rows) if rows else pd.DataFrame(columns=["Học phần (CTĐT)", "TC", "Môn tương đương", "Kết quả"]),
            use_container_width=True,
            hide_index=True,
            height=480,
        )

    with c_right:
        st.markdown(
            f'<div class="tbl-heading">Bảng 2: Bảng điểm đã nộp ({len(transcript.courses)} môn)</div>',
            unsafe_allow_html=True,
        )
        bd_rows = []
        for tc in transcript.courses:
            if kw and kw not in tc.ten_mon.lower():
                continue
            tc_disp = "—" if tc.khoi_luong is None else (f"{tc.khoi_luong:g}" if tc.don_vi == "TC" else f"{tc.khoi_luong:g} {tc.don_vi}")
            bd_rows.append(
                {
                    "Tên môn học": tc.ten_mon,
                    "TC": tc_disp,
                    "Trạng thái": "Đã ghép" if tc.ten_mon in matched_tr_names else "",
                }
            )
        st.dataframe(
            pd.DataFrame(bd_rows) if bd_rows else pd.DataFrame(columns=["Tên môn học", "TC", "Trạng thái"]),
            use_container_width=True,
            hide_index=True,
            height=480,
        )

    link_str = build_student_record_link(s.id, s.access_token, base_url)
    st.caption(f"Đường link hồ sơ của anh/chị: `{link_str}`")
    if st.button("Nộp bảng điểm mới khác"):
        st.query_params.clear()
        st.rerun()

"""Dedicated, professional Admin Portal for managing batches (Đợt/Năm), reviewing & verifying student records."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

import pandas as pd
import streamlit as st

from core.config import AIConfig, EmailConfig, get_admin_password, get_app_base_url
from core.export.excel_exporter import export_exemption_report_excel
from core.matcher.dictionary import SynonymDictionary
from core.matcher.normalizer import normalize_course_name
from core.notifications.email_queue import (
    build_student_record_link,
    send_student_verified_email,
    test_smtp_connection,
)
from core.schemas import ExemptionReport
from core.storage.history_store import HistoryRecord, HistoryStore


def _recalculate_totals(report: ExemptionReport) -> None:
    seen_exempt: set[str] = set()
    exempt_tc = 0.0
    for d in report.decisions:
        if d.status == "EXEMPT":
            key = normalize_course_name(d.curriculum_course.ten_hoc_phan)
            if key not in seen_exempt:
                seen_exempt.add(key)
                exempt_tc += d.curriculum_course.so_tin_chi or 0.0

    seen_review: set[str] = set()
    review_tc = 0.0
    for d in report.decisions:
        if d.status == "REVIEW":
            key = normalize_course_name(d.curriculum_course.ten_hoc_phan)
            if key not in seen_review and key not in seen_exempt:
                seen_review.add(key)
                review_tc += d.curriculum_course.so_tin_chi or 0.0

    total_tc = report.program.tong_tin_chi or sum((c.so_tin_chi or 0.0) for c in report.program.courses)
    report.total_exempt_credits = round(exempt_tc, 1)
    report.total_review_credits = round(review_tc, 1)
    report.total_remaining_credits = round(max(0.0, total_tc - exempt_tc), 1)
    report.exemption_percent = round((exempt_tc / total_tc) * 100.0, 1) if total_tc > 0 else 0.0


def _render_login_gate() -> None:
    _, mid, _ = st.columns([1.2, 1.6, 1.2])
    with mid:
        st.markdown(
            """
            <div class="panel-box" style="margin-top:1.5rem;">
                <div class="panel-title">Đăng nhập Cổng Quản Trị Viên</div>
                <p style="font-size:0.84rem; color:#475569; margin-bottom:0.8rem;">
                    Khu vực dành riêng cho cán bộ Phòng Đào tạo quản lý đợt xét, đối chiếu bảng điểm và xác thực số tín chỉ cho học viên.
                </p>
            """,
            unsafe_allow_html=True,
        )
        with st.form("admin_portal_login"):
            pw = st.text_input("Mật khẩu quản trị", type="password", placeholder="Nhập mật khẩu...")
            c1, c2 = st.columns(2)
            login_ok = c1.form_submit_button("Đăng nhập", type="primary", use_container_width=True)
            back_ok = c2.form_submit_button("Về trang học viên", use_container_width=True)
            if login_ok:
                if pw == get_admin_password():
                    st.session_state["admin_authenticated"] = True
                    st.rerun()
                else:
                    st.error("Mật khẩu quản trị không đúng.")
            if back_ok:
                st.session_state["show_admin_panel"] = False
                st.query_params.clear()
                st.rerun()
        st.markdown("</div>", unsafe_allow_html=True)


def _render_record_review_workspace(
    store: HistoryStore,
    syn_dict: SynonymDictionary,
    record: HistoryRecord,
) -> None:
    s = record.summary
    report = record.report
    transcript = record.transcript
    prog = report.program
    base_url = get_app_base_url()
    student_link = build_student_record_link(s.id, s.access_token, base_url)

    st.markdown("---")
    hdr_l, hdr_r = st.columns([2.6, 1.0], vertical_alignment="center")
    with hdr_l:
        badge_bg = "#DCFCE7" if s.status == "Đã xác thực" else "#FEF3C7"
        badge_fg = "#166534" if s.status == "Đã xác thực" else "#92400E"
        st.markdown(
            f"""
            <div class="student-bar">
                <div>
                    <div class="student-bar-name">
                        {s.student_name}
                        <span style="font-size:0.75rem; font-weight:600; background:{badge_bg}; color:{badge_fg};
                                     padding:0.2rem 0.6rem; border-radius:4px; margin-left:0.5rem;">
                            {s.status} (v{s.version})
                        </span>
                    </div>
                    <div class="student-bar-meta">
                        Mã HS: <strong>{s.id}</strong> | Email: <strong>{s.student_email or 'Chưa có'}</strong>
                        {f' | SĐT: {s.student_phone}' if s.student_phone else ''}
                        | Đợt: <strong>{s.batch_name} — {s.batch_year}</strong>
                        {f' | Trường cũ: {s.source_school}' if s.source_school else ''}
                    </div>
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
    with hdr_r:
        excel_bytes = export_exemption_report_excel(report, transcript)
        safe_name = (s.student_name or s.id).replace(" ", "_")
        st.download_button(
            label="Xuất phiếu Excel (.xlsx)",
            data=excel_bytes,
            file_name=f"Phieu_Mien_Tru_{safe_name}.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            use_container_width=True,
        )

    lc1, lc2 = st.columns([2.6, 1.0], vertical_alignment="bottom")
    lc1.text_input(
        "Đường link hồ sơ riêng của học viên (tự động cập nhật khi quản trị viên xác thực)",
        value=student_link,
        disabled=True,
        key=f"link_txt_{s.id}",
    )
    lc2.markdown(
        f"""
        <a href="{student_link}" target="_blank" rel="noopener noreferrer"
           style="display:block; text-align:center; background:#1B365D; color:#FFFFFF;
                  text-decoration:none; font-weight:600; font-size:0.88rem;
                  padding:0.52rem 0.9rem; border-radius:6px; margin-bottom:0.15rem;">
            Mở link xem thử ↗
        </a>
        """,
        unsafe_allow_html=True,
    )

    # Cho phép quản trị viên chuyển Đợt/Năm cho hồ sơ nếu cần
    all_batches = store.list_batches()
    if all_batches:
        bc1, bc2 = st.columns([2.5, 1.0], vertical_alignment="bottom")
        cur_b_idx = next((i for i, b in enumerate(all_batches) if b.id == s.batch_id), 0)
        new_b_idx = bc1.selectbox(
            "Thuộc Đợt / Năm",
            options=list(range(len(all_batches))),
            index=cur_b_idx,
            format_func=lambda i: all_batches[i].label,
            key=f"mv_b_{s.id}",
        )
        if bc2.button("Chuyển đợt", use_container_width=True, key=f"mv_b_btn_{s.id}"):
            store.update_record_batch(s.id, all_batches[new_b_idx])
            st.success(f"Đã chuyển hồ sơ sang {all_batches[new_b_idx].label}.")
            st.rerun()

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
                <div class="summary-label">Tín chỉ được miễn</div>
                <div class="summary-num">{report.total_exempt_credits:g} TC</div>
                <div class="summary-note">{exempt_cnt} môn ({report.exemption_percent}%)</div>
            </div>
            <div class="summary-cell">
                <div class="summary-label">Chờ xem xét</div>
                <div class="summary-num">{review_cnt} môn</div>
                <div class="summary-note">{report.total_review_credits:g} TC</div>
            </div>
            <div class="summary-cell">
                <div class="summary-label">Chưa có trên bảng điểm</div>
                <div class="summary-num">{not_cnt} môn</div>
                <div class="summary-note">Đã đọc {len(transcript.courses)} môn</div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    t_cmp, t_img = st.tabs(["Đối chiếu 2 bảng & Xác thực", "Ảnh bảng điểm gốc"])

    with t_cmp:
        f_col, s_col = st.columns([2.2, 1.2])
        with f_col:
            st_filter = st.radio(
                "Bộ lọc môn",
                options=["ALL", "MATCHED", "EXEMPT", "REVIEW", "NOT_EXEMPT"],
                format_func=lambda x: {
                    "ALL": f"Tất cả ({len(report.decisions)})",
                    "MATCHED": f"Giống / Tương đương ({exempt_cnt + review_cnt})",
                    "EXEMPT": f"Miễn ({exempt_cnt})",
                    "REVIEW": f"Chờ duyệt ({review_cnt})",
                    "NOT_EXEMPT": f"Cần học ({not_cnt})",
                }[x],
                horizontal=True,
                label_visibility="collapsed",
                key=f"adm_flt_{s.id}",
            )
        with s_col:
            kw = st.text_input(
                "Tìm môn",
                placeholder="Tìm tên môn trên cả 2 bảng...",
                label_visibility="collapsed",
                key=f"adm_kw_{s.id}",
            ).strip().lower()

        matched_tr_names = {
            m.ten_mon
            for d in report.decisions
            if d.matched_transcript_courses
            for m in d.matched_transcript_courses
        }

        col_ctdt, col_bd = st.columns([1.45, 1.0], gap="medium")
        with col_ctdt:
            st.markdown(
                f'<div class="tbl-heading">Bảng 1: CTĐT ({prog.ten_nganh} — {prog.he_dao_tao})</div>',
                unsafe_allow_html=True,
            )
            ctdt_rows = []
            row_to_dec_idx: list[int] = []
            for idx, dec in enumerate(report.decisions):
                if st_filter == "MATCHED" and not dec.matched_transcript_courses:
                    continue
                if st_filter in ("EXEMPT", "REVIEW", "NOT_EXEMPT") and dec.status != st_filter:
                    continue
                if kw:
                    in_cur = kw in dec.curriculum_course.ten_hoc_phan.lower()
                    in_tr = any(kw in m.ten_mon.lower() for m in dec.matched_transcript_courses)
                    if not (in_cur or in_tr):
                        continue

                if dec.matched_transcript_courses:
                    matched_label = " + ".join(m.ten_mon for m in dec.matched_transcript_courses)
                    sim_label = (
                        "Giống"
                        if (dec.confidence >= 0.95 or dec.match_tier == "DICTIONARY")
                        else f"Tương đương ({int(dec.confidence * 100)}%)"
                    )
                else:
                    matched_label = "—"
                    sim_label = "Không có"

                cur_tc = dec.curriculum_course.so_tin_chi
                ctdt_rows.append(
                    {
                        "Học phần (CTĐT)": dec.curriculum_course.ten_hoc_phan,
                        "TC": f"{cur_tc:g}" if cur_tc is not None else "ĐK",
                        "Môn trên bảng điểm": matched_label,
                        "So sánh": sim_label,
                        "Xác nhận miễn": dec.status == "EXEMPT",
                    }
                )
                row_to_dec_idx.append(idx)

            edited_ctdt = st.data_editor(
                pd.DataFrame(ctdt_rows)
                if ctdt_rows
                else pd.DataFrame(columns=["Học phần (CTĐT)", "TC", "Môn trên bảng điểm", "So sánh", "Xác nhận miễn"]),
                use_container_width=True,
                hide_index=True,
                height=470,
                disabled=["Học phần (CTĐT)", "TC", "Môn trên bảng điểm", "So sánh"],
                column_config={
                    "Học phần (CTĐT)": st.column_config.TextColumn("Học phần (CTĐT)", width="medium"),
                    "TC": st.column_config.TextColumn("TC", width="small"),
                    "Môn trên bảng điểm": st.column_config.TextColumn("Môn giống / tương đương", width="medium"),
                    "So sánh": st.column_config.TextColumn("So sánh", width="small"),
                    "Xác nhận miễn": st.column_config.CheckboxColumn("Miễn", width="small"),
                },
                key=f"adm_editor_{s.id}",
            )

        with col_bd:
            st.markdown(
                f'<div class="tbl-heading">Bảng 2: Bảng điểm học viên ({len(transcript.courses)} môn)</div>',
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
                height=470,
            )

        # Ghép thủ công môn lạ
        with st.expander("Ghép thủ công môn từ Bảng 2 vào học phần CTĐT"):
            c_cur, c_tr, c_btn = st.columns([1.4, 1.4, 0.8], vertical_alignment="bottom")
            dec_idx = c_cur.selectbox(
                "Học phần CTĐT",
                options=list(range(len(report.decisions))),
                format_func=lambda i: report.decisions[i].curriculum_course.ten_hoc_phan,
                key=f"adm_m_cur_{s.id}",
            )
            chosen_tr = c_tr.selectbox(
                "Môn tương đương trên bảng điểm",
                options=[tc.ten_mon for tc in transcript.courses],
                key=f"adm_m_tr_{s.id}",
            )
            if c_btn.button("Ghép & Miễn", use_container_width=True, key=f"adm_m_btn_{s.id}"):
                target_dec = report.decisions[dec_idx]
                found = next((t for t in transcript.courses if t.ten_mon == chosen_tr), None)
                if found:
                    target_dec.matched_transcript_courses = [found]
                    target_dec.status = "EXEMPT"
                    target_dec.match_tier = "MANUAL"
                    target_dec.confidence = 1.0
                    target_dec.reason = f"Cán bộ đào tạo xác nhận tương đương với '{found.ten_mon}'."
                    syn_dict.add_equivalence(target_dec.curriculum_course.ten_hoc_phan, found.ten_mon)
                    _recalculate_totals(report)
                    store.verify_and_update_record(s.id, report, admin_note=s.admin_note, status=s.status)
                    st.rerun()

        # Khu vực xác thực chính thức & gửi email lại cho học viên
        st.markdown('<div class="panel-box" style="margin-top:0.8rem;">', unsafe_allow_html=True)
        admin_note = st.text_input(
            "Ghi chú xác thực của cán bộ đào tạo (sẽ hiển thị trên link hồ sơ và email gửi học viên)",
            value=s.admin_note,
            placeholder="VD: Đã đối chiếu bảng điểm gốc, xác nhận miễn 7 tín chỉ, còn học 115 tín chỉ.",
            key=f"adm_note_{s.id}",
        )

        def _apply_checkbox_edits() -> None:
            for r_pos, dec_i in enumerate(row_to_dec_idx):
                checked = bool(edited_ctdt.iloc[r_pos]["Xác nhận miễn"])
                dec_obj = report.decisions[dec_i]
                if checked:
                    dec_obj.status = "EXEMPT"
                    if not dec_obj.reason or "Không tìm thấy" in dec_obj.reason:
                        dec_obj.reason = "Đã được cán bộ đào tạo xác thực miễn."
                    if dec_obj.matched_transcript_courses:
                        syn_dict.add_equivalence(
                            dec_obj.curriculum_course.ten_hoc_phan,
                            dec_obj.matched_transcript_courses[0].ten_mon,
                        )
                else:
                    if dec_obj.status == "EXEMPT":
                        dec_obj.status = "REVIEW" if dec_obj.matched_transcript_courses else "NOT_EXEMPT"
            _recalculate_totals(report)

        b_save, b_verify = st.columns([1, 1.6])
        with b_save:
            if st.button("Lưu cập nhật (chưa gửi mail)", use_container_width=True, key=f"btn_save_{s.id}"):
                _apply_checkbox_edits()
                store.verify_and_update_record(s.id, report, admin_note=admin_note, status="Đã xác thực")
                st.success("Đã lưu cập nhật số tín chỉ vào hệ thống (phiên bản trên link học viên đã được cập nhật).")
                st.rerun()

        with b_verify:
            if st.button(
                "Xác thực số tín chỉ & Gửi lại link qua Email cho học viên",
                type="primary",
                use_container_width=True,
                key=f"btn_verify_send_{s.id}",
            ):
                _apply_checkbox_edits()
                updated_rec = store.verify_and_update_record(
                    s.id, report, admin_note=admin_note, status="Đã xác thực"
                )
                if not s.student_email:
                    st.warning("Đã lưu xác thực vào hệ thống, nhưng hồ sơ này chưa có địa chỉ email học viên để gửi.")
                else:
                    email_cfg = EmailConfig.from_env()
                    if not email_cfg.is_ready():
                        st.warning(
                            "Đã lưu xác thực & cập nhật link thành công, nhưng chưa cấu hình SMTP Email (xem tab Hệ thống & Kết nối)."
                        )
                    else:
                        try:
                            new_ver = updated_rec.summary.version if updated_rec else s.version + 1
                            verified_xlsx = export_exemption_report_excel(report, transcript)
                            send_student_verified_email(
                                email_cfg=email_cfg,
                                to_email=s.student_email,
                                full_name=s.student_name,
                                rec_id=s.id,
                                record_url=student_link,
                                report=report,
                                excel_bytes=verified_xlsx,
                                admin_note=admin_note,
                                version=new_ver,
                            )
                            st.success(
                                f"Đã xác thực (v{new_ver}) và gửi email kèm link cập nhật + file Excel tới {s.student_email}!"
                            )
                        except Exception as exc:
                            st.error(f"Đã lưu xác thực thành công, nhưng gửi email thất bại: {exc}")
                st.rerun()

        st.markdown("</div>", unsafe_allow_html=True)

    with t_img:
        if record.image_bytes_list:
            p_idx = 0
            if len(record.image_bytes_list) > 1:
                p_idx = st.selectbox(
                    "Chọn trang bảng điểm",
                    options=list(range(len(record.image_bytes_list))),
                    format_func=lambda i: f"Trang {i + 1}",
                    key=f"adm_img_{s.id}",
                )
            st.image(record.image_bytes_list[p_idx], use_container_width=True, caption=f"Trang {p_idx + 1}")
        else:
            st.info("Hồ sơ này không có ảnh gốc lưu kèm.")


def _render_tab_records(store: HistoryStore, syn_dict: SynonymDictionary) -> None:
    batches = store.list_batches()
    years = sorted({b.year for b in batches} | {datetime.now().year}, reverse=True)

    # Thanh lọc chuyên nghiệp theo Năm + Đợt + Trạng thái + Từ khóa
    f1, f2, f3, f4 = st.columns([0.85, 1.35, 1.1, 1.8])
    year_choice = f1.selectbox("Năm", options=["Tất cả"] + years, index=0)
    selected_year: Optional[int] = None if year_choice == "Tất cả" else int(year_choice)

    batch_opts = [b for b in batches if selected_year is None or b.year == selected_year]
    batch_labels = {"ALL": "Tất cả các đợt"}
    for b in batch_opts:
        batch_labels[b.id] = f"{b.name} ({b.year})" + (" [Đang mở]" if b.is_active else "")
    batch_choice = f2.selectbox(
        "Đợt xét duyệt",
        options=["ALL"] + [b.id for b in batch_opts],
        format_func=lambda x: batch_labels[x],
    )
    selected_batch_id = None if batch_choice == "ALL" else batch_choice

    status_choice = f3.selectbox("Trạng thái", options=["Tất cả", "Chờ xác thực", "Đã xác thực"])
    selected_status = None if status_choice == "Tất cả" else status_choice

    kw = f4.text_input(
        "Tìm kiếm",
        placeholder="Tên học viên, email, mã hồ sơ, trường cũ...",
    ).strip().lower()

    records = store.list_records(year=selected_year, batch_id=selected_batch_id, status=selected_status)
    if kw:
        records = [
            r
            for r in records
            if kw in r.student_name.lower()
            or kw in r.student_email.lower()
            or kw in r.id.lower()
            or kw in r.source_school.lower()
        ]

    # Thống kê nhanh theo bộ lọc hiện tại
    total_cnt = len(records)
    pending_cnt = sum(1 for r in records if r.status != "Đã xác thực")
    verified_cnt = sum(1 for r in records if r.status == "Đã xác thực")
    avg_exempt = round(sum(r.exempt_credits for r in records) / total_cnt, 1) if total_cnt else 0.0

    st.markdown(
        f"""
        <div class="summary-strip" style="margin-top:0.5rem;">
            <div class="summary-cell highlight">
                <div class="summary-label">Tổng hồ sơ</div>
                <div class="summary-num">{total_cnt}</div>
                <div class="summary-note">Theo bộ lọc hiện tại</div>
            </div>
            <div class="summary-cell">
                <div class="summary-label">Chờ xác thực</div>
                <div class="summary-num" style="color:#B45309;">{pending_cnt}</div>
                <div class="summary-note">Cần cán bộ kiểm tra</div>
            </div>
            <div class="summary-cell">
                <div class="summary-label">Đã xác thực</div>
                <div class="summary-num" style="color:#15803D;">{verified_cnt}</div>
                <div class="summary-note">Đã duyệt số tín chỉ</div>
            </div>
            <div class="summary-cell">
                <div class="summary-label">Trung bình TC miễn</div>
                <div class="summary-num">{avg_exempt:g} TC</div>
                <div class="summary-note">Trên mỗi hồ sơ</div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    if not records:
        st.info("Chưa có hồ sơ nào trong đợt/năm đã chọn.")
        return

    base_url = get_app_base_url()
    table_rows = [
        {
            "Mã hồ sơ": r.id,
            "Đợt / Năm": f"{r.batch_name} ({r.batch_year})" if r.batch_name else "—",
            "Ngày nộp": r.created_at,
            "Học viên": r.student_name,
            "Email": r.student_email or "—",
            "TC miễn": r.exempt_credits,
            "TC cần học": r.remaining_credits,
            "Phiên bản": f"v{r.version}",
            "Trạng thái": r.status,
            "Link học viên": build_student_record_link(r.id, r.access_token, base_url),
        }
        for r in records
    ]
    st.dataframe(
        pd.DataFrame(table_rows),
        use_container_width=True,
        hide_index=True,
        height=270,
        column_config={
            "Link học viên": st.column_config.LinkColumn("Link học viên", display_text="Xem thử ↗"),
        },
    )

    sel_col, open_col, del_col = st.columns([3.0, 1.1, 0.7], vertical_alignment="bottom")
    sel_id = sel_col.selectbox(
        "Chọn hồ sơ để kiểm tra & xác thực",
        options=[r.id for r in records],
        format_func=lambda rid: next(
            (
                f"{r.id} | {r.student_name} ({r.student_email or 'No email'}) — {r.batch_name}/{r.batch_year} · Cần học {r.remaining_credits:g} TC [{r.status}]"
                for r in records
                if r.id == rid
            ),
            rid,
        ),
    )
    if open_col.button("Mở hồ sơ xét duyệt", type="primary", use_container_width=True):
        st.session_state["admin_selected_record_id"] = sel_id
        st.rerun()
    if del_col.button("Xóa hồ sơ", use_container_width=True):
        store.delete_record(sel_id)
        if st.session_state.get("admin_selected_record_id") == sel_id:
            st.session_state["admin_selected_record_id"] = None
        st.rerun()

    active_rec_id = st.session_state.get("admin_selected_record_id")
    if active_rec_id:
        loaded = store.get_record(active_rec_id)
        if loaded is not None:
            _render_record_review_workspace(store, syn_dict, loaded)


def _render_tab_batches(store: HistoryStore) -> None:
    st.markdown('<div class="panel-box"><div class="panel-title">Tạo Đợt &amp; Năm xét miễn trừ mới</div>', unsafe_allow_html=True)
    with st.form("create_batch_form"):
        c1, c2, c3, c4 = st.columns([1.6, 0.9, 1.2, 1.0], vertical_alignment="bottom")
        b_name = c1.text_input("Tên đợt", placeholder="VD: Đợt 2, Đợt bổ sung tháng 9...")
        b_year = c2.number_input("Năm", min_value=2020, max_value=2050, value=datetime.now().year, step=1)
        set_act = c3.checkbox("Đặt làm đợt đang mở mặc định", value=True)
        ok = c4.form_submit_button("Tạo đợt mới", type="primary", use_container_width=True)
        if ok:
            if not b_name.strip():
                st.error("Vui lòng nhập tên đợt.")
            else:
                store.create_batch(b_name.strip(), int(b_year), set_active=set_act)
                st.success(f"Đã tạo {b_name.strip()} — Năm {int(b_year)}.")
                st.rerun()
    st.markdown("</div>", unsafe_allow_html=True)

    batches = store.list_batches()
    b_rows = [
        {
            "Mã đợt": b.id,
            "Tên đợt": b.name,
            "Năm": b.year,
            "Số hồ sơ": b.record_count,
            "Trạng thái": "Đang mở (Mặc định)" if b.is_active else "Đã đóng",
            "Ngày tạo": b.created_at,
        }
        for b in batches
    ]
    st.dataframe(pd.DataFrame(b_rows), use_container_width=True, hide_index=True)

    if batches:
        st.markdown('<div class="panel-box"><div class="panel-title">Thao tác &amp; Chỉnh sửa Đợt / Năm</div>', unsafe_allow_html=True)
        chosen_bid = st.selectbox(
            "Chọn đợt cần thao tác",
            options=[b.id for b in batches],
            format_func=lambda bid: next(
                (
                    f"{b.name} — Năm {b.year} ({b.record_count} hồ sơ)" + (" [Đang mở]" if b.is_active else "")
                    for b in batches
                    if b.id == bid
                ),
                bid,
            ),
        )
        chosen_obj = next((b for b in batches if b.id == chosen_bid), batches[0])

        c_name, c_yr, c_save, c_act, c_del = st.columns([1.4, 0.8, 0.9, 1.1, 0.9], vertical_alignment="bottom")
        edit_name = c_name.text_input("Sửa tên đợt", value=chosen_obj.name, key=f"eb_n_{chosen_bid}")
        edit_year = c_yr.number_input("Sửa năm", min_value=2020, max_value=2050, value=int(chosen_obj.year), step=1, key=f"eb_y_{chosen_bid}")
        if c_save.button("Lưu sửa", use_container_width=True):
            if edit_name.strip():
                store.update_batch(chosen_bid, edit_name.strip(), int(edit_year))
                st.success("Đã cập nhật tên Đợt & Năm.")
                st.rerun()
        if c_act.button("Đặt làm đợt đang mở", type="primary", use_container_width=True):
            store.set_active_batch(chosen_bid)
            st.success("Đã chuyển đợt mặc định cho học viên nộp hồ sơ.")
            st.rerun()
        if c_del.button("Xóa đợt trống", use_container_width=True):
            if store.delete_batch(chosen_bid):
                st.success("Đã xóa đợt.")
                st.rerun()
            else:
                st.warning("Không thể xóa đợt đang có hồ sơ lưu trữ.")
        st.markdown("</div>", unsafe_allow_html=True)


def _render_tab_system() -> None:
    ai_cfg = AIConfig.from_env()
    email_cfg = EmailConfig.from_env()
    base_url = get_app_base_url()
    ready, status_msg = ai_cfg.is_ready()

    st.markdown('<div class="panel-box"><div class="panel-title">Trạng thái cấu hình hệ thống</div>', unsafe_allow_html=True)
    c1, c2 = st.columns(2)
    with c1:
        st.markdown("**1. Cấu hình AI đọc bảng điểm**")
        key_hint = (
            f"Đã nạp ({len(ai_cfg.gemini_api_key)} ký tự, `{ai_cfg.gemini_api_key[:4]}...`)"
            if ai_cfg.gemini_api_key
            else "Chưa nạp"
        )
        st.write(f"- Nguồn: `{status_msg}` (`ready={ready}`)")
        if ai_cfg.provider == "gemini":
            st.write(f"- API Key: {key_hint} | Model: `{ai_cfg.gemini_model}`")
        if st.session_state.get("last_error_detail"):
            st.error(f"Lỗi gần nhất: `{st.session_state['last_error_detail']}`")

        if st.button("Kiểm tra kết nối AI", use_container_width=True):
            try:
                if ai_cfg.provider == "gemini":
                    from google import genai

                    client = genai.Client(api_key=ai_cfg.gemini_api_key)
                    resp = client.models.generate_content(model=ai_cfg.gemini_model, contents="Reply OK")
                    st.success(f"Kết nối Gemini thành công! Phản hồi: {resp.text.strip()[:40]}")
                else:
                    import requests

                    r = requests.get(ai_cfg.local_vlm_base_url.rstrip("/") + "/models", timeout=5)
                    st.success(f"Kết nối Local VLM thành công! HTTP {r.status_code}")
            except Exception as exc:
                st.error(f"Thất bại — {type(exc).__name__}: {exc}")

    with c2:
        st.markdown("**2. Cấu hình Email & Đường link học viên**")
        st.write(f"- SMTP Email: `{email_cfg.smtp_email or 'Chưa cấu hình'}` (`{email_cfg.smtp_host}:{email_cfg.smtp_port}`)")
        st.write(f"- Link web (`APP_BASE_URL`): `{base_url or 'Chưa đặt (đang dùng link tương đối ?record=...)'}`")
        if st.button("Kiểm tra kết nối SMTP Email", use_container_width=True):
            ok, msg = test_smtp_connection(email_cfg)
            if ok:
                st.success(msg)
            else:
                st.error(msg)
    st.markdown("</div>", unsafe_allow_html=True)


def render_admin_portal(store: HistoryStore, syn_dict: SynonymDictionary) -> None:
    """Main entry point for the separated Admin Portal."""
    if not st.session_state.get("admin_authenticated"):
        _render_login_gate()
        return

    active_batch = store.get_active_batch()
    top_l, top_r = st.columns([4.5, 1.0], vertical_alignment="center")
    with top_l:
        st.markdown(
            f"""
            <div style="background:#1B365D; color:#FFFFFF; border-radius:6px; padding:0.75rem 1.2rem; margin-bottom:0.9rem;
                        display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:0.5rem;">
                <div>
                    <div style="font-weight:700; font-size:0.98rem;">CỔNG QUẢN TRỊ VIÊN — PHÒNG ĐÀO TẠO</div>
                    <div style="font-size:0.8rem; opacity:0.88;">Đợt đang mở mặc định cho học viên: <strong>{active_batch.label}</strong></div>
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
    with top_r:
        if st.button("Đăng xuất", use_container_width=True):
            st.session_state["admin_authenticated"] = False
            st.session_state["show_admin_panel"] = False
            st.query_params.clear()
            st.rerun()

    tab_rec, tab_batch, tab_sys = st.tabs(
        ["Hồ sơ & Xét duyệt", "Quản lý Đợt & Năm", "Hệ thống & Kết nối"]
    )
    with tab_rec:
        _render_tab_records(store, syn_dict)
    with tab_batch:
        _render_tab_batches(store)
    with tab_sys:
        _render_tab_system()

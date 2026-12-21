"""Hệ Thống Xét Miễn Trừ Học Phần — Giao diện nghiệp vụ Phòng Đào tạo.

Mọi cấu hình xử lý (API / Local Server, tiền xử lý ảnh, quy chế xét miễn trừ)
được thiết lập nội bộ qua .env hoặc Streamlit Secrets.
"""
from __future__ import annotations

import base64
import logging
from pathlib import Path
from typing import Optional

import fitz  # PyMuPDF
import pandas as pd
import streamlit as st
from PIL import Image

logger = logging.getLogger(__name__)

LOGO_PATH = Path(__file__).resolve().parent / "assets" / "logo_dla.png"

from core.ai_providers.base import APIQuotaExceededError, is_quota_error
from core.config import AIConfig, DEFAULT_CURRICULUM_PDF_DIR, EmailConfig, get_admin_password
from core.curriculum.pdf_parser import (
    filter_vb1_only,
    load_saved_curricula,
    parse_curriculum_excel,
    parse_curriculum_pdf,
    save_curricula,
)
from core.export.excel_exporter import export_exemption_report_excel
from core.matcher.dictionary import SynonymDictionary
from core.matcher.exemption_engine import evaluate_exemptions
from core.matcher.normalizer import normalize_course_name
from core.notifications.email_queue import is_valid_email, save_pending_request
from core.storage.history_store import HistoryStore
from core.schemas import (
    CurriculumProgram,
    ExemptionReport,
    ExemptionRules,
    TranscriptData,
)
from core.vision.extractor import ExtractionOutput, extract_transcript_from_images
from core.vision.preprocessor import PreprocessOptions

st.set_page_config(
    page_title="Trường Đại học Kinh tế Công nghiệp Long An — Xét miễn trừ học phần",
    page_icon=Image.open(LOGO_PATH) if LOGO_PATH.exists() else None,
    layout="wide",
    initial_sidebar_state="collapsed",
)

# === THIẾT LẬP NỘI BỘ (ẨN KHỎI NGƯỜI DÙNG CUỐI) ===
INTERNAL_PREPROCESS_OPTIONS = PreprocessOptions(
    remove_red_stamps=True,
    remove_blue_stamps=False,
    enhance_contrast=True,
    deskew=False,
    rotation_degrees=0,
)

INTERNAL_EXEMPTION_RULES = ExemptionRules(
    min_score_10=5.0,
    min_score_4=1.5,
    dvht_per_tc=1.5,
    credit_tolerance=0.0,
    allow_previously_exempted_m=True,
    max_graduation_age_years=10,
    max_exemption_percent=50.0,
    use_llm_reasoning=True,
)


def _inject_portal_css() -> None:
    st.markdown(
        """
        <style>
        @import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap');

        /* Ẩn khung mặc định của Streamlit */
        [data-testid="stSidebar"],
        [data-testid="collapsedControl"],
        #MainMenu,
        header[data-testid="stHeader"],
        footer {
            display: none !important;
        }

        html, body, [class*="css"], .stApp {
            font-family: 'Inter', 'Segoe UI', system-ui, -apple-system, sans-serif !important;
            background-color: #F8FAFC !important;
            color: #0F172A !important;
        }

        .block-container {
            max-width: 1280px !important;
            padding-top: 1.25rem !important;
            padding-bottom: 3rem !important;
        }

        /* Thanh tiêu đề hành chính phẳng */
        .portal-header {
            background: #FFFFFF;
            border: 1px solid #E2E8F0;
            border-top: 3px solid #1B365D;
            border-radius: 6px;
            padding: 0.9rem 1.35rem;
            margin-bottom: 1.1rem;
            display: flex;
            align-items: center;
            gap: 1rem;
        }
        .portal-logo {
            width: 58px;
            height: 58px;
            object-fit: contain;
            flex-shrink: 0;
        }
        .portal-school {
            font-size: 0.78rem;
            font-weight: 700;
            color: #1D4ED8;
            letter-spacing: 0.04em;
            text-transform: uppercase;
            margin: 0 0 0.15rem 0;
        }
        .portal-title {
            font-size: 1.15rem;
            font-weight: 700;
            color: #1B365D;
            letter-spacing: -0.01em;
            margin: 0;
        }
        .portal-sub {
            font-size: 0.82rem;
            color: #475569;
            margin: 0.18rem 0 0 0;
        }

        /* Khối nội dung phẳng tiêu chuẩn */
        .panel-box {
            background: #FFFFFF;
            border: 1px solid #E2E8F0;
            border-radius: 6px;
            padding: 1.1rem 1.25rem;
            margin-bottom: 1rem;
        }
        .panel-title {
            font-size: 0.92rem;
            font-weight: 600;
            color: #1E293B;
            margin: 0 0 0.65rem 0;
            padding-bottom: 0.45rem;
            border-bottom: 1px solid #F1F5F9;
        }

        /* Dải thông tin hồ sơ sinh viên */
        .student-bar {
            background: #FFFFFF;
            border: 1px solid #E2E8F0;
            border-radius: 6px;
            padding: 0.85rem 1.2rem;
            margin-bottom: 0.9rem;
            display: flex;
            justify-content: space-between;
            align-items: center;
            flex-wrap: wrap;
            gap: 0.75rem;
        }
        .student-bar-name {
            font-size: 1.05rem;
            font-weight: 700;
            color: #0F172A;
        }
        .student-bar-meta {
            font-size: 0.83rem;
            color: #475569;
            margin-top: 0.15rem;
        }

        /* Dải tổng hợp số liệu chia vạch dọc gọn gàng */
        .summary-strip {
            background: #FFFFFF;
            border: 1px solid #E2E8F0;
            border-radius: 6px;
            display: grid;
            grid-template-columns: repeat(4, 1fr);
            margin-bottom: 1rem;
            overflow: hidden;
        }
        .summary-cell {
            padding: 0.9rem 1.15rem;
            border-right: 1px solid #E2E8F0;
        }
        .summary-cell:last-child {
            border-right: none;
        }
        .summary-cell.highlight {
            background: #F1F5F9;
        }
        .summary-label {
            font-size: 0.78rem;
            font-weight: 600;
            color: #475569;
            text-transform: uppercase;
            letter-spacing: 0.03em;
        }
        .summary-num {
            font-size: 1.45rem;
            font-weight: 700;
            color: #0F172A;
            margin-top: 0.25rem;
            line-height: 1.2;
        }
        .summary-cell.highlight .summary-num {
            color: #1B365D;
        }
        .summary-note {
            font-size: 0.78rem;
            color: #64748B;
            margin-top: 0.2rem;
        }

        /* Hộp thông báo hết quota lịch sự */
        .quota-notice {
            background: #FFFBEB;
            border: 1px solid #F59E0B;
            border-left: 4px solid #D97706;
            border-radius: 6px;
            padding: 1.1rem 1.35rem;
            margin: 0.8rem 0;
            color: #78350F;
        }
        .quota-notice-title {
            font-size: 0.96rem;
            font-weight: 700;
            margin-bottom: 0.35rem;
            color: #92400E;
        }
        .quota-notice-body {
            font-size: 0.88rem;
            line-height: 1.55;
            margin: 0;
        }

        /* Nút bấm phẳng, sắc nét */
        .stButton > button[kind="primary"],
        .stDownloadButton > button[kind="primary"] {
            background-color: #1B365D !important;
            color: #FFFFFF !important;
            border: 1px solid #1B365D !important;
            border-radius: 6px !important;
            font-weight: 600 !important;
            padding: 0.5rem 1.1rem !important;
            box-shadow: none !important;
        }
        .stButton > button[kind="primary"]:hover,
        .stDownloadButton > button[kind="primary"]:hover {
            background-color: #142947 !important;
            border-color: #142947 !important;
        }
        .stButton > button[kind="secondary"] {
            background-color: #FFFFFF !important;
            color: #1E293B !important;
            border: 1px solid #CBD5E1 !important;
            border-radius: 6px !important;
            font-weight: 500 !important;
            box-shadow: none !important;
        }

        [data-testid="stFileUploader"] section {
            background: #F8FAFC !important;
            border: 1px dashed #94A3B8 !important;
            border-radius: 6px !important;
            padding: 0.9rem !important;
        }

        .tbl-heading {
            font-size: 0.9rem;
            font-weight: 700;
            color: #1B365D;
            margin-bottom: 0.45rem;
        }

        @media (max-width: 820px) {
            .summary-strip { grid-template-columns: 1fr 1fr; }
            .summary-cell { border-bottom: 1px solid #E2E8F0; }
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


def _render_quota_notice_and_email_form(curricula: list[CurriculumProgram]) -> None:
    st.markdown(
        """
        <div class="quota-notice">
            <div class="quota-notice-title">Hệ thống tạm thời đạt giới hạn lượt xử lý</div>
            <p class="quota-notice-body">
                Lượt xử lý tự động trong khung giờ hiện tại đã tạm hết.
                Quý thầy/cô và anh/chị có thể quay lại sau ít phút, hoặc <strong>để lại địa chỉ Email bên dưới</strong>
                để hệ thống tự động xử lý và gửi phiếu kết quả xét miễn trừ về hộp thư ngay khi có lại lượt.<br>
                <strong>Xin chân thành cảm ơn sự thông cảm của quý vị!</strong>
            </p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    if st.session_state.get("pending_submitted_id"):
        req_id = st.session_state["pending_submitted_id"]
        sub_email = st.session_state.get("pending_submitted_email", "")
        st.success(
            f"Đã ghi nhận hồ sơ #{req_id}. Phiếu kết quả xét miễn trừ sẽ được gửi về địa chỉ **{sub_email}** ngay khi hệ thống xử lý xong. Xin chân thành cảm ơn!"
        )
        return

    pending_files: list[tuple[str, bytes]] = st.session_state.get("pending_files", [])
    with st.form("quota_email_callback_form"):
        st.markdown("**Đăng ký nhận phiếu kết quả qua Email**")
        c1, c2, c3 = st.columns([1.4, 1.2, 1.0])
        req_email = c1.text_input("Địa chỉ Email nhận kết quả (*)", placeholder="vd: sinhvien@gmail.com")
        req_name = c2.text_input("Họ và tên", placeholder="Nguyễn Văn A")
        req_phone = c3.text_input("Số điện thoại (tùy chọn)", placeholder="09xx...")
        submitted = st.form_submit_button(
            "Gửi yêu cầu nhận kết quả qua Email",
            type="primary",
            use_container_width=True,
        )
        if submitted:
            if not is_valid_email(req_email):
                st.error("Vui lòng nhập địa chỉ Email hợp lệ.")
            elif not pending_files:
                st.error("Vui lòng tải lên tệp bảng điểm trước khi gửi yêu cầu.")
            else:
                prog_idx = min(st.session_state.get("selected_prog_idx", 0), max(len(curricula) - 1, 0))
                prog = curricula[prog_idx] if curricula else None
                prog_id = prog.id if prog else ""
                prog_label = f"{prog.ten_nganh} — {prog.he_dao_tao}" if prog else "Chưa chọn"
                req_id, _ = save_pending_request(
                    email=req_email,
                    full_name=req_name,
                    phone=req_phone,
                    program_id=prog_id,
                    program_label=prog_label,
                    files=pending_files,
                    email_cfg=EmailConfig.from_env(),
                )
                st.session_state["pending_submitted_id"] = req_id
                st.session_state["pending_submitted_email"] = req_email.strip()
                st.rerun()


def _pdf_bytes_to_images(pdf_bytes: bytes) -> list[bytes]:
    images: list[bytes] = []
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        for page in doc:
            pix = page.get_pixmap(dpi=180)
            images.append(pix.tobytes("jpeg"))
    finally:
        doc.close()
    return images


def _init_session_state() -> None:
    if "curricula" not in st.session_state:
        saved = filter_vb1_only(load_saved_curricula())
        if not saved and DEFAULT_CURRICULUM_PDF_DIR.exists():
            auto_loaded: list[CurriculumProgram] = []
            for pdf_path in sorted(DEFAULT_CURRICULUM_PDF_DIR.glob("*.pdf")):
                try:
                    auto_loaded.extend(filter_vb1_only(parse_curriculum_pdf(pdf_path)))
                except Exception:
                    pass
            saved = auto_loaded
        st.session_state["curricula"] = saved
    else:
        st.session_state["curricula"] = filter_vb1_only(st.session_state["curricula"])

    st.session_state.setdefault("selected_prog_idx", 0)
    st.session_state.setdefault("transcript", None)
    st.session_state.setdefault("preprocessed_pages", [])
    st.session_state.setdefault("exemption_report", None)
    st.session_state.setdefault("synonym_dict", SynonymDictionary())
    st.session_state.setdefault("history_store", HistoryStore())
    st.session_state.setdefault("current_record_id", None)
    st.session_state.setdefault("quota_exceeded", False)
    st.session_state.setdefault("pending_files", [])
    st.session_state.setdefault("pending_submitted_id", None)
    st.session_state.setdefault("pending_submitted_email", "")
    st.session_state.setdefault("show_admin_panel", str(st.query_params.get("admin", "")) == "1")
    st.session_state.setdefault("admin_authenticated", False)
    st.session_state.setdefault("last_error_detail", "")


def _recalculate_report_totals(report: ExemptionReport) -> None:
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

    total_tc = report.program.tong_tin_chi or sum(
        (c.so_tin_chi or 0.0) for c in report.program.courses
    )
    report.total_exempt_credits = round(exempt_tc, 1)
    report.total_review_credits = round(review_tc, 1)
    report.total_remaining_credits = round(max(0.0, total_tc - exempt_tc), 1)
    report.exemption_percent = (
        round((exempt_tc / total_tc) * 100.0, 1) if total_tc > 0 else 0.0
    )


def _get_logo_data_uri() -> str:
    if not LOGO_PATH.exists():
        return ""
    b64 = base64.b64encode(LOGO_PATH.read_bytes()).decode("ascii")
    return f"data:image/png;base64,{b64}"


def _render_header() -> None:
    logo_uri = _get_logo_data_uri()
    logo_html = f'<img class="portal-logo" src="{logo_uri}" alt="Logo DLA" />' if logo_uri else ""
    c_hdr, c_adm = st.columns([6.5, 1.0], vertical_alignment="center")
    with c_hdr:
        st.markdown(
            f"""
            <div class="portal-header">
                {logo_html}
                <div>
                    <div class="portal-school">Trường Đại học Kinh tế Công nghiệp Long An</div>
                    <div class="portal-title">HỆ THỐNG ĐỌC BẢNG ĐIỂM &amp; XÉT MIỄN TRỪ HỌC PHẦN</div>
                    <div class="portal-sub">Đối chiếu bảng điểm sinh viên với chương trình đào tạo và tính tổng tín chỉ cần học</div>
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
    with c_adm:
        if st.session_state.get("show_admin_panel"):
            if st.button("Về trang chính", use_container_width=True):
                st.session_state["show_admin_panel"] = False
                st.rerun()
        else:
            if st.button("Quản trị", use_container_width=True):
                st.session_state["show_admin_panel"] = True
                st.rerun()


def _render_input_section(ai_config: AIConfig) -> None:
    curricula: list[CurriculumProgram] = st.session_state["curricula"]

    if st.session_state.get("quota_exceeded"):
        _render_quota_notice_and_email_form(curricula)

    col_left, col_right = st.columns([1.0, 1.4], gap="medium")

    with col_left:
        st.markdown(
            '<div class="panel-box"><div class="panel-title">1. Chương trình đào tạo đối chiếu (Chỉ xét Văn bằng 1)</div>',
            unsafe_allow_html=True,
        )
        if curricula:
            prog_idx = st.selectbox(
                "Chọn ngành & hệ đào tạo",
                options=list(range(len(curricula))),
                index=min(st.session_state["selected_prog_idx"], len(curricula) - 1),
                format_func=lambda i: f"{curricula[i].ten_nganh} — {curricula[i].he_dao_tao} ({curricula[i].tong_tin_chi or '?'} TC)",
                label_visibility="collapsed",
            )
            st.session_state["selected_prog_idx"] = prog_idx
            sel_prog = curricula[prog_idx]
            st.caption(
                f"{sel_prog.truong or 'Chương trình đào tạo'} · {len(sel_prog.courses)} học phần · Tổng {sel_prog.tong_tin_chi or '?'} tín chỉ"
            )
        else:
            st.warning("Chưa có dữ liệu chương trình đào tạo.")

        with st.expander("Thêm chương trình đào tạo mới (PDF / Excel)", expanded=not bool(curricula)):
            up_cur = st.file_uploader(
                "Chọn file PDF hoặc Excel",
                type=["pdf", "xlsx"],
                key="cur_uploader",
            )
            if up_cur is not None:
                if up_cur.name.lower().endswith(".pdf"):
                    if st.button("Nạp từ PDF", use_container_width=True):
                        parsed = filter_vb1_only(parse_curriculum_pdf(up_cur.getvalue()))
                        if parsed:
                            by_id = {p.id: p for p in curricula}
                            for p in parsed:
                                by_id[p.id] = p
                            st.session_state["curricula"] = list(by_id.values())
                            save_curricula(st.session_state["curricula"])
                            st.success(f"Đã nạp {len(parsed)} chương trình Văn bằng 1.")
                            st.rerun()
                        else:
                            st.warning("Không tìm thấy chương trình Văn bằng 1 trong file PDF này.")
                else:
                    nganh = st.text_input("Tên ngành", value="Ngôn ngữ Anh")
                    if st.button("Nạp từ Excel (Văn bằng 1)", use_container_width=True):
                        prog = parse_curriculum_excel(up_cur.getvalue(), nganh, "Văn bằng 1")
                        by_id = {p.id: p for p in curricula}
                        by_id[prog.id] = prog
                        st.session_state["curricula"] = list(by_id.values())
                        save_curricula(st.session_state["curricula"])
                        st.success("Đã nạp chương trình đào tạo.")
                        st.rerun()

        st.markdown("</div>", unsafe_allow_html=True)

    with col_right:
        st.markdown(
            '<div class="panel-box"><div class="panel-title">2. Tải ảnh chụp hoặc file PDF bảng điểm</div>',
            unsafe_allow_html=True,
        )
        uploaded_files = st.file_uploader(
            "Chọn 1 hoặc nhiều trang bảng điểm (JPG, PNG, PDF)",
            type=["jpg", "jpeg", "png", "pdf"],
            accept_multiple_files=True,
            label_visibility="collapsed",
        )

        ready, _ = ai_config.is_ready()
        if not ready:
            st.warning("Hệ thống đang bảo trì kết nối xử lý. Quý vị vui lòng quay lại sau ít phút. Xin cảm ơn!")

        b1, b2 = st.columns([2.2, 1])
        with b1:
            run_clicked = st.button(
                f"Đọc bảng điểm & So sánh ({len(uploaded_files)} tệp)"
                if uploaded_files
                else "Đọc bảng điểm & So sánh",
                type="primary",
                use_container_width=True,
                disabled=not (uploaded_files and curricula and ready),
            )
        with b2:
            if st.session_state.get("exemption_report") is not None:
                if st.button("Xóa / Hồ sơ mới", use_container_width=True):
                    st.session_state["transcript"] = None
                    st.session_state["preprocessed_pages"] = []
                    st.session_state["exemption_report"] = None
                    st.session_state["quota_exceeded"] = False
                    st.rerun()

        if run_clicked and uploaded_files and curricula:
            st.session_state["quota_exceeded"] = False
            st.session_state["pending_submitted_id"] = None
            st.session_state["pending_files"] = [(f.name, f.getvalue()) for f in uploaded_files]
            prog_bar = st.progress(0.05, text="Đang chuẩn bị dữ liệu ảnh...")
            try:
                image_list: list[bytes] = []
                for f in uploaded_files:
                    if f.name.lower().endswith(".pdf"):
                        image_list.extend(_pdf_bytes_to_images(f.getvalue()))
                    else:
                        image_list.append(f.getvalue())

                def _cb(cur_p: int, total_p: int, msg: str) -> None:
                    prog_bar.progress(min(0.1 + 0.65 * (cur_p / max(total_p, 1)), 0.75), text=msg)

                ext_out: ExtractionOutput = extract_transcript_from_images(
                    image_bytes_list=image_list,
                    ai_config=ai_config,
                    preprocess_options=INTERNAL_PREPROCESS_OPTIONS,
                    progress_callback=_cb,
                )

                prog_bar.progress(0.85, text="Đang đối chiếu với chương trình đào tạo...")
                target_program = curricula[st.session_state["selected_prog_idx"]]
                report = evaluate_exemptions(
                    transcript=ext_out.transcript,
                    program=target_program,
                    rules=INTERNAL_EXEMPTION_RULES,
                    dictionary=st.session_state["synonym_dict"],
                    ai_config=ai_config,
                )

                st.session_state["transcript"] = ext_out.transcript
                st.session_state["preprocessed_pages"] = ext_out.preprocessed_pages
                st.session_state["exemption_report"] = report

                # Tự động lưu vào lịch sử cho quản trị viên đối chiếu sau này
                try:
                    raw_imgs = [p.original_bytes for p in ext_out.preprocessed_pages]
                    rec_id = st.session_state["history_store"].save_new_record(
                        transcript=ext_out.transcript,
                        report=report,
                        image_bytes_list=raw_imgs,
                        status="Mới đọc",
                    )
                    st.session_state["current_record_id"] = rec_id
                except Exception:
                    st.session_state["current_record_id"] = None

                prog_bar.empty()
                st.rerun()
            except Exception as exc:
                prog_bar.empty()
                err_detail = f"{type(exc).__name__}: {exc}"
                logger.exception("Transcript processing error: %s", err_detail)
                st.session_state["last_error_detail"] = err_detail
                if isinstance(exc, APIQuotaExceededError) or is_quota_error(exc):
                    st.session_state["quota_exceeded"] = True
                    st.rerun()
                else:
                    st.error(
                        "Không thể đọc bảng điểm từ tệp vừa tải lên. Vui lòng kiểm tra ảnh rõ nét và thử lại."
                    )

        st.markdown("</div>", unsafe_allow_html=True)


def _render_results_section() -> None:
    report: Optional[ExemptionReport] = st.session_state.get("exemption_report")
    transcript: Optional[TranscriptData] = st.session_state.get("transcript")
    if report is None or transcript is None:
        return

    stu = report.student_info
    prog = report.program

    # Thông tin sinh viên + nút xuất Excel
    top_l, top_r = st.columns([2.8, 1], vertical_alignment="center")
    with top_l:
        meta_parts = [
            x
            for x in [
                f"Mã SV: {stu.ma_sv}" if stu.ma_sv else None,
                stu.truong_cap_bang,
                f"Ngành cũ: {stu.nganh_dao_tao}" if stu.nganh_dao_tao else None,
                f"Năm TN: {stu.nam_tot_nghiep}" if stu.nam_tot_nghiep else None,
            ]
            if x
        ]
        st.markdown(
            f"""
            <div class="student-bar">
                <div>
                    <div class="student-bar-name">{stu.ho_ten or "Hồ sơ sinh viên"}</div>
                    <div class="student-bar-meta">{" | ".join(meta_parts) if meta_parts else "Đã trích xuất từ bảng điểm"}</div>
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
        safe_name = (stu.ho_ten or "sinh_vien").replace(" ", "_")
        st.download_button(
            label="Xuất phiếu Excel (.xlsx)",
            data=excel_bytes,
            file_name=f"Phieu_Mien_Tru_{safe_name}.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            type="primary",
            use_container_width=True,
        )

    # Dải số liệu tổng hợp phẳng 4 cột
    exempt_cnt = sum(1 for d in report.decisions if d.status == "EXEMPT")
    review_cnt = sum(1 for d in report.decisions if d.status == "REVIEW")
    not_cnt = sum(1 for d in report.decisions if d.status == "NOT_EXEMPT")
    total_prog_tc = prog.tong_tin_chi or sum(
        (c.so_tin_chi or 0.0) for c in prog.courses
    )
    exempt_sub_note = f"{exempt_cnt} môn ({report.exemption_percent}%)"

    st.markdown(
        f"""
        <div class="summary-strip">
            <div class="summary-cell highlight">
                <div class="summary-label">Tổng tín chỉ cần phải học</div>
                <div class="summary-num">{report.total_remaining_credits:g} TC</div>
                <div class="summary-note">CTĐT {total_prog_tc:g} TC − Miễn {report.total_exempt_credits:g} TC</div>
            </div>
            <div class="summary-cell">
                <div class="summary-label">Đã xác nhận miễn</div>
                <div class="summary-num">{report.total_exempt_credits:g} TC</div>
                <div class="summary-note">{exempt_sub_note}</div>
            </div>
            <div class="summary-cell">
                <div class="summary-label">Chờ xem xét</div>
                <div class="summary-num">{review_cnt} môn</div>
                <div class="summary-note">{report.total_review_credits:g} tín chỉ cần duyệt</div>
            </div>
            <div class="summary-cell">
                <div class="summary-label">Chưa có trên bảng điểm</div>
                <div class="summary-num">{not_cnt} môn</div>
                <div class="summary-note">Đã đọc {len(transcript.courses)} môn từ ảnh</div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    for gw in report.global_warnings:
        st.info(gw)

    tab_compare, tab_image = st.tabs(
        ["Đối chiếu 2 bảng & Xác nhận miễn trừ", "Ảnh bảng điểm gốc"]
    )

    with tab_compare:
        f_col, s_col = st.columns([2.2, 1.2])
        with f_col:
            status_filter = st.radio(
                "Bộ lọc",
                options=["ALL", "MATCHED", "EXEMPT", "REVIEW", "NOT_EXEMPT"],
                format_func=lambda x: {
                    "ALL": f"Tất cả ({len(report.decisions)})",
                    "MATCHED": f"Giống / Tương đương ({exempt_cnt + review_cnt})",
                    "EXEMPT": f"Đã miễn ({exempt_cnt})",
                    "REVIEW": f"Chờ duyệt ({review_cnt})",
                    "NOT_EXEMPT": f"Cần học ({not_cnt})",
                }[x],
                horizontal=True,
                label_visibility="collapsed",
            )
        with s_col:
            search_kw = st.text_input(
                "Tìm môn học",
                placeholder="Tìm tên môn trên cả 2 bảng...",
                label_visibility="collapsed",
            ).strip().lower()

        matched_tr_names = {
            m.ten_mon
            for d in report.decisions
            if d.matched_transcript_courses
            for m in d.matched_transcript_courses
        }

        col_ctdt, col_bd = st.columns([1.45, 1.0], gap="medium")

        # BẢNG 1 (TRÁI): CHƯƠNG TRÌNH ĐÀO TẠO + XÁC NHẬN MIỄN
        with col_ctdt:
            st.markdown(
                f'<div class="tbl-heading">Bảng 1: Chương trình đào tạo ({prog.ten_nganh} — {prog.he_dao_tao})</div>',
                unsafe_allow_html=True,
            )
            ctdt_rows = []
            row_to_dec_idx: list[int] = []
            for idx, dec in enumerate(report.decisions):
                if status_filter == "MATCHED" and not dec.matched_transcript_courses:
                    continue
                elif status_filter in ("EXEMPT", "REVIEW", "NOT_EXEMPT") and dec.status != status_filter:
                    continue

                if search_kw:
                    in_cur = search_kw in dec.curriculum_course.ten_hoc_phan.lower()
                    in_tr = any(search_kw in m.ten_mon.lower() for m in dec.matched_transcript_courses)
                    if not (in_cur or in_tr):
                        continue

                if dec.matched_transcript_courses:
                    matched_label = " + ".join(m.ten_mon for m in dec.matched_transcript_courses)
                    if dec.confidence >= 0.95 or dec.match_tier == "DICTIONARY":
                        sim_label = "Giống"
                    else:
                        sim_label = f"Tương đương ({int(dec.confidence * 100)}%)"
                else:
                    matched_label = "—"
                    sim_label = "Không có"

                cur_tc = dec.curriculum_course.so_tin_chi
                tc_cell = f"{cur_tc:g}" if cur_tc is not None else "ĐK"

                ctdt_rows.append(
                    {
                        "Học phần (CTĐT)": dec.curriculum_course.ten_hoc_phan,
                        "TC": tc_cell,
                        "Môn trên bảng điểm": matched_label,
                        "So sánh": sim_label,
                        "Xác nhận miễn": dec.status == "EXEMPT",
                    }
                )
                row_to_dec_idx.append(idx)

            if not ctdt_rows:
                st.info("Không có học phần nào khớp bộ lọc.")
            else:
                edited_ctdt = st.data_editor(
                    pd.DataFrame(ctdt_rows),
                    use_container_width=True,
                    hide_index=True,
                    height=520,
                    disabled=["Học phần (CTĐT)", "TC", "Môn trên bảng điểm", "So sánh"],
                    column_config={
                        "Học phần (CTĐT)": st.column_config.TextColumn("Học phần (CTĐT)", width="medium"),
                        "TC": st.column_config.TextColumn("TC", width="small"),
                        "Môn trên bảng điểm": st.column_config.TextColumn("Môn giống / tương đương", width="medium"),
                        "So sánh": st.column_config.TextColumn("So sánh", width="small"),
                        "Xác nhận miễn": st.column_config.CheckboxColumn("Miễn", width="small"),
                    },
                    key="editor_ctdt_confirm",
                )

                if st.button("Lưu xác nhận & Tính lại tín chỉ", type="primary", use_container_width=True):
                    for r_pos, dec_i in enumerate(row_to_dec_idx):
                        checked = bool(edited_ctdt.iloc[r_pos]["Xác nhận miễn"])
                        dec_obj = report.decisions[dec_i]
                        if checked:
                            dec_obj.status = "EXEMPT"
                            if not dec_obj.reason or "Không tìm thấy" in dec_obj.reason:
                                dec_obj.reason = "Đã được xác nhận miễn trừ."
                            if dec_obj.matched_transcript_courses:
                                st.session_state["synonym_dict"].add_equivalence(
                                    dec_obj.curriculum_course.ten_hoc_phan,
                                    dec_obj.matched_transcript_courses[0].ten_mon,
                                )
                        else:
                            if dec_obj.status == "EXEMPT":
                                dec_obj.status = (
                                    "REVIEW" if dec_obj.matched_transcript_courses else "NOT_EXEMPT"
                                )
                    _recalculate_report_totals(report)
                    if st.session_state.get("current_record_id"):
                        st.session_state["history_store"].update_record_report(
                            st.session_state["current_record_id"],
                            report,
                            status="Đã duyệt",
                        )
                    st.rerun()

        # BẢNG 2 (PHẢI): BẢNG ĐIỂM SINH VIÊN (GỌN 4 CỘT)
        with col_bd:
            st.markdown(
                f'<div class="tbl-heading">Bảng 2: Bảng điểm sinh viên ({len(transcript.courses)} môn)</div>',
                unsafe_allow_html=True,
            )
            bd_rows = []
            for tc in transcript.courses:
                if search_kw and search_kw not in tc.ten_mon.lower():
                    continue
                if tc.khoi_luong is None:
                    tc_disp = "—"
                elif tc.don_vi == "TC":
                    tc_disp = f"{tc.khoi_luong:g}"
                else:
                    tc_disp = f"{tc.khoi_luong:g} {tc.don_vi}"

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
                height=520,
                column_config={
                    "Tên môn học": st.column_config.TextColumn("Tên môn học", width="large"),
                    "TC": st.column_config.TextColumn("TC", width="small"),
                    "Trạng thái": st.column_config.TextColumn("Trạng thái", width="small"),
                },
            )

        with st.expander("Ghép thủ công môn bảng điểm vào học phần CTĐT"):
            c_cur, c_tr, c_btn = st.columns([1.4, 1.4, 0.8], vertical_alignment="bottom")
            dec_idx = c_cur.selectbox(
                "Học phần CTĐT",
                options=list(range(len(report.decisions))),
                format_func=lambda i: report.decisions[i].curriculum_course.ten_hoc_phan,
            )
            tr_opts = [tc.ten_mon for tc in transcript.courses]
            chosen_tr = c_tr.selectbox("Môn tương đương trên bảng điểm", options=tr_opts)
            if c_btn.button("Ghép & Miễn", type="primary", use_container_width=True):
                target_dec = report.decisions[dec_idx]
                found = next((t for t in transcript.courses if t.ten_mon == chosen_tr), None)
                if found:
                    target_dec.matched_transcript_courses = [found]
                    target_dec.status = "EXEMPT"
                    target_dec.match_tier = "MANUAL"
                    target_dec.confidence = 1.0
                    target_dec.reason = f"Xác nhận tương đương với '{found.ten_mon}'."
                    st.session_state["synonym_dict"].add_equivalence(
                        target_dec.curriculum_course.ten_hoc_phan,
                        found.ten_mon,
                    )
                    _recalculate_report_totals(report)
                    if st.session_state.get("current_record_id"):
                        st.session_state["history_store"].update_record_report(
                            st.session_state["current_record_id"],
                            report,
                            status="Đã duyệt",
                        )
                    st.rerun()

    with tab_image:
        pages = st.session_state.get("preprocessed_pages", [])
        if pages:
            p_idx = 0
            if len(pages) > 1:
                p_idx = st.selectbox(
                    "Chọn trang",
                    options=list(range(len(pages))),
                    format_func=lambda i: f"Trang {i + 1}",
                )
            page_item = pages[p_idx]
            img_bytes = page_item if isinstance(page_item, (bytes, bytearray)) else page_item.original_bytes
            st.image(
                img_bytes,
                use_container_width=True,
                caption=f"Trang {p_idx + 1}",
            )
        else:
            st.info("Không có ảnh gốc đính kèm.")


def _render_admin_panel() -> None:
    st.markdown(
        '<div class="panel-box"><div class="panel-title">Cổng Quản Trị — Lịch Sử Hồ Sơ &amp; Đối Chiếu Môn Học</div>',
        unsafe_allow_html=True,
    )

    if not st.session_state.get("admin_authenticated"):
        with st.form("admin_login_form"):
            pw = st.text_input("Mật khẩu quản trị", type="password", placeholder="Nhập mật khẩu quản trị viên...")
            ok = st.form_submit_button("Đăng nhập quản trị", type="primary")
            if ok:
                if pw == get_admin_password():
                    st.session_state["admin_authenticated"] = True
                    st.rerun()
                else:
                    st.error("Mật khẩu quản trị không đúng.")
        st.markdown("</div>", unsafe_allow_html=True)
        return

    store: HistoryStore = st.session_state["history_store"]
    records = store.list_records(limit=300)

    # Khối chẩn đoán kỹ thuật (chỉ hiển thị cho Quản trị viên)
    ai_cfg = AIConfig.from_env()
    ready, status_msg = ai_cfg.is_ready()
    with st.expander("Chẩn đoán kết nối AI & Nhật ký lỗi gần nhất (Quản trị)", expanded=bool(st.session_state.get("last_error_detail"))):
        key_hint = (
            f"Đã nạp ({len(ai_cfg.gemini_api_key)} ký tự, bắt đầu bằng '{ai_cfg.gemini_api_key[:4]}...')"
            if ai_cfg.gemini_api_key
            else "Trống"
        )
        st.write(f"- **Trạng thái cấu hình:** `{status_msg}` (`ready={ready}`)")
        if ai_cfg.provider == "gemini":
            st.write(f"- **Gemini API Key:** {key_hint} | **Model:** `{ai_cfg.gemini_model}`")
        else:
            st.write(f"- **Local VLM:** `{ai_cfg.local_vlm_model}` @ `{ai_cfg.local_vlm_base_url}`")

        if st.session_state.get("last_error_detail"):
            st.error(f"Lỗi gần nhất: `{st.session_state['last_error_detail']}`")

        if st.button("Kiểm tra kết nối AI ngay"):
            try:
                if ai_cfg.provider == "gemini":
                    from google import genai

                    client = genai.Client(api_key=ai_cfg.gemini_api_key)
                    resp = client.models.generate_content(
                        model=ai_cfg.gemini_model,
                        contents="Reply OK",
                    )
                    st.success(f"Kết nối Gemini thành công! Phản hồi: {resp.text.strip()[:50]}")
                else:
                    import requests

                    r = requests.get(ai_cfg.local_vlm_base_url.rstrip("/") + "/models", timeout=5)
                    st.success(f"Kết nối Local VLM thành công! HTTP {r.status_code}")
            except Exception as exc:
                st.error(f"Kiểm tra thất bại — {type(exc).__name__}: {exc}")

    c_search, c_status, c_logout = st.columns([2.2, 1.2, 0.8], vertical_alignment="bottom")
    kw = c_search.text_input(
        "Tìm hồ sơ",
        placeholder="Tìm theo họ tên sinh viên, mã SV, trường cũ hoặc mã hồ sơ...",
        label_visibility="collapsed",
    ).strip().lower()
    st_filter = c_status.selectbox(
        "Trạng thái",
        options=["Tất cả", "Mới đọc", "Đã duyệt"],
        label_visibility="collapsed",
    )
    if c_logout.button("Đăng xuất", use_container_width=True):
        st.session_state["admin_authenticated"] = False
        st.session_state["show_admin_panel"] = False
        st.rerun()

    filtered = [
        r
        for r in records
        if (st_filter == "Tất cả" or r.status == st_filter)
        and (
            not kw
            or kw in r.student_name.lower()
            or kw in r.student_id.lower()
            or kw in r.source_school.lower()
            or kw in r.id.lower()
        )
    ]

    if not filtered:
        st.info("Chưa có hồ sơ lịch sử nào khớp bộ lọc.")
        st.markdown("</div>", unsafe_allow_html=True)
        return

    hist_rows = [
        {
            "Mã hồ sơ": r.id,
            "Thời gian": r.created_at,
            "Sinh viên": r.student_name,
            "Trường cũ": r.source_school,
            "CTĐT đích": r.program_label,
            "TC miễn": r.exempt_credits,
            "TC cần học": r.remaining_credits,
            "Trạng thái": r.status,
        }
        for r in filtered
    ]
    st.dataframe(
        pd.DataFrame(hist_rows),
        use_container_width=True,
        hide_index=True,
        height=260,
    )

    sel_col, open_col, del_col = st.columns([2.8, 1.1, 0.7], vertical_alignment="bottom")
    sel_id = sel_col.selectbox(
        "Chọn hồ sơ để mở đối chiếu & thao tác",
        options=[r.id for r in filtered],
        format_func=lambda rid: next(
            (
                f"{r.created_at} | {r.student_name} — {r.source_school or 'Không rõ trường'} (Cần học: {r.remaining_credits:g} TC · {r.status})"
                for r in filtered
                if r.id == rid
            ),
            rid,
        ),
    )
    if open_col.button("Mở hồ sơ đối chiếu", type="primary", use_container_width=True):
        loaded = store.get_record(sel_id)
        if loaded is not None:
            st.session_state["transcript"] = loaded.transcript
            st.session_state["exemption_report"] = loaded.report
            st.session_state["preprocessed_pages"] = loaded.image_bytes_list
            st.session_state["current_record_id"] = loaded.summary.id
            st.rerun()
    if del_col.button("Xóa hồ sơ", use_container_width=True):
        store.delete_record(sel_id)
        if st.session_state.get("current_record_id") == sel_id:
            st.session_state["current_record_id"] = None
            st.session_state["transcript"] = None
            st.session_state["exemption_report"] = None
            st.session_state["preprocessed_pages"] = []
        st.rerun()

    st.markdown("</div>", unsafe_allow_html=True)

    # Hiển thị ngay giao diện 2 bảng đối chiếu + ảnh gốc cho hồ sơ đang mở
    if st.session_state.get("exemption_report") is not None:
        st.caption(f"Đang mở hồ sơ quản trị: **{st.session_state.get('current_record_id')}** — mọi thao tác lưu xác nhận hoặc ghép môn sẽ tự cập nhật vào lịch sử.")
        _render_results_section()


def main() -> None:
    _inject_portal_css()
    _init_session_state()

    ai_config = AIConfig.from_env()
    _render_header()

    if st.session_state.get("show_admin_panel"):
        _render_admin_panel()
    else:
        _render_input_section(ai_config)
        _render_results_section()


if __name__ == "__main__":
    main()

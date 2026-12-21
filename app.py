"""Trường Đại học Kinh tế Công nghiệp Long An — Hệ Thống Đọc Bảng Điểm & Xét Miễn Trừ Học Phần.

3 luồng độc lập:
1. Học viên nộp bảng điểm (nhập Email -> đọc bảng điểm -> tạo link hồ sơ riêng & gửi email)
2. Học viên xem hồ sơ qua link cá nhân (?record=<ID>&token=<TOKEN>) — tự động cập nhật khi Admin xác thực
3. Cổng Quản trị viên tách biệt (core/ui/admin_portal.py) — quản lý Đợt/Năm, đối chiếu 2 bảng, xác thực & gửi lại email
"""
from __future__ import annotations

import base64
import logging
from pathlib import Path

import fitz  # PyMuPDF
import streamlit as st
from PIL import Image

from core.ai_providers.base import APIQuotaExceededError, is_quota_error
from core.config import AIConfig, DEFAULT_CURRICULUM_PDF_DIR, EmailConfig, get_app_base_url
from core.curriculum.pdf_parser import (
    filter_vb1_only,
    load_saved_curricula,
    parse_curriculum_pdf,
)
from core.matcher.dictionary import SynonymDictionary
from core.matcher.exemption_engine import evaluate_exemptions
from core.notifications.email_queue import (
    build_student_record_link,
    is_valid_email,
    save_pending_request,
    send_student_initial_link_email,
)
from core.schemas import CurriculumProgram, ExemptionRules
from core.storage.history_store import HistoryStore
from core.ui.admin_portal import render_admin_portal
from core.ui.student_portal import render_student_record_view
from core.vision.extractor import ExtractionOutput, extract_transcript_from_images
from core.vision.preprocessor import PreprocessOptions

logger = logging.getLogger(__name__)
LOGO_PATH = Path(__file__).resolve().parent / "assets" / "logo_dla.png"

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
        .summary-cell:last-child { border-right: none; }
        .summary-cell.highlight { background: #F1F5F9; }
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
        .summary-cell.highlight .summary-num { color: #1B365D; }
        .summary-note {
            font-size: 0.78rem;
            color: #64748B;
            margin-top: 0.2rem;
        }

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


def _pdf_bytes_to_images(pdf_bytes: bytes) -> list[bytes]:
    images: list[bytes] = []
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        for page in doc:
            images.append(page.get_pixmap(dpi=180).tobytes("jpeg"))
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
    st.session_state.setdefault("synonym_dict", SynonymDictionary())
    st.session_state.setdefault("history_store", HistoryStore())
    st.session_state.setdefault("quota_exceeded", False)
    st.session_state.setdefault("pending_files", [])
    st.session_state.setdefault("pending_submitted_id", None)
    st.session_state.setdefault("pending_submitted_email", "")
    st.session_state.setdefault("show_admin_panel", str(st.query_params.get("admin", "")) == "1")
    st.session_state.setdefault("admin_authenticated", False)
    st.session_state.setdefault("last_error_detail", "")
    st.session_state.setdefault("last_submitted_record_id", None)
    st.session_state.setdefault("last_submitted_token", None)
    st.session_state.setdefault("last_email_sent_ok", None)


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
                    <div class="portal-sub">Đối chiếu bảng điểm sinh viên với chương trình đào tạo Văn bằng 1 và tính tổng tín chỉ cần học</div>
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
    with c_adm:
        if st.session_state.get("show_admin_panel"):
            if st.button("Về trang chính", use_container_width=True):
                st.session_state["show_admin_panel"] = False
                st.query_params.clear()
                st.rerun()
        else:
            if st.button("Quản trị", use_container_width=True):
                st.session_state["show_admin_panel"] = True
                st.rerun()


def _render_quota_notice(
    curricula: list[CurriculumProgram],
    prefill_email: str,
    prefill_name: str,
    prefill_phone: str,
) -> None:
    st.markdown(
        """
        <div class="quota-notice">
            <div class="quota-notice-title">Hệ thống tạm thời đạt giới hạn lượt xử lý</div>
            <p class="quota-notice-body">
                Lượt xử lý tự động trong khung giờ hiện tại đã tạm hết.
                Quý thầy/cô và anh/chị có thể quay lại sau ít phút, hoặc xác nhận gửi hồ sơ vào hàng chờ
                để hệ thống tự động xử lý và gửi đường link kết quả về địa chỉ email đã đăng ký.<br>
                <strong>Xin chân thành cảm ơn sự thông cảm của quý vị!</strong>
            </p>
        </div>
        """,
        unsafe_allow_html=True,
    )
    if st.session_state.get("pending_submitted_id"):
        st.success(
            f"Đã ghi nhận hồ sơ #{st.session_state['pending_submitted_id']}. Đường link kết quả sẽ được gửi về **{st.session_state['pending_submitted_email']}** ngay khi xử lý xong. Xin chân thành cảm ơn!"
        )
        return

    pending_files = st.session_state.get("pending_files", [])
    if pending_files and is_valid_email(prefill_email):
        if st.button("Lưu hồ sơ vào hàng chờ & Nhận kết quả qua Email", type="primary"):
            prog_idx = min(st.session_state.get("selected_prog_idx", 0), max(len(curricula) - 1, 0))
            prog = curricula[prog_idx] if curricula else None
            req_id, _ = save_pending_request(
                email=prefill_email,
                full_name=prefill_name,
                phone=prefill_phone,
                program_id=prog.id if prog else "",
                program_label=f"{prog.ten_nganh} — {prog.he_dao_tao}" if prog else "Văn bằng 1",
                files=pending_files,
                email_cfg=EmailConfig.from_env(),
            )
            st.session_state["pending_submitted_id"] = req_id
            st.session_state["pending_submitted_email"] = prefill_email.strip()
            st.rerun()


def _render_student_submission_flow(ai_config: AIConfig, store: HistoryStore) -> None:
    curricula: list[CurriculumProgram] = st.session_state["curricula"]
    active_batch = store.get_active_batch()
    base_url = get_app_base_url()

    # Nếu học viên vừa nộp xong trong phiên này -> hiển thị link riêng + kết quả ngay
    if st.session_state.get("last_submitted_record_id"):
        rec = store.get_record(
            st.session_state["last_submitted_record_id"],
            token=st.session_state.get("last_submitted_token"),
        )
        if rec is not None:
            link_url = build_student_record_link(rec.summary.id, rec.summary.access_token, base_url)
            if st.session_state.get("last_email_sent_ok"):
                st.success(
                    f"Đã gửi đường link hồ sơ riêng về email **{rec.summary.student_email}**. "
                    f"Khi Phòng Đào tạo xác thực số tín chỉ, hệ thống sẽ gửi lại thông báo và cập nhật trực tiếp trên link này."
                )
            else:
                st.info(
                    f"Hồ sơ **{rec.summary.id}** đã được tạo thành công cho email **{rec.summary.student_email}**. "
                    f"Anh/chị vui lòng lưu lại đường link bên dưới để theo dõi kết quả sau khi Phòng Đào tạo xác thực."
                )
            st.text_input("Đường link hồ sơ riêng của anh/chị (nhấn để sao chép)", value=link_url, disabled=True)
            render_student_record_view(rec, base_url)
            if st.button("Nộp hồ sơ bảng điểm mới"):
                st.session_state["last_submitted_record_id"] = None
                st.session_state["last_submitted_token"] = None
                st.rerun()
            return

    col_left, col_right = st.columns([1.05, 1.35], gap="medium")

    with col_left:
        st.markdown(
            f'<div class="panel-box"><div class="panel-title">1. Thông tin học viên &amp; Chương trình ({active_batch.label})</div>',
            unsafe_allow_html=True,
        )
        stu_email = st.text_input(
            "Email học viên để nhận link kết quả (*)",
            placeholder="vd: nguyenvana@gmail.com",
            help="Bắt buộc nhập email để hệ thống gửi đường link hồ sơ riêng và gửi lại kết quả sau khi quản trị viên xác thực.",
        ).strip()
        c_n, c_p = st.columns(2)
        stu_name = c_n.text_input("Họ và tên (tùy chọn)", placeholder="Tự đọc từ bảng điểm").strip()
        stu_phone = c_p.text_input("Số điện thoại (tùy chọn)", placeholder="09xx...").strip()

        if curricula:
            prog_idx = st.selectbox(
                "Chương trình đào tạo xét miễn trừ (Văn bằng 1)",
                options=list(range(len(curricula))),
                index=min(st.session_state["selected_prog_idx"], len(curricula) - 1),
                format_func=lambda i: f"{curricula[i].ten_nganh} — {curricula[i].he_dao_tao} ({curricula[i].tong_tin_chi or '?'} TC)",
            )
            st.session_state["selected_prog_idx"] = prog_idx
        else:
            st.warning("Chưa có dữ liệu chương trình đào tạo.")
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

        email_ok = is_valid_email(stu_email)
        if stu_email and not email_ok:
            st.warning("Vui lòng nhập đúng định dạng địa chỉ Email.")

        run_clicked = st.button(
            f"Đọc bảng điểm & Gửi link hồ sơ về Email ({len(uploaded_files)} tệp)"
            if uploaded_files
            else "Đọc bảng điểm & Gửi link hồ sơ về Email",
            type="primary",
            use_container_width=True,
            disabled=not (uploaded_files and curricula and ready and email_ok),
        )
        if not stu_email:
            st.caption("Vui lòng nhập Email học viên ở mục 1 trước khi bấm phân tích bảng điểm.")

        if st.session_state.get("quota_exceeded"):
            _render_quota_notice(curricula, stu_email, stu_name, stu_phone)

        if run_clicked and uploaded_files and curricula and email_ok:
            st.session_state["quota_exceeded"] = False
            st.session_state["pending_submitted_id"] = None
            st.session_state["pending_files"] = [(f.name, f.getvalue()) for f in uploaded_files]
            prog_bar = st.progress(0.05, text="Đang chuẩn bị ảnh bảng điểm...")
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

                prog_bar.progress(0.84, text="Đang đối chiếu với chương trình đào tạo Văn bằng 1...")
                target_program = curricula[st.session_state["selected_prog_idx"]]
                report = evaluate_exemptions(
                    transcript=ext_out.transcript,
                    program=target_program,
                    rules=INTERNAL_EXEMPTION_RULES,
                    dictionary=st.session_state["synonym_dict"],
                    ai_config=ai_config,
                )

                prog_bar.progress(0.92, text="Đang tạo link hồ sơ cá nhân & gửi Email...")
                raw_imgs = [p.original_bytes for p in ext_out.preprocessed_pages]
                rec_id, token = store.save_new_record(
                    transcript=ext_out.transcript,
                    report=report,
                    image_bytes_list=raw_imgs,
                    student_email=stu_email,
                    student_phone=stu_phone,
                    student_name_override=stu_name,
                    batch=active_batch,
                    status="Chờ xác thực",
                )

                email_sent_ok = False
                email_cfg = EmailConfig.from_env()
                if email_cfg.is_ready():
                    try:
                        rec_url = build_student_record_link(rec_id, token, base_url)
                        send_student_initial_link_email(
                            email_cfg=email_cfg,
                            to_email=stu_email,
                            full_name=stu_name or ext_out.transcript.student_info.ho_ten or "",
                            rec_id=rec_id,
                            record_url=rec_url,
                            report=report,
                            batch_label=active_batch.label,
                        )
                        email_sent_ok = True
                    except Exception as mail_exc:
                        logger.warning("Initial link email failed: %s", mail_exc)

                st.session_state["last_submitted_record_id"] = rec_id
                st.session_state["last_submitted_token"] = token
                st.session_state["last_email_sent_ok"] = email_sent_ok
                st.query_params["record"] = rec_id
                st.query_params["token"] = token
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


def main() -> None:
    _inject_portal_css()
    _init_session_state()

    store: HistoryStore = st.session_state["history_store"]
    syn_dict: SynonymDictionary = st.session_state["synonym_dict"]
    ai_config = AIConfig.from_env()
    _render_header()

    # 1. Cổng Quản trị viên tách biệt hoàn toàn
    if st.session_state.get("show_admin_panel"):
        render_admin_portal(store, syn_dict)
        return

    # 2. Luồng Học viên mở link hồ sơ cá nhân (?record=...&token=...)
    q_rec = str(st.query_params.get("record", "")).strip()
    q_tok = str(st.query_params.get("token", "")).strip()
    if q_rec:
        loaded = store.get_record(q_rec, token=q_tok if q_tok else None)
        if loaded is None:
            st.error("Không tìm thấy hồ sơ hoặc đường link không hợp lệ.")
            if st.button("Quay về trang nộp hồ sơ"):
                st.query_params.clear()
                st.rerun()
        else:
            render_student_record_view(loaded, base_url=get_app_base_url())
        return

    # 3. Luồng Học viên nộp bảng điểm mới
    _render_student_submission_flow(ai_config, store)


if __name__ == "__main__":
    main()

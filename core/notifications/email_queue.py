"""Pending queue storage & SMTP Gmail notification service when API quota is exhausted."""
from __future__ import annotations

import csv
import json
import mimetypes
import re
import smtplib
import uuid
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from typing import Optional

from core.config import EmailConfig, PENDING_QUEUE_DIR
from core.schemas import ExemptionReport

EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def is_valid_email(email: str) -> bool:
    return bool(email and EMAIL_REGEX.match(email.strip()))


def _send_smtp_message(email_cfg: EmailConfig, msg: EmailMessage) -> None:
    with smtplib.SMTP(email_cfg.smtp_host, email_cfg.smtp_port, timeout=20) as server:
        server.starttls()
        server.login(email_cfg.smtp_email, email_cfg.smtp_app_password)
        server.send_message(msg)


def send_acknowledgement_email(
    email_cfg: EmailConfig,
    to_email: str,
    full_name: str,
    program_label: str,
    request_id: str,
) -> None:
    msg = EmailMessage()
    msg["Subject"] = f"[Xét miễn trừ học phần] Đã tiếp nhận hồ sơ #{request_id}"
    msg["From"] = email_cfg.smtp_email
    msg["To"] = to_email
    greeting = f"Kính chào {full_name}," if full_name else "Kính chào quý vị,"
    msg.set_content(
        f"""{greeting}

Hệ thống Xét miễn trừ học phần đã tiếp nhận hồ sơ bảng điểm của quý vị:
- Mã hồ sơ: {request_id}
- Chương trình đào tạo đối chiếu: {program_label}

Do hệ thống vừa tạm đạt giới hạn lượt xử lý tự động, hồ sơ của quý vị đã được đưa vào hàng chờ ưu tiên.
Phiếu đề xuất xét miễn trừ (file Excel) sẽ được gửi trực tiếp về địa chỉ email này ngay khi hệ thống xử lý xong.

Xin chân thành cảm ơn sự thông cảm và kiên nhẫn của quý vị!
"""
    )
    _send_smtp_message(email_cfg, msg)


def send_admin_backup_email(
    email_cfg: EmailConfig,
    requester_email: str,
    full_name: str,
    phone: str,
    program_label: str,
    request_id: str,
    files: list[tuple[str, bytes]],
) -> None:
    """Forward pending request + transcript files to admin inbox so nothing is lost on Cloud."""
    if not email_cfg.admin_notify_email:
        return
    msg = EmailMessage()
    msg["Subject"] = f"[Hàng chờ hết quota] Hồ sơ #{request_id} - {requester_email}"
    msg["From"] = email_cfg.smtp_email
    msg["To"] = email_cfg.admin_notify_email
    msg.set_content(
        f"""Có hồ sơ mới đăng ký nhận kết quả qua email do hệ thống tạm hết quota:

- Mã hồ sơ: {request_id}
- Họ tên: {full_name or '(Không cung cấp)'}
- Email nhận kết quả: {requester_email}
- Điện thoại: {phone or '(Không cung cấp)'}
- CTĐT đối chiếu: {program_label}
- Số tệp đính kèm: {len(files)}

Hồ sơ đã được lưu trong data/pending_queue/{request_id}/ (nếu chạy cục bộ) và đính kèm ngay trong email này.
"""
    )
    for fname, fbytes in files:
        ctype, _ = mimetypes.guess_type(fname)
        maintype, subtype = (ctype or "application/octet-stream").split("/", 1)
        msg.add_attachment(fbytes, maintype=maintype, subtype=subtype, filename=fname)

    _send_smtp_message(email_cfg, msg)


def send_exemption_result_email(
    email_cfg: EmailConfig,
    to_email: str,
    full_name: str,
    report: ExemptionReport,
    excel_bytes: bytes,
    request_id: str = "",
) -> None:
    """Send final exemption summary + attached Excel workbook to the requester."""
    msg = EmailMessage()
    prog = report.program
    msg["Subject"] = f"[Kết quả xét miễn trừ] {prog.ten_nganh} ({prog.he_dao_tao})"
    msg["From"] = email_cfg.smtp_email
    msg["To"] = to_email

    display_name = full_name or report.student_info.ho_ten or "quý vị"
    exempt_cnt = sum(1 for d in report.decisions if d.status == "EXEMPT")
    review_cnt = sum(1 for d in report.decisions if d.status == "REVIEW")

    msg.set_content(
        f"""Kính chào {display_name},

Hệ thống đã hoàn tất đọc bảng điểm và đối chiếu với chương trình đào tạo {prog.ten_nganh} — {prog.he_dao_tao}.

Tóm tắt kết quả dự kiến:
- Tổng số tín chỉ cần phải học: {report.total_remaining_credits:g} TC
- Tổng số tín chỉ đề xuất miễn trừ: {report.total_exempt_credits:g} TC ({exempt_cnt} môn, {report.exemption_percent}%)
- Số môn cần Hội đồng xem xét thêm: {review_cnt} môn ({report.total_review_credits:g} TC)

Chi tiết từng học phần được đính kèm trong file Excel (.xlsx) của email này.
(Lưu ý: Kết quả mang tính đề xuất tự động, kết quả chính thức theo quyết định của Hội đồng xét miễn trừ.)

Xin chân thành cảm ơn quý vị đã sử dụng hệ thống!
"""
    )
    safe_name = (report.student_info.ho_ten or full_name or request_id or "sinh_vien").replace(" ", "_")
    msg.add_attachment(
        excel_bytes,
        maintype="application",
        subtype="vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=f"Phieu_Mien_Tru_{safe_name}.xlsx",
    )
    _send_smtp_message(email_cfg, msg)


def save_pending_request(
    email: str,
    full_name: str,
    phone: str,
    program_id: str,
    program_label: str,
    files: list[tuple[str, bytes]],
    email_cfg: Optional[EmailConfig] = None,
    queue_dir: Path = PENDING_QUEUE_DIR,
) -> tuple[str, bool]:
    """Save pending transcript request to disk and optionally send SMTP confirmation/admin backup.

    Returns (request_id, email_sent_ok).
    """
    now = datetime.now()
    request_id = f"{now.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    req_dir = queue_dir / request_id
    req_dir.mkdir(parents=True, exist_ok=True)

    saved_files: list[str] = []
    for idx, (fname, fbytes) in enumerate(files, start=1):
        safe_fname = f"{idx:02d}_{Path(fname).name}"
        (req_dir / safe_fname).write_bytes(fbytes)
        saved_files.append(safe_fname)

    metadata = {
        "request_id": request_id,
        "created_at": now.isoformat(timespec="seconds"),
        "status": "PENDING",
        "email": email.strip(),
        "full_name": full_name.strip(),
        "phone": phone.strip(),
        "program_id": program_id,
        "program_label": program_label,
        "files": saved_files,
        "processed_at": None,
        "error": None,
    }
    (req_dir / "metadata.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # Append summary row to requests.csv for easy tracking
    csv_path = queue_dir / "requests.csv"
    write_header = not csv_path.exists()
    with open(csv_path, "a", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        if write_header:
            writer.writerow(
                ["request_id", "created_at", "status", "email", "full_name", "phone", "program_label", "file_count"]
            )
        writer.writerow(
            [request_id, metadata["created_at"], "PENDING", metadata["email"], metadata["full_name"], metadata["phone"], program_label, len(saved_files)]
        )

    cfg = email_cfg or EmailConfig.from_env()
    email_sent = False
    if cfg.is_ready():
        try:
            send_acknowledgement_email(cfg, metadata["email"], metadata["full_name"], program_label, request_id)
            send_admin_backup_email(cfg, metadata["email"], metadata["full_name"], metadata["phone"], program_label, request_id, files)
            email_sent = True
        except Exception:
            email_sent = False

    return request_id, email_sent

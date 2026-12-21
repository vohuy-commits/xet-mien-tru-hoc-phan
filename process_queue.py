r"""Batch processor: xử lý toàn bộ hồ sơ trong hàng chờ (data/pending_queue/) và gửi email kèm file Excel.

Chạy bằng lệnh:
    .\.venv\Scripts\python.exe process_queue.py
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import fitz

from core.ai_providers.base import APIQuotaExceededError, is_quota_error
from core.config import AIConfig, DEFAULT_CURRICULUM_PDF_DIR, EmailConfig, PENDING_QUEUE_DIR
from core.curriculum.pdf_parser import filter_vb1_only, load_saved_curricula, parse_curriculum_pdf
from core.export.excel_exporter import export_exemption_report_excel
from core.matcher.dictionary import SynonymDictionary
from core.matcher.exemption_engine import evaluate_exemptions
from core.notifications.email_queue import send_exemption_result_email
from core.schemas import CurriculumProgram, ExemptionRules
from core.vision.extractor import extract_transcript_from_images
from core.vision.preprocessor import PreprocessOptions


def _load_curricula() -> dict[str, CurriculumProgram]:
    saved = filter_vb1_only(load_saved_curricula())
    if not saved and DEFAULT_CURRICULUM_PDF_DIR.exists():
        for pdf_path in sorted(DEFAULT_CURRICULUM_PDF_DIR.glob("*.pdf")):
            try:
                saved.extend(filter_vb1_only(parse_curriculum_pdf(pdf_path)))
            except Exception:
                pass
    return {p.id: p for p in saved}


def _file_to_images(path: Path) -> list[bytes]:
    raw = path.read_bytes()
    if path.suffix.lower() != ".pdf":
        return [raw]
    imgs: list[bytes] = []
    doc = fitz.open(stream=raw, filetype="pdf")
    try:
        for page in doc:
            imgs.append(page.get_pixmap(dpi=180).tobytes("jpeg"))
    finally:
        doc.close()
    return imgs


def process_pending_queue() -> None:
    if not PENDING_QUEUE_DIR.exists():
        print("Chưa có thư mục hàng chờ nào (data/pending_queue/).")
        return

    ai_cfg = AIConfig.from_env()
    ready, msg = ai_cfg.is_ready()
    if not ready:
        print(f"AI chưa sẵn sàng: {msg}")
        return

    email_cfg = EmailConfig.from_env()
    curricula_map = _load_curricula()
    syn_dict = SynonymDictionary()
    rules = ExemptionRules()
    prep_opts = PreprocessOptions()

    pending_dirs = sorted(
        p for p in PENDING_QUEUE_DIR.iterdir() if p.is_dir() and (p / "metadata.json").exists()
    )
    if not pending_dirs:
        print("Không có hồ sơ nào trong hàng chờ.")
        return

    processed = 0
    for req_dir in pending_dirs:
        meta_path = req_dir / "metadata.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if meta.get("status") != "PENDING":
            continue

        req_id = meta["request_id"]
        print(f"\n-> Đang xử lý hồ sơ {req_id} ({meta['email']})...")
        program = curricula_map.get(meta.get("program_id", ""))
        if program is None and curricula_map:
            program = next(iter(curricula_map.values()))
        if program is None:
            print("   ! Bỏ qua: không tìm thấy chương trình đào tạo.")
            continue

        image_list: list[bytes] = []
        for fname in meta.get("files", []):
            fpath = req_dir / fname
            if fpath.exists():
                image_list.extend(_file_to_images(fpath))

        if not image_list:
            print("   ! Bỏ qua: không tìm thấy ảnh bảng điểm.")
            continue

        try:
            ext_out = extract_transcript_from_images(image_list, ai_cfg, prep_opts)
            report = evaluate_exemptions(
                transcript=ext_out.transcript,
                program=program,
                rules=rules,
                dictionary=syn_dict,
                ai_config=ai_cfg,
            )
            excel_bytes = export_exemption_report_excel(report, ext_out.transcript)
            out_xlsx = req_dir / f"Phieu_Mien_Tru_{req_id}.xlsx"
            out_xlsx.write_bytes(excel_bytes)

            if email_cfg.is_ready():
                send_exemption_result_email(
                    email_cfg=email_cfg,
                    to_email=meta["email"],
                    full_name=meta.get("full_name", ""),
                    report=report,
                    excel_bytes=excel_bytes,
                    request_id=req_id,
                )
                print(f"   + Đã gửi email kèm Excel tới {meta['email']} (Cần học: {report.total_remaining_credits:g} TC)")
            else:
                print(f"   + Đã xuất {out_xlsx.name} (chưa cấu hình SMTP nên chưa gửi email tự động)")

            meta["status"] = "COMPLETED"
            meta["processed_at"] = datetime.now().isoformat(timespec="seconds")
            meta["error"] = None
            meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            processed += 1
        except Exception as exc:
            if isinstance(exc, APIQuotaExceededError) or is_quota_error(exc):
                print("   ! Lại hết quota API — dừng hàng chờ, giữ nguyên các hồ sơ còn lại ở trạng thái PENDING.")
                break
            meta["error"] = str(exc)
            meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"   ! Lỗi xử lý hồ sơ {req_id}: {exc}")

    print(f"\nHoàn tất: đã xử lý {processed} hồ sơ.")


if __name__ == "__main__":
    process_pending_queue()

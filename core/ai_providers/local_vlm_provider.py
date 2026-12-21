"""Offline / On-premise Local VLM provider (Ollama native /api/chat + OpenAI-compatible fallback).

Optimized for Qwen3-VL / Qwen2.5-VL / Gemma3 on Ollama:
- Disables unnecessary long `think` loops (`think: false`) for fast, clean structured JSON extraction
- Forces `num_ctx: 16384` so dense 60+ course transcripts are never truncated
- Uses an ultra-compact 1-line-per-course JSON template (omitting null fields) for 4x faster speed
- Includes resilient JSON repair for trailing commas or minor small-model formatting glitches
"""
from __future__ import annotations

import base64
import io
import json
import re
from typing import Optional

import requests
from openai import OpenAI
from PIL import Image

from core.ai_providers.base import (
    BaseAIProvider,
    LLMMatchBatchResponse,
    LLMMatchCandidate,
    TRANSCRIPT_EXTRACTION_PROMPT,
    build_academic_matching_prompt,
)
from core.config import AIConfig
from core.schemas import CurriculumCourse, TranscriptCourse, TranscriptData

COMPACT_TRANSCRIPT_TEMPLATE = """Trả về DUY NHẤT 1 đối tượng JSON hợp lệ (KHÔNG giải thích, mỗi môn học viết gọn trên 1 dòng và BỎ QUA các trường null/false không có trong bảng):
{
  "student_info": {"ho_ten": "...", "ngay_sinh": "...", "ma_sv": "...", "truong_cap_bang": "...", "nganh_dao_tao": "...", "trinh_do": "...", "nam_tot_nghiep": 2025},
  "courses": [
    {"stt": 1, "ma_mon": "222033", "ten_mon": "Toán ứng dụng A", "khoi_luong": 3, "don_vi": "TC", "diem_he_10": 6.9}
  ],
  "reported_total_credits": null,
  "reported_gpa_10": 7.63,
  "xep_loai": "Khá"
}
Lưu ý:
- Chỉ thêm `diem_lan_1`, `diem_thi_lai`, `diem_he_4`, `diem_chu`, `la_mon_mien`: true (nếu điểm M), `khong_tinh_gpa`: true (nếu có (*)), `phan`, `canh_bao_nhieu` KHI CÓ giá trị.
- `don_vi`: "TC", "DVHT", "HE_SO" hoặc "UNKNOWN".
- Đọc ĐẦY ĐỦ tất cả các môn ở cả cột trái và cột phải."""

COMPACT_MATCH_TEMPLATE = """Trả về DUY NHẤT 1 đối tượng JSON theo mẫu:
{
  "matches": [
    {
      "curriculum_course_name": "Tên chính xác môn trong CTĐT đích",
      "matched_transcript_indices": [0],
      "confidence": 0.9,
      "reason": "Giải trình ngắn gọn bằng tiếng Việt"
    }
  ]
}"""


def _extract_json_block(raw_text: str) -> str:
    """Safely extract JSON object from model output that may wrap it in ```json or <think>."""
    text = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL).strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, flags=re.DOTALL)
    if fence:
        return fence.group(1)
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        return text[start : end + 1]
    return text


def _parse_json_resilient(raw_text: str) -> dict:
    """Parse JSON with automatic cleanup for trailing commas or missing commas between objects."""
    block = _extract_json_block(raw_text)
    try:
        return json.loads(block)
    except json.JSONDecodeError:
        # Fix common small-LLM mistakes: trailing commas before ] or }, missing comma between }{
        fixed = re.sub(r",\s*([}\]])", r"\1", block)
        fixed = re.sub(r"\}\s*\{", "}, {", fixed)
        return json.loads(fixed)


def _downscale_for_local_vlm(img_bytes: bytes, max_dim: int = 1600) -> bytes:
    """Resize image to <=1600px on longest side for fast, sharp local VLM inference."""
    pil = Image.open(io.BytesIO(img_bytes)).convert("RGB")
    w, h = pil.size
    longest = max(w, h)
    if longest > max_dim:
        scale = max_dim / float(longest)
        pil = pil.resize((int(w * scale), int(h * scale)), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    pil.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _sanitize_transcript_dict(raw_dict: dict) -> dict:
    """Clean common small-model quirks (string numbers, invalid don_vi, null courses)."""
    if not isinstance(raw_dict, dict):
        return {}
    stu = raw_dict.get("student_info")
    if isinstance(stu, dict):
        ny = stu.get("nam_tot_nghiep")
        if isinstance(ny, str):
            m = re.search(r"(19|20)\d{2}", ny)
            stu["nam_tot_nghiep"] = int(m.group(0)) if m else None
    courses = raw_dict.get("courses")
    if isinstance(courses, list):
        valid_units = {"TC", "DVHT", "HE_SO", "UNKNOWN"}
        cleaned_courses = []
        for c in courses:
            if not isinstance(c, dict) or not c.get("ten_mon"):
                continue
            unit = str(c.get("don_vi") or "TC").strip().upper()
            if unit not in valid_units:
                unit = "DVHT" if "DVHT" in unit or "ĐVHT" in unit else "TC"
            c["don_vi"] = unit
            for num_field in ("khoi_luong", "diem_lan_1", "diem_thi_lai", "diem_he_10", "diem_he_4"):
                v = c.get(num_field)
                if isinstance(v, str):
                    m = re.search(r"\d+(?:[.,]\d+)?", v)
                    c[num_field] = float(m.group(0).replace(",", ".")) if m else None
            if isinstance(c.get("stt"), str):
                m = re.search(r"\d+", c["stt"])
                c["stt"] = int(m.group(0)) if m else None
            cleaned_courses.append(c)
        raw_dict["courses"] = cleaned_courses
    return raw_dict


class LocalVLMProvider(BaseAIProvider):
    def __init__(self, config: AIConfig):
        self.config = config
        self.base_url = config.local_vlm_base_url.rstrip("/")
        self.ollama_root = (
            self.base_url[:-3] if self.base_url.endswith("/v1") else self.base_url
        )
        self.client = OpenAI(
            base_url=self.base_url,
            api_key=config.local_vlm_api_key or "ollama",
            timeout=300.0,
        )

    def _try_ollama_native_chat(
        self, prompt: str, images_b64: Optional[list[str]] = None
    ) -> Optional[str]:
        """Call Ollama native /api/chat with assistant '{' prefill to bypass thinking loops."""
        url = f"{self.ollama_root}/api/chat"
        msg: dict = {"role": "user", "content": prompt}
        if images_b64:
            msg["images"] = images_b64
        payload = {
            "model": self.config.local_vlm_model,
            "messages": [
                msg,
                {"role": "assistant", "content": "{"},
            ],
            "stream": False,
            "think": False,
            "options": {
                "temperature": 0.0,
                "num_ctx": 16384,
                "num_predict": 6144,
                "repeat_penalty": 1.05,
            },
        }
        try:
            resp = requests.post(url, json=payload, timeout=300)
            if resp.status_code == 404:
                return None  # Not an Ollama server -> fall back to OpenAI SDK
            resp.raise_for_status()
            data = resp.json()
            content = data.get("message", {}).get("content", "")
            if not content:
                return ""
            return content if content.lstrip().startswith("{") else "{" + content
        except requests.exceptions.ConnectionError:
            raise
        except requests.exceptions.HTTPError:
            return None

    def extract_transcript_page(
        self,
        original_image_bytes: bytes,
        cleaned_image_bytes: Optional[bytes] = None,
        page_num: int = 1,
        use_dual_image: bool = False,
    ) -> TranscriptData:
        img_bytes = _downscale_for_local_vlm(cleaned_image_bytes or original_image_bytes)
        b64 = base64.b64encode(img_bytes).decode("utf-8")

        prompt = (
            f"{TRANSCRIPT_EXTRACTION_PROMPT}\n"
            f"(Trang số {page_num}.)\n"
            f"{COMPACT_TRANSCRIPT_TEMPLATE}"
        )

        raw = self._try_ollama_native_chat(prompt, images_b64=[b64])
        if raw is None:
            resp = self.client.chat.completions.create(
                model=self.config.local_vlm_model,
                temperature=0.0,
                response_format={"type": "json_object"},
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {
                                "type": "image_url",
                                "image_url": {"url": f"data:image/jpeg;base64,{b64}"},
                            },
                        ],
                    }
                ],
            )
            raw = resp.choices[0].message.content or "{}"

        parsed_dict = _parse_json_resilient(raw)
        data = TranscriptData.model_validate(_sanitize_transcript_dict(parsed_dict))
        for c in data.courses:
            c.trang = page_num
        return data

    def evaluate_academic_matches(
        self,
        curriculum_courses: list[CurriculumCourse],
        transcript_courses: list[TranscriptCourse],
    ) -> list[LLMMatchCandidate]:
        if not curriculum_courses or not transcript_courses:
            return []

        prompt = (
            f"{build_academic_matching_prompt(curriculum_courses, transcript_courses)}\n"
            f"{COMPACT_MATCH_TEMPLATE}"
        )

        raw = self._try_ollama_native_chat(prompt)
        if raw is None:
            resp = self.client.chat.completions.create(
                model=self.config.local_vlm_model,
                temperature=0.0,
                response_format={"type": "json_object"},
                messages=[{"role": "user", "content": prompt}],
            )
            raw = resp.choices[0].message.content or "{}"

        parsed = LLMMatchBatchResponse.model_validate(_parse_json_resilient(raw))
        return parsed.matches

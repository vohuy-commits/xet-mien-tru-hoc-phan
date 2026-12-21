"""Google Gemini Cloud AI provider using google-genai SDK with Structured Outputs."""
from __future__ import annotations

from typing import Optional

from google import genai
from google.genai import types

from core.ai_providers.base import (
    APIQuotaExceededError,
    BaseAIProvider,
    LLMMatchBatchResponse,
    LLMMatchCandidate,
    TRANSCRIPT_EXTRACTION_PROMPT,
    build_academic_matching_prompt,
    is_quota_error,
)
from core.config import AIConfig
from core.schemas import CurriculumCourse, TranscriptCourse, TranscriptData


class GeminiAIProvider(BaseAIProvider):
    def __init__(self, config: AIConfig):
        if not config.gemini_api_key:
            raise ValueError("Thiếu GEMINI_API_KEY để sử dụng chế độ Gemini Cloud.")
        self.config = config
        self.client = genai.Client(api_key=config.gemini_api_key)

    def extract_transcript_page(
        self,
        original_image_bytes: bytes,
        cleaned_image_bytes: Optional[bytes] = None,
        page_num: int = 1,
        use_dual_image: bool = False,
    ) -> TranscriptData:
        contents: list[object] = [
            f"{TRANSCRIPT_EXTRACTION_PROMPT}\n(Đây là trang số {page_num} của hồ sơ bảng điểm.)"
        ]

        if use_dual_image and cleaned_image_bytes is not None:
            contents.append("Ảnh 1 (Ảnh gốc):")
            contents.append(
                types.Part.from_bytes(data=original_image_bytes, mime_type="image/jpeg")
            )
            contents.append("Ảnh 2 (Ảnh đã lọc dấu mộc đỏ & cân bằng sáng):")
            contents.append(
                types.Part.from_bytes(data=cleaned_image_bytes, mime_type="image/jpeg")
            )
        else:
            img_to_send = cleaned_image_bytes or original_image_bytes
            contents.append(
                types.Part.from_bytes(data=img_to_send, mime_type="image/jpeg")
            )

        try:
            response = self.client.models.generate_content(
                model=self.config.gemini_model,
                contents=contents,
                config=types.GenerateContentConfig(
                    temperature=0.0,
                    response_mime_type="application/json",
                    response_schema=TranscriptData,
                ),
            )
        except Exception as exc:
            if is_quota_error(exc):
                raise APIQuotaExceededError(
                    "Hệ thống đã đạt giới hạn lượt xử lý API trong thời điểm hiện tại."
                ) from exc
            raise

        if response.parsed is not None:
            data = (
                response.parsed
                if isinstance(response.parsed, TranscriptData)
                else TranscriptData.model_validate(response.parsed)
            )
        else:
            raw_txt = (response.text or "").strip()
            if not raw_txt:
                raise RuntimeError("Gemini trả về nội dung rỗng (có thể bị chặn bộ lọc an toàn hoặc lỗi model).")
            data = TranscriptData.model_validate_json(raw_txt)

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

        prompt = build_academic_matching_prompt(curriculum_courses, transcript_courses)
        try:
            response = self.client.models.generate_content(
                model=self.config.gemini_model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    temperature=0.0,
                    response_mime_type="application/json",
                    response_schema=LLMMatchBatchResponse,
                ),
            )
        except Exception as exc:
            if is_quota_error(exc):
                raise APIQuotaExceededError(
                    "Hệ thống đã đạt giới hạn lượt xử lý API trong thời điểm hiện tại."
                ) from exc
            raise

        if response.parsed is not None:
            parsed = (
                response.parsed
                if isinstance(response.parsed, LLMMatchBatchResponse)
                else LLMMatchBatchResponse.model_validate(response.parsed)
            )
        else:
            parsed = LLMMatchBatchResponse.model_validate_json(response.text)

        return parsed.matches

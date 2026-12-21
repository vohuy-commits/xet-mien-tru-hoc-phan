"""Abstract interface and shared prompts for Vision + Academic Reasoning providers."""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Optional

from pydantic import BaseModel, Field

from core.schemas import CurriculumCourse, TranscriptCourse, TranscriptData


class APIQuotaExceededError(RuntimeError):
    """Raised when the upstream AI API reaches its rate limit or daily quota."""


def is_quota_error(exc: Exception) -> bool:
    """Detect HTTP 429 / RESOURCE_EXHAUSTED / quota & rate limit errors across providers."""
    msg = str(exc).lower()
    keywords = (
        "429",
        "resource_exhausted",
        "quota",
        "rate limit",
        "rate_limit",
        "too many requests",
        "limit exceeded",
        "exhausted",
    )
    return any(k in msg for k in keywords)


TRANSCRIPT_EXTRACTION_PROMPT = """Bạn là chuyên gia thị giác máy tính và kiểm định hồ sơ học vụ đại học tại Việt Nam.
Hãy đọc toàn bộ ảnh chụp bảng điểm đính kèm và trích xuất ĐẦY ĐỦ, CHÍNH XÁC mọi thông tin sang JSON theo đúng schema yêu cầu.

QUY TẮC BẮT BUỘC:
1. Bố cục bảng đa dạng:
   - Nếu bảng chia 2 cột song song (trái và phải), phải đọc HẾT cả hai bên theo đúng STT, không bỏ sót bất kỳ dòng nào.
   - Nếu ảnh có nhiều phần bảng (VD: Phần I Trung cấp, Phần II Bổ sung kiến thức, Phần III Liên thông), ghi rõ tên phần vào trường `phan` và đọc hết tất cả các phần.
2. Khối lượng học tập (`khoi_luong` và `don_vi`):
   - Xác định đúng cột đơn vị là `TC` (Tín chỉ), `DVHT` (Đơn vị học trình), hay `HE_SO` (Hệ số môn học/mô-đun).
3. Điểm số:
   - Nếu bảng có cột "Lần 1" và "Thi lại" (hoặc L1, L2, kể cả ghi kèm chữ như `4 (Bốn)`, `6 (Sáu)`): điền cả `diem_lan_1`, `diem_thi_lai` và đặt `diem_he_10` là điểm cuối cùng/cao nhất.
   - Nếu môn ghi điểm `M` (Miễn học phần ở trường cũ): đặt `la_mon_mien = true`, `diem_chu = "M"`, giữ `diem_he_10 = null`.
   - Nếu môn có dấu `(*)` (như Giáo dục quốc phòng, Giáo dục thể chất không tính GPA): đặt `khong_tinh_gpa = true`.
4. Xử lý dấu mộc công chứng đè:
   - Nếu có 2 ảnh (1 ảnh gốc + 1 ảnh đã lọc dấu đỏ), hãy đối chiếu cả 2 để đọc chính xác dòng bị dấu đè.
   - Nếu một dòng vẫn bị che khuất khó chắc chắn 100%, vẫn ghi giá trị dự đoán tốt nhất và ghi chú cụ thể vào `canh_bao_nhieu`.
5. KHÔNG bịa thêm môn học, KHÔNG bỏ qua dòng nào dù là môn Giáo dục thể chất, Giáo dục quốc phòng, Cầu lông, Khóa luận, Thực tập.
"""


class LLMMatchCandidate(BaseModel):
    curriculum_course_name: str = Field(..., description="Tên chính xác của môn trong CTĐT đích")
    matched_transcript_indices: list[int] = Field(
        default_factory=list,
        description="Danh sách chỉ số (index 0-based) của các môn trong bảng điểm tương đương (hỗ trợ 1-1 hoặc N-1, rỗng nếu không có môn phù hợp)",
    )
    confidence: float = Field(..., ge=0.0, le=1.0, description="Độ tin cậy tương đương học thuật (0.0 đến 1.0)")
    reason: str = Field(..., description="Giải trình ngắn gọn bằng tiếng Việt lý do tương đương hoặc không tương đương")


class LLMMatchBatchResponse(BaseModel):
    matches: list[LLMMatchCandidate] = Field(default_factory=list)


def build_academic_matching_prompt(
    curriculum_courses: list[CurriculumCourse],
    transcript_courses: list[TranscriptCourse],
) -> str:
    cur_lines = [
        f"- {c.ten_hoc_phan} ({c.so_tin_chi if c.so_tin_chi is not None else '?'} TC, {c.hoc_ki})"
        for c in curriculum_courses
    ]
    tr_lines = []
    for idx, tc in enumerate(transcript_courses):
        score_str = (
            "Miễn (M)"
            if tc.la_mon_mien
            else (
                f"{tc.diem_he_10}"
                if tc.diem_he_10 is not None
                else (tc.diem_chu or "?")
            )
        )
        tr_lines.append(
            f"[{idx}] {tc.ten_mon} | {tc.khoi_luong} {tc.don_vi} | Điểm: {score_str}"
        )

    return f"""Bạn là thành viên Hội đồng chuyên môn xét miễn trừ học phần đại học tại Việt Nam.
Nhiệm vụ: Với mỗi học phần trong **Chương trình đào tạo đích**, hãy tìm môn học tương đương (nếu có) trong **Bảng điểm cũ của sinh viên**.

NGUYÊN TẮC HỌC THUẬT NGHIÊM NGẶT:
1. Chỉ ghép khi nội dung chuyên môn THỰC SỰ tương đương (cùng khối kiến thức và mục tiêu học phần):
   - Ví dụ HỢP LỆ: "CNXHKH" ↔ "Chủ nghĩa xã hội khoa học"; "Tin học" / "Tin học ứng dụng" ↔ "Tin học đại cương"; "Cầu lông 1" ↔ "Giáo dục thể chất 1"; "Phương pháp luận nghiên cứu khoa học" ↔ "Phương pháp nghiên cứu khoa học"; gộp nhiều môn nhỏ (N-1) như "Giáo dục quốc phòng HP1..HP4" → "Giáo dục quốc phòng".
   - Ví dụ KHÔNG HỢP LỆ (tuyệt đối không ghép nhầm): "Ngữ âm tiếng Việt" KHÔNG tương đương "Ngữ âm và âm vị học" (của ngành Ngôn ngữ Anh); "Ngữ pháp" (Tiếng Việt) KHÔNG tương đương "Ngữ pháp & Viết" (Tiếng Anh); "Khởi nghiệp trong ngành dược" KHÔNG tự động thay thế "Khởi nghiệp với dịch vụ ngôn ngữ" (chỉ ghép mức confidence <= 0.55 để Hội đồng xem xét nếu liên quan một phần); không ghép môn chuyên ngành kỹ thuật/y dược sang môn chuyên ngành ngôn ngữ.
2. Nếu không có môn nào phù hợp, trả về `matched_transcript_indices = []` và `confidence = 0.0`.
3. Giải trình `reason` ngắn gọn (1-2 câu tiếng Việt), nêu rõ tên môn đã ghép và căn cứ chuyên môn.

=== DANH SÁCH HỌC PHẦN TRONG CTĐT ĐÍCH CẦN XÉT ===
{chr(10).join(cur_lines)}

=== DANH SÁCH MÔN HỌC TRONG BẢNG ĐIỂM SINH VIÊN ===
{chr(10).join(tr_lines)}
"""


class BaseAIProvider(ABC):
    @abstractmethod
    def extract_transcript_page(
        self,
        original_image_bytes: bytes,
        cleaned_image_bytes: Optional[bytes] = None,
        page_num: int = 1,
        use_dual_image: bool = False,
    ) -> TranscriptData:
        """Extract structured transcript data from a single transcript page image."""

    @abstractmethod
    def evaluate_academic_matches(
        self,
        curriculum_courses: list[CurriculumCourse],
        transcript_courses: list[TranscriptCourse],
    ) -> list[LLMMatchCandidate]:
        """Use LLM academic reasoning to match unmatched curriculum courses against transcript."""

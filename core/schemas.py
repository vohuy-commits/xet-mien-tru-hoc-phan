"""Pydantic data models for transcripts, curricula, rules, and exemption decisions."""
from __future__ import annotations

from typing import Literal, Optional
from pydantic import BaseModel, Field

CreditUnit = Literal["TC", "DVHT", "HE_SO", "UNKNOWN"]
ExemptionStatus = Literal["EXEMPT", "REVIEW", "NOT_EXEMPT"]
MatchTier = Literal["DICTIONARY", "FUZZY", "LLM", "MANUAL", "NONE"]


class StudentInfo(BaseModel):
    ho_ten: Optional[str] = Field(default=None, description="Họ và tên sinh viên")
    ngay_sinh: Optional[str] = Field(default=None, description="Ngày tháng năm sinh")
    ma_sv: Optional[str] = Field(default=None, description="Mã số sinh viên")
    truong_cap_bang: Optional[str] = Field(default=None, description="Tên trường cấp bảng điểm")
    nganh_dao_tao: Optional[str] = Field(default=None, description="Ngành đào tạo cũ")
    trinh_do: Optional[str] = Field(default=None, description="Trình độ (Trung cấp / Cao đẳng / Đại học)")
    hinh_thuc_dao_tao: Optional[str] = Field(default=None, description="Chính quy / Vừa làm vừa học / Liên thông")
    nam_tot_nghiep: Optional[int] = Field(default=None, description="Năm tốt nghiệp (số nguyên, VD: 2025)")
    so_hieu_van_bang: Optional[str] = Field(default=None, description="Số hiệu văn bằng")


class TranscriptCourse(BaseModel):
    stt: Optional[int] = Field(default=None, description="Số thứ tự môn học trên bảng điểm")
    ma_mon: Optional[str] = Field(default=None, description="Mã môn học nếu có")
    ten_mon: str = Field(..., description="Tên môn học/học phần gốc trên bảng điểm")
    khoi_luong: Optional[float] = Field(default=None, description="Số tín chỉ / ĐVHT / hệ số")
    don_vi: CreditUnit = Field(default="TC", description="Đơn vị khối lượng: TC, DVHT, HE_SO, UNKNOWN")
    diem_lan_1: Optional[float] = Field(default=None, description="Điểm thi lần 1 (nếu bảng tách L1/L2)")
    diem_thi_lai: Optional[float] = Field(default=None, description="Điểm thi lại / L2 (nếu có)")
    diem_he_10: Optional[float] = Field(default=None, description="Điểm tổng kết thang 10")
    diem_he_4: Optional[float] = Field(default=None, description="Điểm thang 4")
    diem_chu: Optional[str] = Field(default=None, description="Điểm chữ (A, B+, C, D+, M...)")
    la_mon_mien: bool = Field(default=False, description="True nếu môn ghi điểm M (đã miễn ở trường cũ)")
    khong_tinh_gpa: bool = Field(default=False, description="True nếu đánh dấu (*) không tính GPA")
    trang: int = Field(default=1, description="Số thứ tự trang ảnh nguồn")
    phan: Optional[str] = Field(default=None, description="Tên phần bảng điểm (nếu có nhiều phần I, II, III)")
    canh_bao_nhieu: Optional[str] = Field(default=None, description="Cảnh báo nếu bị dấu đỏ/mờ che khuất")


class TranscriptData(BaseModel):
    student_info: StudentInfo = Field(default_factory=StudentInfo)
    courses: list[TranscriptCourse] = Field(default_factory=list)
    reported_total_credits: Optional[float] = Field(default=None, description="Tổng tín chỉ ghi cuối bảng điểm")
    reported_gpa_10: Optional[float] = Field(default=None, description="Điểm trung bình thang 10")
    reported_gpa_4: Optional[float] = Field(default=None, description="Điểm trung bình thang 4")
    xep_loai: Optional[str] = Field(default=None, description="Xếp loại tốt nghiệp")
    validation_warnings: list[str] = Field(default_factory=list)


class CurriculumCourse(BaseModel):
    hoc_ki: str = Field(..., description="Học kì (VD: Học kì 1)")
    stt: Optional[str] = Field(default=None, description="Số thứ tự trong học kì")
    ten_hoc_phan: str = Field(..., description="Tên học phần trong CTĐT")
    so_tin_chi: Optional[float] = Field(default=None, description="Số tín chỉ yêu cầu")
    khong_tinh_gpa: bool = Field(default=False, description="Môn điều kiện (*) như GDQP, GDTC")
    la_tu_chon: bool = Field(default=False, description="Môn thuộc nhóm tự chọn (in nghiêng / gộp STT)")
    nhom_tu_chon: Optional[str] = Field(default=None, description="Mã nhóm tự chọn nếu có")
    la_khoa_luan_hoac_thay_the: bool = Field(default=False, description="Khóa luận TN hoặc môn thay thế")
    ghi_chu: Optional[str] = Field(default=None)


class CurriculumProgram(BaseModel):
    id: str = Field(..., description="Mã định danh duy nhất của CTĐT")
    truong: str = Field(default="", description="Tên trường")
    ten_nganh: str = Field(..., description="Tên ngành (VD: Ngôn ngữ Anh)")
    he_dao_tao: str = Field(..., description="Hệ đào tạo (VD: Văn bằng 1, Văn bằng 2, Liên thông)")
    tong_tin_chi: Optional[float] = Field(default=None, description="Tổng số tín chỉ toàn khóa")
    courses: list[CurriculumCourse] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class ExemptionRules(BaseModel):
    min_score_10: float = Field(default=5.0, ge=0.0, le=10.0)
    min_score_4: float = Field(default=1.5, ge=0.0, le=4.0)
    dvht_per_tc: float = Field(default=1.5, gt=0.5, le=3.0)
    credit_tolerance: float = Field(default=0.0, ge=0.0, le=3.0)
    allow_previously_exempted_m: bool = Field(default=True)
    max_graduation_age_years: Optional[int] = Field(default=10, ge=1, le=50)
    max_exemption_percent: float = Field(default=50.0, ge=0.0, le=100.0)
    use_llm_reasoning: bool = Field(default=True)
    fuzzy_auto_threshold: int = Field(default=90, ge=60, le=100)
    fuzzy_review_threshold: int = Field(default=82, ge=40, le=95)


class ExemptionDecision(BaseModel):
    curriculum_course: CurriculumCourse
    matched_transcript_courses: list[TranscriptCourse] = Field(default_factory=list)
    converted_credits: float = Field(default=0.0)
    effective_score_10: Optional[float] = Field(default=None)
    match_tier: MatchTier = Field(default="NONE")
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    status: ExemptionStatus = Field(default="NOT_EXEMPT")
    reason: str = Field(default="")
    flags: list[str] = Field(default_factory=list)


class ExemptionReport(BaseModel):
    student_info: StudentInfo
    program: CurriculumProgram
    rules: ExemptionRules
    decisions: list[ExemptionDecision] = Field(default_factory=list)
    total_exempt_credits: float = Field(default=0.0)
    total_review_credits: float = Field(default=0.0)
    total_remaining_credits: float = Field(default=0.0)
    exemption_percent: float = Field(default=0.0)
    global_warnings: list[str] = Field(default_factory=list)

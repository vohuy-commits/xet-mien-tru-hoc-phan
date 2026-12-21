"""3-Tier Course Matching & Configurable Exemption Rule Engine."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from rapidfuzz import fuzz

from core.ai_providers import get_ai_provider
from core.ai_providers.base import APIQuotaExceededError, is_quota_error
from core.config import AIConfig
from core.matcher.dictionary import SynonymDictionary
from core.matcher.normalizer import (
    convert_credits,
    normalize_course_name,
    resolve_effective_score_10,
)
from core.schemas import (
    CurriculumCourse,
    CurriculumProgram,
    ExemptionDecision,
    ExemptionReport,
    ExemptionRules,
    MatchTier,
    TranscriptCourse,
    TranscriptData,
)

# Guardrail pairs that share similar words in Vietnamese but are distinct domains
_DOMAIN_CONFLICT_PAIRS = [
    ("tieng viet", "tieng anh"),
    ("tieng viet", "am vi hoc"),
    ("tieng viet", "ngu phap & viet"),
    ("duoc", "ngon ngu"),
    ("duoc", "cu phap"),
    ("duoc", "van chuong"),
    ("dat dai", "ngon ngu"),
    ("o to", "ngon ngu"),
    ("phap luat", "van chuong"),
    ("phap luat", "cu phap"),
]


def _has_domain_conflict(cur_norm: str, tr_norm: str) -> bool:
    for a, b in _DOMAIN_CONFLICT_PAIRS:
        if (a in tr_norm and b in cur_norm) or (b in tr_norm and a in cur_norm):
            return True
    # Prevent generic "ngu phap" (Vietnamese) from fuzzy-matching "ngu phap & viet" (English)
    if cur_norm == "ngu phap & viet" and tr_norm == "ngu phap":
        return True
    # Require meaningful shared words for fuzzy match so unrelated phrases (e.g. "dan luan van chuong" vs "phap luat dai cuong") never match
    cur_words = {w for w in cur_norm.split() if len(w) >= 2}
    tr_words = {w for w in tr_norm.split() if len(w) >= 2}
    if cur_words and tr_words:
        overlap = len(cur_words & tr_words) / float(min(len(cur_words), len(tr_words)))
        if overlap < 0.5:
            return True
    return False


def _evaluate_rules_for_match(
    cur_course: CurriculumCourse,
    matched_courses: list[TranscriptCourse],
    match_tier: MatchTier,
    confidence: float,
    base_reason: str,
    rules: ExemptionRules,
    student_grad_year: Optional[int],
) -> ExemptionDecision:
    """Apply configurable academic exemption rules to a matched course pair (1-1 or N-1)."""
    if not matched_courses:
        return ExemptionDecision(
            curriculum_course=cur_course,
            matched_transcript_courses=[],
            converted_credits=0.0,
            effective_score_10=None,
            match_tier="NONE",
            confidence=0.0,
            status="NOT_EXEMPT",
            reason=base_reason or "Chưa tìm thấy học phần tương đương trong bảng điểm.",
            flags=[],
        )

    flags: list[str] = []
    total_converted_tc = 0.0
    scores_10: list[float] = []
    has_m_course = False
    has_he_so = False
    has_noise = False

    for tc in matched_courses:
        conv_tc, unit_warn = convert_credits(tc, rules)
        total_converted_tc += conv_tc
        if unit_warn:
            flags.append(unit_warn)
        if tc.don_vi == "HE_SO":
            has_he_so = True
        if tc.la_mon_mien:
            has_m_course = True
        if tc.canh_bao_nhieu:
            has_noise = True
            flags.append(f"Môn '{tc.ten_mon}' có cảnh báo nhiễu ảnh: {tc.canh_bao_nhieu}")
        s10 = resolve_effective_score_10(tc)
        if s10 is not None:
            scores_10.append(s10)

    total_converted_tc = round(total_converted_tc, 2)
    effective_score_10 = round(sum(scores_10) / len(scores_10), 2) if scores_10 else None

    # Check graduation age warning
    if rules.max_graduation_age_years and student_grad_year:
        current_year = datetime.now().year
        age = current_year - student_grad_year
        if age > rules.max_graduation_age_years:
            flags.append(
                f"Bảng điểm tốt nghiệp năm {student_grad_year} (cách nay {age} năm > ngưỡng {rules.max_graduation_age_years} năm)."
            )

    # Check thesis / graduation internship (usually not auto-exempted)
    if cur_course.la_khoa_luan_hoac_thay_the or "thực tập tốt nghiệp" in cur_course.ten_hoc_phan.lower():
        flags.append("Học phần tốt nghiệp/thực tập — cần Hội đồng xét duyệt riêng.")

    # Rule 1: Score threshold
    score_ok = True
    score_fail_reason = ""
    if has_m_course:
        if rules.allow_previously_exempted_m:
            flags.append("Môn ghi điểm 'M' (đã miễn ở trường cũ — quy chế cho phép miễn tiếp).")
        else:
            flags.append("Môn ghi điểm 'M' (đã miễn ở trường cũ) — cần kiểm tra bảng điểm gốc.")
    elif effective_score_10 is not None:
        if effective_score_10 < rules.min_score_10:
            score_ok = False
            score_fail_reason = (
                f"Điểm {effective_score_10:g} < ngưỡng tối thiểu {rules.min_score_10:g}."
            )
    else:
        # Check 4-point scale if 10-point unavailable
        s4_list = [tc.diem_he_4 for tc in matched_courses if tc.diem_he_4 is not None]
        if s4_list:
            avg4 = sum(s4_list) / len(s4_list)
            if avg4 < rules.min_score_4:
                score_ok = False
                score_fail_reason = f"Điểm hệ 4 ({avg4:.2f}) < ngưỡng {rules.min_score_4:g}."
        else:
            flags.append("Không có điểm số rõ ràng — cần kiểm tra lại ảnh bảng điểm.")

    # Rule 2: Credit sufficiency (skip strict check if target course has no credit number, e.g., GDQP)
    target_tc = cur_course.so_tin_chi
    credit_ok = True
    credit_shortfall = False
    if target_tc is not None and target_tc > 0:
        min_required = max(0.0, target_tc - rules.credit_tolerance)
        if total_converted_tc < min_required:
            credit_ok = False
            credit_shortfall = True
            flags.append(
                f"Khối lượng sau quy đổi ({total_converted_tc:g} TC) < yêu cầu ({target_tc:g} TC)."
            )

    # Final Status Decision (EXEMPT / REVIEW / NOT_EXEMPT)
    # Nếu khớp giống (DICTIONARY hoặc confidence >= 0.95) và đạt điều kiện -> tự động MIỄN luôn, không bắt chờ duyệt
    is_exact_same = match_tier == "DICTIONARY" or confidence >= 0.95

    if not score_ok:
        status = "NOT_EXEMPT"
        reason = f"{base_reason} Không đạt điều kiện điểm: {score_fail_reason}"
    elif credit_shortfall:
        if target_tc is not None and (target_tc - total_converted_tc) <= 1.0:
            status = "REVIEW"
            reason = f"{base_reason} Thiếu nhẹ tín chỉ ({total_converted_tc:g}/{target_tc:g} TC) — đề xuất xem xét."
        else:
            status = "NOT_EXEMPT"
            reason = f"{base_reason} Không đủ số tín chỉ yêu cầu ({total_converted_tc:g}/{target_tc:g} TC)."
    elif cur_course.la_khoa_luan_hoac_thay_the or "thực tập tốt nghiệp" in cur_course.ten_hoc_phan.lower():
        status = "REVIEW"
        reason = f"{base_reason} Học phần tốt nghiệp/thực tập cần Hội đồng xác nhận."
    elif (has_m_course and not rules.allow_previously_exempted_m) or has_he_so or (not is_exact_same and confidence < 0.85):
        status = "REVIEW"
        reason = f"{base_reason} Cần chuyên viên xác nhận thêm."
    else:
        status = "EXEMPT"
        reason = f"{base_reason} Đạt điều kiện miễn trừ."

    return ExemptionDecision(
        curriculum_course=cur_course,
        matched_transcript_courses=matched_courses,
        converted_credits=total_converted_tc,
        effective_score_10=effective_score_10,
        match_tier=match_tier,
        confidence=round(confidence, 2),
        status=status,
        reason=reason,
        flags=flags,
    )


def evaluate_exemptions(
    transcript: TranscriptData,
    program: CurriculumProgram,
    rules: ExemptionRules,
    dictionary: Optional[SynonymDictionary] = None,
    ai_config: Optional[AIConfig] = None,
) -> ExemptionReport:
    """Run 3-Tier Matching (Dictionary -> Fuzzy -> Optional LLM) + Rule Engine."""
    syn_dict = dictionary or SynonymDictionary()
    tr_courses = transcript.courses
    tr_norms = [normalize_course_name(tc.ten_mon) for tc in tr_courses]

    decisions: list[Optional[ExemptionDecision]] = [None] * len(program.courses)
    unmatched_indices: list[int] = []

    # === TIER 1 & TIER 2: Exact / Dictionary / N-to-1 Group / Fuzzy ===
    for idx, cur_course in enumerate(program.courses):
        cur_norm = normalize_course_name(cur_course.ten_hoc_phan)
        synonyms = syn_dict.get_synonyms(cur_course.ten_hoc_phan)

        # 1A. Exact or Synonym Dictionary match (1-to-1)
        exact_hits = [
            tc for tc, tn in zip(tr_courses, tr_norms) if tn in synonyms
        ]
        if exact_hits:
            # Prefer highest credit/score if student took it in multiple sections
            best_hit = max(
                exact_hits,
                key=lambda c: (
                    c.khoi_luong or 0.0,
                    resolve_effective_score_10(c) or 0.0,
                ),
            )
            decisions[idx] = _evaluate_rules_for_match(
                cur_course=cur_course,
                matched_courses=[best_hit],
                match_tier="DICTIONARY",
                confidence=1.0,
                base_reason=f"Khớp chuẩn/từ điển với '{best_hit.ten_mon}'.",
                rules=rules,
                student_grad_year=transcript.student_info.nam_tot_nghiep,
            )
            continue

        # 1B. N-to-1 Group match (e.g. GDQP HP1..HP4 -> Giáo dục quốc phòng)
        group_prefixes = syn_dict.get_group_prefixes(cur_course.ten_hoc_phan)
        if group_prefixes:
            group_hits = [
                tc
                for tc, tn in zip(tr_courses, tr_norms)
                if any(tn.startswith(pref) or pref in tn for pref in group_prefixes)
            ]
            if group_hits:
                names = ", ".join(c.ten_mon for c in group_hits)
                decisions[idx] = _evaluate_rules_for_match(
                    cur_course=cur_course,
                    matched_courses=group_hits,
                    match_tier="DICTIONARY",
                    confidence=0.95,
                    base_reason=f"Gộp {len(group_hits)} học phần tương đương ({names}).",
                    rules=rules,
                    student_grad_year=transcript.student_info.nam_tot_nghiep,
                )
                continue

        # 2. Fuzzy similarity with domain conflict guardrail
        best_fuzzy_score = 0
        best_fuzzy_course: Optional[TranscriptCourse] = None
        for tc, tn in zip(tr_courses, tr_norms):
            if not tn or _has_domain_conflict(cur_norm, tn):
                continue
            score = max(
                fuzz.ratio(cur_norm, tn),
                fuzz.token_sort_ratio(cur_norm, tn),
            )
            if score > best_fuzzy_score:
                best_fuzzy_score = int(score)
                best_fuzzy_course = tc

        if best_fuzzy_course and best_fuzzy_score >= rules.fuzzy_auto_threshold:
            decisions[idx] = _evaluate_rules_for_match(
                cur_course=cur_course,
                matched_courses=[best_fuzzy_course],
                match_tier="FUZZY",
                confidence=best_fuzzy_score / 100.0,
                base_reason=f"Khớp tương đồng cao ({best_fuzzy_score}%) với '{best_fuzzy_course.ten_mon}'.",
                rules=rules,
                student_grad_year=transcript.student_info.nam_tot_nghiep,
            )
            continue

        unmatched_indices.append(idx)

    # === TIER 3: Optional LLM Academic Reasoning for remaining courses ===
    llm_error_warning: Optional[str] = None
    if unmatched_indices and rules.use_llm_reasoning and ai_config is not None:
        ready, _ = ai_config.is_ready()
        if ready:
            try:
                provider = get_ai_provider(ai_config)
                unmatched_courses = [program.courses[i] for i in unmatched_indices]
                llm_matches = provider.evaluate_academic_matches(
                    curriculum_courses=unmatched_courses,
                    transcript_courses=tr_courses,
                )
                by_name = {
                    normalize_course_name(m.curriculum_course_name): m for m in llm_matches
                }
                still_unmatched: list[int] = []
                for idx in unmatched_indices:
                    cur_course = program.courses[idx]
                    cand = by_name.get(normalize_course_name(cur_course.ten_hoc_phan))
                    if cand and cand.matched_transcript_indices and cand.confidence >= 0.55:
                        valid_hits = [
                            tr_courses[i]
                            for i in cand.matched_transcript_indices
                            if 0 <= i < len(tr_courses)
                        ]
                        if valid_hits:
                            decisions[idx] = _evaluate_rules_for_match(
                                cur_course=cur_course,
                                matched_courses=valid_hits,
                                match_tier="LLM",
                                confidence=cand.confidence,
                                base_reason=f"AI phân tích: {cand.reason}",
                                rules=rules,
                                student_grad_year=transcript.student_info.nam_tot_nghiep,
                            )
                            continue
                    still_unmatched.append(idx)
                unmatched_indices = still_unmatched
            except Exception as exc:
                if isinstance(exc, APIQuotaExceededError) or is_quota_error(exc):
                    llm_error_warning = (
                        "Hệ thống tạm thời đạt giới hạn đối chiếu nâng cao nên đã sử dụng kết quả so khớp tiêu chuẩn. Quý vị có thể kiểm tra bổ sung hoặc quay lại sau ít phút. Xin cảm ơn!"
                    )
                else:
                    llm_error_warning = (
                        "Hệ thống tạm thời sử dụng kết quả so khớp tiêu chuẩn. Vui lòng rà soát lại các môn trước khi xác nhận."
                    )

    # Fill any remaining unmatched courses (also check moderate fuzzy for review suggestion)
    for idx in unmatched_indices:
        cur_course = program.courses[idx]
        cur_norm = normalize_course_name(cur_course.ten_hoc_phan)
        best_score = 0
        best_tc: Optional[TranscriptCourse] = None
        for tc, tn in zip(tr_courses, tr_norms):
            if not tn or _has_domain_conflict(cur_norm, tn):
                continue
            sc = int(max(fuzz.ratio(cur_norm, tn), fuzz.token_sort_ratio(cur_norm, tn)))
            if sc > best_score:
                best_score = sc
                best_tc = tc

        if best_tc and best_score >= rules.fuzzy_review_threshold:
            decisions[idx] = _evaluate_rules_for_match(
                cur_course=cur_course,
                matched_courses=[best_tc],
                match_tier="FUZZY",
                confidence=min(0.75, best_score / 100.0),
                base_reason=f"Gợi ý gần giống ({best_score}%) với '{best_tc.ten_mon}'.",
                rules=rules,
                student_grad_year=transcript.student_info.nam_tot_nghiep,
            )
        else:
            decisions[idx] = _evaluate_rules_for_match(
                cur_course=cur_course,
                matched_courses=[],
                match_tier="NONE",
                confidence=0.0,
                base_reason="Không tìm thấy học phần tương đương trong bảng điểm.",
                rules=rules,
                student_grad_year=transcript.student_info.nam_tot_nghiep,
            )

    final_decisions = [d for d in decisions if d is not None]

    # Compute summary totals (include all credited courses including Giáo dục thể chất; deduplicate by normalized name)
    seen_exempt: set[str] = set()
    exempt_tc = 0.0
    for d in final_decisions:
        if d.status == "EXEMPT":
            key = normalize_course_name(d.curriculum_course.ten_hoc_phan)
            if key not in seen_exempt:
                seen_exempt.add(key)
                exempt_tc += d.curriculum_course.so_tin_chi or 0.0

    seen_review: set[str] = set()
    review_tc = 0.0
    for d in final_decisions:
        if d.status == "REVIEW":
            key = normalize_course_name(d.curriculum_course.ten_hoc_phan)
            if key not in seen_review and key not in seen_exempt:
                seen_review.add(key)
                review_tc += d.curriculum_course.so_tin_chi or 0.0

    total_program_tc = program.tong_tin_chi or sum(
        (c.so_tin_chi or 0.0) for c in program.courses
    )
    remaining_tc = round(max(0.0, total_program_tc - exempt_tc), 1)
    exemption_pct = (
        round((exempt_tc / total_program_tc) * 100.0, 1) if total_program_tc > 0 else 0.0
    )

    global_warnings: list[str] = []
    if llm_error_warning:
        global_warnings.append(llm_error_warning)
    if exemption_pct > rules.max_exemption_percent:
        global_warnings.append(
            f"Tổng số tín chỉ đề xuất miễn ({exempt_tc:g} TC = {exemption_pct}%) vượt ngưỡng tối đa {rules.max_exemption_percent:g}% toàn khóa."
        )

    return ExemptionReport(
        student_info=transcript.student_info,
        program=program,
        rules=rules,
        decisions=final_decisions,
        total_exempt_credits=round(exempt_tc, 1),
        total_review_credits=round(review_tc, 1),
        total_remaining_credits=remaining_tc,
        exemption_percent=exemption_pct,
        global_warnings=global_warnings,
    )

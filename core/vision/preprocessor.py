"""OpenCV-based document image preprocessing for Vietnamese academic transcripts.

Handles:
- EXIF orientation fix & optional manual rotation
- Shadow/illumination normalization (CLAHE in LAB color space)
- Red & blue notary stamp suppression (HSV color-space filtering while preserving black ink)
- Image quality diagnostics (blur score, stamp coverage ratio)
"""
from __future__ import annotations

import io
from dataclasses import dataclass
from typing import Optional

import cv2
import numpy as np
from PIL import Image, ImageOps


@dataclass
class PreprocessOptions:
    remove_red_stamps: bool = True
    remove_blue_stamps: bool = False
    enhance_contrast: bool = True
    deskew: bool = False
    rotation_degrees: int = 0  # 0, 90, 180, 270
    max_dimension: int = 2400  # Resize overly huge phone photos while keeping text crisp


@dataclass
class PreprocessResult:
    original_bytes: bytes
    cleaned_bytes: bytes
    width: int
    height: int
    blur_score: float
    red_stamp_ratio: float
    warnings: list[str]


def _encode_jpeg(bgr_img: np.ndarray, quality: int = 92) -> bytes:
    ok, buf = cv2.imencode(".jpg", bgr_img, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        raise ValueError("Không thể mã hóa ảnh JPEG.")
    return buf.tobytes()


def _resize_if_needed(bgr: np.ndarray, max_dim: int) -> np.ndarray:
    h, w = bgr.shape[:2]
    longest = max(h, w)
    if longest <= max_dim:
        return bgr
    scale = max_dim / float(longest)
    return cv2.resize(bgr, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)


def _rotate_exact(bgr: np.ndarray, degrees: int) -> np.ndarray:
    deg = degrees % 360
    if deg == 90:
        return cv2.rotate(bgr, cv2.ROTATE_90_CLOCKWISE)
    if deg == 180:
        return cv2.rotate(bgr, cv2.ROTATE_180)
    if deg == 270:
        return cv2.rotate(bgr, cv2.ROTATE_90_COUNTERCLOCKWISE)
    return bgr


def _deskew_small_angle(bgr: np.ndarray) -> np.ndarray:
    """Correct small skew angles (-12 to +12 degrees) using text line orientation."""
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    inv = cv2.bitwise_not(gray)
    thresh = cv2.threshold(inv, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)[1]
    coords = np.column_stack(np.where(thresh > 0))
    if len(coords) < 500:
        return bgr
    angle = cv2.minAreaRect(coords)[-1]
    if angle < -45:
        angle = -(90 + angle)
    else:
        angle = -angle
    if abs(angle) < 0.4 or abs(angle) > 12.0:
        return bgr
    h, w = bgr.shape[:2]
    mat = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), angle, 1.0)
    return cv2.warpAffine(
        bgr, mat, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE
    )


def _suppress_colored_stamps(
    bgr: np.ndarray,
    remove_red: bool = True,
    remove_blue: bool = False,
) -> tuple[np.ndarray, float]:
    """Suppress red/blue notary stamps while preserving dark printed text underneath.

    Returns (cleaned_bgr, red_stamp_ratio_percent).
    """
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)

    # Red hue wraps around 0 and 180 in OpenCV HSV
    red_mask1 = cv2.inRange(hsv, np.array([0, 48, 45]), np.array([13, 255, 255]))
    red_mask2 = cv2.inRange(hsv, np.array([162, 48, 45]), np.array([180, 255, 255]))
    red_mask = cv2.bitwise_or(red_mask1, red_mask2)

    red_ratio = float(np.count_nonzero(red_mask)) / float(red_mask.size) * 100.0

    target_mask = np.zeros_like(red_mask)
    if remove_red:
        target_mask = cv2.bitwise_or(target_mask, red_mask)

    if remove_blue:
        blue_mask = cv2.inRange(hsv, np.array([95, 60, 45]), np.array([135, 255, 255]))
        target_mask = cv2.bitwise_or(target_mask, blue_mask)

    if np.count_nonzero(target_mask) == 0:
        return bgr.copy(), red_ratio

    # Preserve dark black printed ink that overlaps with stamps
    dark_ink_mask = (gray < 72).astype(np.uint8) * 255
    stamp_only_mask = cv2.bitwise_and(target_mask, cv2.bitwise_not(dark_ink_mask))

    # Estimate smooth local paper background using median/morphological closing
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15))
    bg_estimate = cv2.morphologyEx(bgr, cv2.MORPH_CLOSE, kernel)

    # Slightly dilate stamp mask by 1px to remove colored halo around stamp borders
    halo_kernel = np.ones((2, 2), np.uint8)
    stamp_only_mask = cv2.dilate(stamp_only_mask, halo_kernel, iterations=1)
    stamp_only_mask = cv2.bitwise_and(stamp_only_mask, cv2.bitwise_not(dark_ink_mask))

    cleaned = bgr.copy()
    cleaned[stamp_only_mask > 0] = bg_estimate[stamp_only_mask > 0]
    return cleaned, red_ratio


def _enhance_illumination_clahe(bgr: np.ndarray) -> np.ndarray:
    """Normalize uneven lighting / phone shadows using gentle CLAHE on LAB L-channel."""
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)
    l_ch, a_ch, b_ch = cv2.split(lab)
    clahe = cv2.createCLAHE(clipLimit=1.8, tileGridSize=(8, 8))
    l_eq = clahe.apply(l_ch)
    merged = cv2.merge((l_eq, a_ch, b_ch))
    return cv2.cvtColor(merged, cv2.COLOR_LAB2BGR)


def preprocess_transcript_image(
    image_bytes: bytes,
    options: Optional[PreprocessOptions] = None,
) -> PreprocessResult:
    """Run CV preprocessing pipeline on raw uploaded image bytes."""
    opts = options or PreprocessOptions()
    warnings: list[str] = []

    # 1. Decode via PIL to safely honor phone EXIF orientation
    pil_img = Image.open(io.BytesIO(image_bytes))
    pil_img = ImageOps.exif_transpose(pil_img).convert("RGB")
    bgr = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)

    # 2. Manual rotation if requested + safe resize
    if opts.rotation_degrees % 360 != 0:
        bgr = _rotate_exact(bgr, opts.rotation_degrees)
    bgr = _resize_if_needed(bgr, opts.max_dimension)

    if opts.deskew:
        bgr = _deskew_small_angle(bgr)

    original_normalized_bytes = _encode_jpeg(bgr, quality=92)

    # 3. Blur diagnostic (Laplacian variance on gray)
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    blur_score = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    if blur_score < 60.0:
        warnings.append(
            f"Ảnh có dấu hiệu bị mờ (độ nét={blur_score:.1f}). Nên kiểm tra kỹ các con số điểm và tín chỉ."
        )

    # 4. Color-space stamp suppression
    cleaned, red_ratio = _suppress_colored_stamps(
        bgr,
        remove_red=opts.remove_red_stamps,
        remove_blue=opts.remove_blue_stamps,
    )
    if red_ratio > 0.6:
        warnings.append(
            f"Phát hiện dấu mộc đỏ công chứng ({red_ratio:.2f}% diện tích ảnh) — đã tự động lọc lớp mực đỏ để tăng độ chính xác."
        )

    # 5. Illumination normalization
    if opts.enhance_contrast:
        cleaned = _enhance_illumination_clahe(cleaned)

    cleaned_bytes = _encode_jpeg(cleaned, quality=92)
    h, w = cleaned.shape[:2]

    return PreprocessResult(
        original_bytes=original_normalized_bytes,
        cleaned_bytes=cleaned_bytes,
        width=w,
        height=h,
        blur_score=blur_score,
        red_stamp_ratio=red_ratio,
        warnings=warnings,
    )

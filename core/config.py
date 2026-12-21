"""Application configuration loader supporting UI override -> st.secrets -> .env."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
SYNONYM_DICT_PATH = DATA_DIR / "synonym_dict.json"
CURRICULUM_STORE_PATH = DATA_DIR / "curricula.json"
PENDING_QUEUE_DIR = DATA_DIR / "pending_queue"
HISTORY_DB_PATH = DATA_DIR / "history.db"
HISTORY_IMAGES_DIR = DATA_DIR / "history_images"
DEFAULT_CURRICULUM_PDF_DIR = BASE_DIR / "chuong-trinh-dao-tao"

# Load local .env if present (safe no-op on Streamlit Cloud)
load_dotenv(BASE_DIR / ".env")


def _read_secret(key: str, default: str = "") -> str:
    """Read from Streamlit secrets if running in Streamlit, else fall back to env."""
    try:
        import streamlit as st

        if key in st.secrets:
            val = st.secrets[key]
            return str(val) if val is not None else default
    except Exception:
        pass
    return os.getenv(key, default)


@dataclass
class AIConfig:
    provider: str = "gemini"  # "gemini" | "local_vlm"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    local_vlm_base_url: str = "http://localhost:11434/v1"
    local_vlm_model: str = "qwen2.5vl:7b"
    local_vlm_api_key: str = "ollama"

    @classmethod
    def from_env(cls, overrides: Optional[dict[str, Any]] = None) -> "AIConfig":
        cfg = cls(
            provider=_read_secret("AI_PROVIDER", "gemini").strip().lower(),
            gemini_api_key=_read_secret("GEMINI_API_KEY", "").strip(),
            gemini_model=_read_secret("GEMINI_MODEL", "gemini-3.5-flash-lite").strip(),
            local_vlm_base_url=_read_secret(
                "LOCAL_VLM_BASE_URL", "http://localhost:11434/v1"
            ).strip(),
            local_vlm_model=_read_secret("LOCAL_VLM_MODEL", "qwen2.5vl:7b").strip(),
            local_vlm_api_key=_read_secret("LOCAL_VLM_API_KEY", "ollama").strip(),
        )
        if overrides:
            for k, v in overrides.items():
                if hasattr(cfg, k) and v is not None and str(v).strip() != "":
                    setattr(cfg, k, str(v).strip())
        return cfg

    def is_ready(self) -> tuple[bool, str]:
        if self.provider == "gemini":
            if not self.gemini_api_key or self.gemini_api_key == "your_gemini_api_key_here":
                return (
                    False,
                    "Chưa cấu hình GEMINI_API_KEY. Hãy nhập API Key ở thanh bên trái hoặc cấu hình trong Streamlit Secrets / file .env.",
                )
            return True, f"Gemini Cloud ({self.gemini_model})"
        if self.provider == "local_vlm":
            if not self.local_vlm_base_url or not self.local_vlm_model:
                return False, "Chưa cấu hình LOCAL_VLM_BASE_URL hoặc LOCAL_VLM_MODEL."
            try:
                import requests

                ping_url = self.local_vlm_base_url.rstrip("/") + "/models"
                resp = requests.get(ping_url, timeout=1.5)
                if resp.status_code >= 500:
                    return False, f"Máy chủ Local VLM tại {self.local_vlm_base_url} trả về lỗi {resp.status_code}."
            except Exception:
                return (
                    False,
                    f"Không kết nối được tới Local VLM ({self.local_vlm_base_url}). Hãy cài và bật Ollama (ollama pull {self.local_vlm_model}) hoặc chuyển sang chế độ Gemini Cloud API ở trên.",
                )
            return True, f"Local VLM ({self.local_vlm_model} @ {self.local_vlm_base_url})"
        return False, f"AI_PROVIDER không hợp lệ: {self.provider}"


@dataclass
class EmailConfig:
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    smtp_email: str = ""
    smtp_app_password: str = ""
    admin_notify_email: str = ""

    @classmethod
    def from_env(cls) -> "EmailConfig":
        smtp_email = _read_secret("SMTP_EMAIL", "").strip()
        admin_email = _read_secret("ADMIN_NOTIFY_EMAIL", "").strip() or smtp_email
        port_raw = _read_secret("SMTP_PORT", "587").strip()
        return cls(
            smtp_host=_read_secret("SMTP_HOST", "smtp.gmail.com").strip(),
            smtp_port=int(port_raw) if port_raw.isdigit() else 587,
            smtp_email=smtp_email,
            smtp_app_password=_read_secret("SMTP_APP_PASSWORD", "").replace(" ", "").strip(),
            admin_notify_email=admin_email,
        )

    def is_ready(self) -> bool:
        return bool(
            self.smtp_email
            and self.smtp_app_password
            and "your_" not in self.smtp_email
            and "your_" not in self.smtp_app_password
        )


def get_admin_password() -> str:
    """Read admin password from st.secrets / .env (defaults to 'admin123' if unset)."""
    return _read_secret("ADMIN_PASSWORD", "admin123").strip() or "admin123"


def get_app_base_url() -> str:
    """Base public URL of the deployed Streamlit app (used to build clickable student links in emails)."""
    return _read_secret("APP_BASE_URL", "").strip().rstrip("/")

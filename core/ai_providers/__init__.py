"""AI Provider adapters (Cloud Gemini & Offline/Local VLM)."""
from core.ai_providers.base import BaseAIProvider
from core.ai_providers.gemini_provider import GeminiAIProvider
from core.ai_providers.local_vlm_provider import LocalVLMProvider
from core.config import AIConfig


def get_ai_provider(config: AIConfig) -> BaseAIProvider:
    if config.provider == "gemini":
        return GeminiAIProvider(config)
    if config.provider == "local_vlm":
        return LocalVLMProvider(config)
    raise ValueError(f"Unsupported AI_PROVIDER: {config.provider}")


__all__ = ["BaseAIProvider", "GeminiAIProvider", "LocalVLMProvider", "get_ai_provider"]

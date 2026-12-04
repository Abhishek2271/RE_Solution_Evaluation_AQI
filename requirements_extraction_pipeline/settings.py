"""Non-secret run settings. API keys are resolved only when constructing a client."""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class ExtractionSettings:
    model: str = "qwen/qwen3.7-max"
    base_url: str = "https://openrouter.ai/api/v1"
    temperature: float = 0.0
    max_char_buffer: int = 12000
    max_output_tokens: int = 8192
    passes: int = 1
    workers: int = 1
    strength_guide: str = "source/requirement_strength.pptx"
    few_shot_profile: str = "config/few_shot_examples.json"
    few_shot_k: int = 2

    @classmethod
    def from_environment(cls, **overrides) -> "ExtractionSettings":
        values = {
            "model": os.getenv("OPENROUTER_MODEL", cls.model),
            "base_url": os.getenv("OPENROUTER_BASE_URL", cls.base_url),
        }
        values.update({key: value for key, value in overrides.items() if value is not None})
        result = cls(**values)
        if result.temperature != 0:
            raise ValueError("This baseline uses temperature=0.")
        if min(result.max_char_buffer, result.max_output_tokens, result.passes, result.workers, result.few_shot_k) < 1:
            raise ValueError("Buffer, token limit, passes and workers must be positive.")
        return result

    def public_dict(self) -> dict:
        return asdict(self)


"""OpenRouter client with JSON output and bounded requests. Keys are never serialized."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class FormalizationSettings:
    model: str = "qwen/qwen3.7-max"
    base_url: str = "https://openrouter.ai/api/v1"
    temperature: float = 0.0
    max_output_tokens: int = 8192
    batch_size: int = 8
    workers: int = 4
    repair_attempts: int = 2
    timeout_seconds: float = 150.0

    @classmethod
    def from_environment(cls, **overrides):
        values = {"model": os.getenv("OPENROUTER_MODEL", cls.model),
                  "base_url": os.getenv("OPENROUTER_BASE_URL", cls.base_url)}
        values.update({k: v for k, v in overrides.items() if v is not None})
        settings = cls(**values)
        if settings.temperature != 0:
            raise ValueError("This workflow uses temperature=0.")
        if min(settings.max_output_tokens, settings.batch_size, settings.workers, settings.timeout_seconds) <= 0:
            raise ValueError("Token limit, batch size, workers and timeout must be positive.")
        if settings.repair_attempts < 0:
            raise ValueError("Repair attempts cannot be negative.")
        return settings

    def semantic_dict(self):
        return {k: v for k, v in asdict(self).items() if k not in {"workers", "timeout_seconds"}}


class OpenRouterGenerator:
    def __init__(self, settings: FormalizationSettings):
        from openai import OpenAI

        key = os.getenv("OPENROUTER_API_KEY", "").strip()
        if not key:
            raise ValueError("Set OPENROUTER_API_KEY in the local .env or shell.")
        self.settings = settings
        self.client = OpenAI(api_key=key, base_url=settings.base_url,
                             timeout=settings.timeout_seconds, max_retries=2)

    def __call__(self, messages: list[dict]) -> dict:
        response = self.client.chat.completions.create(
            model=self.settings.model, temperature=self.settings.temperature,
            max_tokens=self.settings.max_output_tokens, response_format={"type": "json_object"},
            messages=messages,
        )
        if not response.choices or response.choices[0].finish_reason != "stop":
            raise ValueError("Provider response was incomplete or filtered.")
        content = response.choices[0].message.content
        if not isinstance(content, str):
            raise ValueError("Provider returned no JSON content.")
        result = json.loads(content)
        if not isinstance(result, dict) or not isinstance(result.get("requirements"), list):
            raise ValueError("Provider JSON must contain a requirements array.")
        usage = response.usage
        return {"requirements": result["requirements"], "usage": {
            name: getattr(usage, name, 0) or 0 for name in ("prompt_tokens", "completion_tokens", "total_tokens")},
            "response_model": response.model}

    def close(self):
        self.client.close()

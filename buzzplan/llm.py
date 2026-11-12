"""Thin LLM client layer.

Only an OpenAI implementation ships here. It also covers open-weight models served behind an
OpenAI-compatible API (Ollama, vLLM, Together, Groq, ...) via ``base_url``. Teammates using other
providers can either add a class with the same ``chat_json`` method, or run their own pipeline and
drop results into ``data/extractions/`` in the same JSONL format (see README).
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import Optional, Protocol

DEFAULT_MODEL = os.environ.get("BUZZPLAN_OPENAI_MODEL", "gpt-4.1-mini")


@dataclass
class Usage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    seconds: float = 0.0

    def add(self, other: "Usage") -> None:
        self.calls += other.calls
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.seconds += other.seconds

    def cost(self, price_in_per_m: Optional[float], price_out_per_m: Optional[float]) -> Optional[float]:
        if price_in_per_m is None or price_out_per_m is None:
            return None
        return self.input_tokens / 1e6 * price_in_per_m + self.output_tokens / 1e6 * price_out_per_m

    def as_dict(self) -> dict:
        return {"calls": self.calls, "input_tokens": self.input_tokens, "output_tokens": self.output_tokens, "seconds": round(self.seconds, 3)}


class LLMClient(Protocol):
    name: str
    usage: Usage

    def chat_json(self, messages: list[dict], schema: dict, schema_name: str) -> dict:
        """Send a conversation, return the parsed JSON object that conforms to ``schema``."""
        ...

    def chat_text(self, messages: list[dict]) -> str:
        ...


@dataclass
class OpenAIClient:
    model: str = DEFAULT_MODEL
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    temperature: float = 0.0
    max_retries: int = 3
    usage: Usage = field(default_factory=Usage)

    def __post_init__(self) -> None:
        from openai import OpenAI  # imported lazily so the rest of the package works without it

        kwargs = {"max_retries": self.max_retries}
        if self.base_url:
            kwargs["base_url"] = self.base_url
        key = self.api_key or os.environ.get("OPENAI_API_KEY")
        if key:
            kwargs["api_key"] = key
        elif self.base_url:
            kwargs["api_key"] = "not-needed"  # local OpenAI-compatible servers usually ignore it
        self._client = OpenAI(**kwargs)

    @property
    def name(self) -> str:
        return self.model

    def _call(self, messages: list[dict], **extra):
        start = time.perf_counter()
        resp = self._client.chat.completions.create(model=self.model, messages=messages, temperature=self.temperature, **extra)
        u = Usage(calls=1, seconds=time.perf_counter() - start)
        if resp.usage:
            u.input_tokens = resp.usage.prompt_tokens or 0
            u.output_tokens = resp.usage.completion_tokens or 0
        self.usage.add(u)
        return resp.choices[0].message

    def chat_json(self, messages: list[dict], schema: dict, schema_name: str) -> dict:
        msg = self._call(messages, response_format={
            "type": "json_schema",
            "json_schema": {"name": schema_name, "strict": True, "schema": schema},
        })
        if getattr(msg, "refusal", None):
            raise RuntimeError(f"{self.model} refused: {msg.refusal}")
        return json.loads(msg.content)

    def chat_text(self, messages: list[dict]) -> str:
        return (self._call(messages).content or "").strip()


def openai_available() -> bool:
    try:
        import openai  # noqa: F401
    except ImportError:
        return False
    return bool(os.environ.get("OPENAI_API_KEY"))

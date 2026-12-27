"""Model-agnostic LLM client interface with a Google GenAI implementation."""

from __future__ import annotations

import os
import re
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel

from tennis_analyst.config import Settings

T = TypeVar("T", bound=BaseModel)

_JSON_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL | re.IGNORECASE)


class LLMClient(Protocol):
    """Minimal provider-agnostic interface used by the LangGraph workflow."""

    provider: str
    model: str

    def generate_text(
        self,
        prompt: str,
        *,
        system_instruction: str | None = None,
        temperature: float | None = None,
    ) -> str: ...

    def generate_structured(
        self,
        prompt: str,
        schema: type[T],
        *,
        system_instruction: str | None = None,
        temperature: float | None = None,
    ) -> T: ...


def _extract_text(response: Any) -> str:
    """Extract non-thought text parts from candidates before falling back to `.text`."""
    candidates = getattr(response, "candidates", None) or []
    parts_text: list[str] = []
    for candidate in candidates:
        content = getattr(candidate, "content", None)
        parts = getattr(content, "parts", None) or []
        for part in parts:
            if getattr(part, "thought", False):
                continue
            part_text = getattr(part, "text", None)
            if part_text:
                parts_text.append(part_text)
    if parts_text:
        return "".join(parts_text)
    return getattr(response, "text", None) or ""


def _strip_json_fences(text: str) -> str:
    match = _JSON_FENCE_RE.match(text)
    return match.group(1) if match else text


class GeminiLLMClient:
    """Google GenAI SDK wrapper supporting plain text and Pydantic structured output."""

    provider = "gemini"

    def __init__(
        self,
        api_key: str | None = None,
        model: str = "gemini-helium",
        client: Any | None = None,
    ) -> None:
        self.model = model
        if client is not None:
            self._client = client
        else:
            from google import genai

            self._client = genai.Client(api_key=api_key) if api_key else genai.Client()

    def generate_text(
        self,
        prompt: str,
        *,
        system_instruction: str | None = None,
        temperature: float | None = None,
    ) -> str:
        from google.genai import types

        config = types.GenerateContentConfig(
            system_instruction=system_instruction,
            temperature=temperature,
        )
        response = self._client.models.generate_content(
            model=self.model,
            contents=prompt,
            config=config,
        )
        return _extract_text(response)

    def generate_structured(
        self,
        prompt: str,
        schema: type[T],
        *,
        system_instruction: str | None = None,
        temperature: float | None = None,
    ) -> T:
        from google.genai import types

        config = types.GenerateContentConfig(
            system_instruction=system_instruction,
            temperature=temperature,
            response_mime_type="application/json",
            response_schema=schema,
        )
        response = self._client.models.generate_content(
            model=self.model,
            contents=prompt,
            config=config,
        )
        parsed = getattr(response, "parsed", None)
        if isinstance(parsed, schema):
            return parsed
        raw_text = _strip_json_fences(_extract_text(response))
        return schema.model_validate_json(raw_text or "{}")


def create_llm_client(settings: Settings, *, model_override: str | None = None) -> LLMClient:
    """Instantiate an LLMClient based on `settings.llm_provider` and model env vars."""
    provider = settings.llm_provider.lower().strip()
    if provider == "gemini":
        api_key = (
            settings.gemini_api_key
            or os.environ.get("GEMINI_API_KEY")
            or os.environ.get("GOOGLE_API_KEY")
        )
        if not api_key:
            raise ValueError(
                "Missing Gemini API key. Set GEMINI_API_KEY (or GOOGLE_API_KEY) in .env or the environment."
            )
        model = model_override or settings.gemini_model
        return GeminiLLMClient(api_key=api_key, model=model)

    raise ValueError(
        f"Unsupported LLM_PROVIDER: {settings.llm_provider!r}. "
        "Supported providers: 'gemini'. Extend create_llm_client() in agent/llm.py to add more."
    )

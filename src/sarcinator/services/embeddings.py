"""Pluggable embedding providers (optional LiteLLM + zero-dep OpenAI-compatible)."""

from __future__ import annotations

import importlib.util
import json
import os
import urllib.error
import urllib.request
from typing import Any

from sarcinator.errors import SarcinatorError, ValidationError
from sarcinator.services.search import EmbeddingProvider


class LiteLLMEmbeddingProvider:
    """Provider-agnostic EmbeddingProvider using the optional `litellm` extra."""

    def __init__(
        self,
        *,
        model: str,
        api_key: str | None = None,
        base_url: str | None = None,
    ) -> None:
        self.model_name = model
        self.api_key = api_key
        self.base_url = base_url

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        try:
            import litellm
        except ImportError as exc:
            raise SarcinatorError(
                "litellm is required for provider 'litellm' "
                "(install with: uv sync --extra llm  or  pip install 'sarcinator[llm]')."
            ) from exc

        kwargs: dict[str, Any] = {"model": self.model_name, "input": texts}
        if self.api_key:
            kwargs["api_key"] = self.api_key
        if self.base_url:
            kwargs["api_base"] = self.base_url
        resp = litellm.embedding(**kwargs)
        data = resp.get("data", []) if isinstance(resp, dict) else getattr(resp, "data", [])
        return [list(item["embedding"]) for item in data]


class OpenAICompatibleEmbeddingProvider:
    """Zero-dependency HTTP EmbeddingProvider for `/v1/embeddings` endpoints."""

    def __init__(
        self,
        *,
        model: str,
        api_key: str = "",
        base_url: str = "https://api.openai.com/v1",
        timeout: float = 120.0,
    ) -> None:
        self.model_name = model
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        body = json.dumps({"model": self.model_name, "input": texts}).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(
            f"{self.base_url}/embeddings", data=body, headers=headers, method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            raise SarcinatorError(f"Embedding API HTTP {exc.code}: {err_body}") from exc
        except urllib.error.URLError as exc:
            raise SarcinatorError(f"Embedding API connection error: {exc.reason}") from exc
        return [list(item["embedding"]) for item in raw.get("data", [])]


def create_embedding_provider(
    provider: str = "auto",
    *,
    model: str,
    api_key: str | None = None,
    base_url: str | None = None,
) -> EmbeddingProvider:
    """Create an EmbeddingProvider (`auto`, `litellm`, or `openai-compat`)."""
    clean_provider = provider.strip().lower()
    if clean_provider not in ("auto", "litellm", "openai", "openai-compat"):
        raise ValidationError(
            f"Unsupported embedding provider {provider!r}; choose 'auto', 'litellm', or 'openai-compat'"
        )

    explicit_or_sarc_key = (api_key or os.environ.get("SARCINATOR_API_KEY", "")).strip() or None
    has_litellm = importlib.util.find_spec("litellm") is not None
    if clean_provider == "litellm" or (clean_provider == "auto" and has_litellm):
        if clean_provider == "litellm" and not has_litellm:
            raise SarcinatorError(
                "litellm is not installed. Install optional extra with: "
                "uv sync --extra llm  or  pip install 'sarcinator[llm]'"
            )
        return LiteLLMEmbeddingProvider(
            model=model, api_key=explicit_or_sarc_key, base_url=base_url
        )

    resolved_key = explicit_or_sarc_key or os.environ.get("OPENAI_API_KEY", "").strip()
    if not resolved_key and not base_url:
        raise ValidationError(
            "Missing API key for OpenAI-compatible embeddings; pass --api-key, set "
            "SARCINATOR_API_KEY / OPENAI_API_KEY, or install 'sarcinator[llm]'."
        )
    return OpenAICompatibleEmbeddingProvider(
        model=model,
        api_key=resolved_key,
        base_url=base_url or "https://api.openai.com/v1",
    )

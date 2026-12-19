"""
LLM Provider Factory
====================

Returns a LangChain-compatible chat model based on LLM_PROVIDER env var.

Supported providers:
  - gemini  (default) — requires GOOGLE_API_KEY
  - bedrock           — requires AWS credentials + region

Env vars:
  LLM_PROVIDER        gemini | bedrock
  FAST_MODEL           model id for router (lightweight)
  PRIMARY_MODEL        model id for SQL agent (powerful)
  GOOGLE_API_KEY       required for gemini
  AWS_REGION           required for bedrock (default: us-east-1)
"""

import os
from typing import Optional
from dotenv import load_dotenv
from langchain_core.runnables import Runnable

load_dotenv()

_cache: dict = {}

# Default models per provider
DEFAULTS = {
    "gemini": {
        "fast": "gemini-2.0-flash-lite",
        "primary": "gemini-2.0-flash",
    },
    "bedrock": {
        "fast": "us.anthropic.claude-haiku-4-5-20251001-v1:0",
        "primary": "us.anthropic.claude-sonnet-4-6",
    },
}


def get_provider() -> str:
    return os.getenv("LLM_PROVIDER", "gemini").lower()


def get_llm(
    role: str = "primary",
    temperature: float = 0.0,
    max_tokens: int = 4096,
    stop_sequences: Optional[list] = None,
) -> Runnable:
    """
    Return a cached LangChain chat model.

    Args:
        role: 'fast' (router) or 'primary' (sql agent)
        temperature: sampling temperature
        max_tokens: max output tokens
        stop_sequences: optional stop sequences
    """
    provider = get_provider()
    defaults = DEFAULTS.get(provider, DEFAULTS["gemini"])
    if role == "viajante":
        model_id = os.getenv("VIAJANTE_MODEL", "us.anthropic.claude-haiku-5-5")
    else:
        model_id = os.getenv(
            "FAST_MODEL" if role == "fast" else "PRIMARY_MODEL",
            defaults[role],
        )

    cache_key = (provider, model_id, temperature, max_tokens, tuple(stop_sequences or []))
    if cache_key in _cache:
        return _cache[cache_key]

    print(f"[LLM] Creating {provider}/{model_id} (role={role})")

    if provider == "gemini":
        from langchain_google_genai import ChatGoogleGenerativeAI

        llm = ChatGoogleGenerativeAI(
            model=model_id,
            temperature=temperature,
            max_output_tokens=max_tokens,
            google_api_key=os.getenv("GOOGLE_API_KEY"),
        )

    elif provider == "bedrock":
        from src.core.bedrock_lazy import LazyChatBedrock

        model_kwargs = {"max_tokens": max_tokens}
        # Haiku 5.5 não aceita o parâmetro temperature via Converse API.
        if "haiku-5-5" not in model_id:
            model_kwargs["temperature"] = temperature
        if stop_sequences:
            model_kwargs["stop_sequences"] = stop_sequences
        llm = LazyChatBedrock(
            model_id=model_id,
            region_name=os.getenv("AWS_REGION", "us-east-1"),
            model_kwargs=model_kwargs,
            use_converse=(role == "viajante"),
        )

    else:
        raise ValueError(f"Unknown LLM_PROVIDER: {provider}. Use 'gemini' or 'bedrock'.")

    _cache[cache_key] = llm
    print(f"[LLM] ✅ Ready: {provider}/{model_id}")
    return llm


def clear_cache():
    _cache.clear()
    print("[LLM] Cache cleared")

"""Lightweight unified LLM client (Gemini REST, OpenAI-compatible, or fallback)."""

from __future__ import annotations

import json
import re
from typing import Any

import requests

from app.config import Settings, get_settings


def _extract_json_block(text: str) -> Any:
    """Parse JSON from raw LLM output, stripping markdown fences if present."""
    cleaned = text.strip()
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", cleaned, re.IGNORECASE)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass

    # Try locating outermost JSON object or array
    obj_start = cleaned.find("{")
    arr_start = cleaned.find("[")
    starts = [idx for idx in (obj_start, arr_start) if idx != -1]
    if not starts:
        raise ValueError("No JSON object found in LLM response")

    start = min(starts)
    end_char = "}" if cleaned[start] == "{" else "]"
    end = cleaned.rfind(end_char)
    if end == -1 or end <= start:
        raise ValueError("Incomplete JSON object in LLM response")
    return json.loads(cleaned[start : end + 1])


def call_llm_json(
    system_prompt: str,
    user_prompt: str,
    settings: Settings | None = None,
    timeout: int = 45,
) -> dict[str, Any] | list[Any] | None:
    """Call configured LLM expecting a JSON response. Returns None if no LLM is configured."""
    cfg = settings or get_settings()
    provider = cfg.llm_provider
    if provider == "heuristic":
        return None

    if provider == "gemini":
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{cfg.gemini_model}:generateContent?key={cfg.gemini_api_key}"
        )
        payload = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": 0.2,
                "responseMimeType": "application/json",
            },
        }
        resp = requests.post(url, json=payload, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
        candidates = data.get("candidates") or []
        if not candidates:
            raise ValueError("Gemini returned empty candidates")
        parts = candidates[0].get("content", {}).get("parts", [])
        text = "".join(p.get("text", "") for p in parts)
        return _extract_json_block(text)

    # OpenAI-compatible (OpenAI, Groq, OpenRouter, Ollama)
    url = f"{cfg.openai_base_url}/chat/completions"
    headers = {"Content-Type": "application/json"}
    if cfg.openai_api_key:
        headers["Authorization"] = f"Bearer {cfg.openai_api_key}"

    payload = {
        "model": cfg.openai_model,
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
    resp.raise_for_status()
    data = resp.json()
    text = data["choices"][0]["message"]["content"]
    return _extract_json_block(text)

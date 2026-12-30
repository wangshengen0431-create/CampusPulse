"""
OpenAI 兼容 LLM / VLM 客户端封装（支持 httpx 与标准库 urllib 双重回退；DEMO_MODE 下直接返回 None）
"""
import json
import re
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

from config import settings


def _post_json(url: str, headers: Dict[str, str], payload: Dict[str, Any], timeout: float = 25.0) -> Optional[Dict[str, Any]]:
    try:
        import httpx  # type: ignore

        with httpx.Client(timeout=timeout) as client:
            resp = client.post(url, headers=headers, json=payload)
            if resp.status_code == 200:
                return resp.json()
            return None
    except ImportError:
        pass
    except Exception:
        return None

    try:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
            return json.loads(raw)
    except (urllib.error.URLError, TimeoutError, ValueError, Exception):
        return None


def chat_completion(
    messages: List[Dict[str, Any]],
    temperature: float = 0.1,
    max_tokens: int = 900,
) -> Optional[str]:
    if settings.demo_mode or not settings.llm_api_key:
        return None
    url = f"{settings.llm_base_url}/chat/completions"
    headers = {
        "Authorization": f"Bearer {settings.llm_api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": settings.reasoning_model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    res = _post_json(url, headers, payload)
    if not res:
        return None
    try:
        return res["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return None


def vision_completion(
    prompt: str,
    image_base64: str,
    temperature: float = 0.1,
    max_tokens: int = 900,
) -> Optional[str]:
    if not settings.vlm_live_enabled:
        return None
    data_url = image_base64 if image_base64.startswith("data:") else f"data:image/png;base64,{image_base64}"
    url = f"{settings.vlm_base_url}/chat/completions"
    headers = {
        "Authorization": f"Bearer {settings.vlm_api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": settings.vlm_model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            }
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    res = _post_json(url, headers, payload, timeout=35.0)
    if not res:
        return None
    try:
        return res["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return None


def extract_json_object(text: Optional[str]) -> Optional[Dict[str, Any]]:
    if not text:
        return None
    cleaned = text.strip()
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.S)
    if m:
        cleaned = m.group(1)
    else:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            cleaned = cleaned[start : end + 1]
    try:
        obj = json.loads(cleaned)
        return obj if isinstance(obj, dict) else None
    except ValueError:
        return None

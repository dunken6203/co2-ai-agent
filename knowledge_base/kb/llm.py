"""模型呼叫。雲端與本地共用同一個介面：complete(engine, system, prompt) → 文字。"""

import ipaddress
import socket
from urllib.parse import urlsplit

import httpx

from .config import Settings

TIMEOUT = {"cloud": 60, "local": 300}
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


class LLMError(RuntimeError):
    """可以直接顯示給使用者的錯誤。"""


def require_private_url(url: str) -> None:
    """本地模型會收到機密資料，所以位址必須解析到本機或內網。"""
    host = urlsplit(url).hostname
    try:
        addresses = {info[4][0].split("%")[0] for info in socket.getaddrinfo(host, None)} if host else set()
    except socket.gaierror:
        addresses = set()
    if not addresses:
        raise LLMError("找不到本地模型的位址，請檢查 LOCAL_LLM_URL")
    if any(not ipaddress.ip_address(a).is_private for a in addresses):
        raise LLMError("LOCAL_LLM_URL 指向外部網路，已拒絕送出")


def complete(settings: Settings, engine: str, system: str, prompt: str) -> str:
    try:
        if engine == "cloud":
            text = _gemini(settings, system, prompt)
        elif engine == "local":
            text = _local(settings, system, prompt)
        else:
            raise ValueError(engine)
    except httpx.TimeoutException:
        raise LLMError("AI 太久沒有回應，請再試一次") from None
    except httpx.HTTPStatusError as exc:
        raise LLMError(f"AI 服務回傳錯誤（HTTP {exc.response.status_code}），請檢查金鑰、額度與模型名稱") from None
    except httpx.HTTPError as exc:
        raise LLMError(f"連不上 AI 服務（{type(exc).__name__}）") from None
    except (KeyError, IndexError, TypeError, ValueError):
        raise LLMError("AI 服務回傳的格式無法解讀") from None
    if not text.strip():
        raise LLMError("AI 沒有回傳內容，請換個說法再試一次")
    return text.strip()


def _gemini(settings: Settings, system: str, prompt: str) -> str:
    response = httpx.post(
        GEMINI_URL.format(model=settings.gemini_model),
        headers={"x-goog-api-key": settings.gemini_api_key},
        json={
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        },
        timeout=TIMEOUT["cloud"],
    )
    response.raise_for_status()
    candidates = response.json().get("candidates") or []
    parts = candidates[0].get("content", {}).get("parts", []) if candidates else []
    return "".join(p.get("text", "") for p in parts if not p.get("thought"))


def _local(settings: Settings, system: str, prompt: str) -> str:
    require_private_url(settings.local_llm_url)
    # trust_env=False：不走系統代理伺服器，機密內容只在內網傳輸
    with httpx.Client(trust_env=False, timeout=TIMEOUT["local"]) as client:
        response = client.post(
            settings.local_llm_url.rstrip("/") + "/chat/completions",
            json={
                "model": settings.local_llm_model,
                "temperature": 0,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            },
        )
    response.raise_for_status()
    return response.json()["choices"][0]["message"]["content"] or ""

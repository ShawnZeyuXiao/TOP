"""智旅导航：安全 AI 代理与静态页面服务。

安全边界：
- ZHIPU_API_KEY 仅从后端环境变量读取，不进入浏览器。
- 前端只调用本站 /api/ai/chat/stream。
- 对请求长度、输出长度和每 IP 调用频率做基本限制。

公开部署前仍应：撤销已暴露的旧 Key、生成新 Key、为公网版本增加用户登录/额度控制。
"""
from __future__ import annotations

import os
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Literal

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

ZHIPU_API_KEY = os.getenv("ZHIPU_API_KEY", "").strip()
ZHIPU_API_URL = os.getenv(
    "ZHIPU_API_URL", "https://open.bigmodel.cn/api/paas/v4/chat/completions"
).strip()
ZHIPU_MODEL = os.getenv("ZHIPU_MODEL", "glm-4-flash").strip()
AI_RATE_LIMIT_REQUESTS = int(os.getenv("AI_RATE_LIMIT_REQUESTS", "12"))
AI_RATE_LIMIT_WINDOW_SECONDS = int(os.getenv("AI_RATE_LIMIT_WINDOW_SECONDS", "60"))
TRUST_PROXY_HEADERS = os.getenv("TRUST_PROXY_HEADERS", "false").lower() == "true"
MAX_TOTAL_MESSAGE_CHARS = int(os.getenv("MAX_TOTAL_MESSAGE_CHARS", "24000"))
MAX_OUTPUT_TOKENS = int(os.getenv("MAX_OUTPUT_TOKENS", "1400"))

app = FastAPI(title="智旅导航 AI 安全代理")
_request_times: dict[str, deque[float]] = defaultdict(deque)


class ChatMessage(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str = Field(min_length=1, max_length=16000)

    @field_validator("content")
    @classmethod
    def reject_blank_content(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("消息内容不能为空")
        return value


class ChatRequest(BaseModel):
    messages: list[ChatMessage] = Field(min_length=1, max_length=18)
    model: str | None = None
    stream: bool = True
    temperature: float = Field(default=0.55, ge=0.0, le=1.0)
    max_tokens: int = Field(default=1100, ge=1, le=2000)


def _client_ip(request: Request) -> str:
    if TRUST_PROXY_HEADERS:
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _enforce_rate_limit(request: Request) -> None:
    now = time.monotonic()
    client = _client_ip(request)
    records = _request_times[client]
    boundary = now - AI_RATE_LIMIT_WINDOW_SECONDS
    while records and records[0] < boundary:
        records.popleft()
    if len(records) >= AI_RATE_LIMIT_REQUESTS:
        raise HTTPException(
            status_code=429,
            detail=f"AI 请求过于频繁，请在 {AI_RATE_LIMIT_WINDOW_SECONDS} 秒窗口后重试。",
        )
    records.append(now)


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(BASE_DIR / "index.html")


@app.get("/health")
async def health() -> dict[str, bool]:
    return {"ok": True, "ai_key_configured": bool(ZHIPU_API_KEY)}


@app.post("/api/ai/chat/stream")
async def stream_ai_chat(payload: ChatRequest, request: Request) -> StreamingResponse:
    if not ZHIPU_API_KEY:
        raise HTTPException(status_code=500, detail="服务器未配置 ZHIPU_API_KEY。")
    _enforce_rate_limit(request)

    total_chars = sum(len(message.content) for message in payload.messages)
    if total_chars > MAX_TOTAL_MESSAGE_CHARS:
        raise HTTPException(status_code=413, detail="发送给 AI 的上下文过长。")

    upstream_payload = {
        # 模型由后端固定；前端不能替换成高成本模型。
        "model": ZHIPU_MODEL,
        "messages": [message.model_dump() for message in payload.messages],
        "stream": True,
        "temperature": min(payload.temperature, 0.8),
        "max_tokens": min(payload.max_tokens, MAX_OUTPUT_TOKENS),
    }
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {ZHIPU_API_KEY}",
    }

    timeout = httpx.Timeout(connect=10.0, read=90.0, write=20.0, pool=10.0)
    client = httpx.AsyncClient(timeout=timeout)
    stream_context = client.stream("POST", ZHIPU_API_URL, headers=headers, json=upstream_payload)
    try:
        upstream = await stream_context.__aenter__()
    except httpx.HTTPError as exc:
        await client.aclose()
        raise HTTPException(status_code=502, detail="无法连接 AI 服务。") from exc

    if upstream.status_code != 200:
        # 不把供应商原始错误或敏感信息直接暴露给前端。
        await upstream.aread()
        await stream_context.__aexit__(None, None, None)
        await client.aclose()
        raise HTTPException(status_code=502, detail="AI 服务请求失败。")

    async def event_stream():
        try:
            async for chunk in upstream.aiter_bytes():
                yield chunk
        finally:
            await stream_context.__aexit__(None, None, None)
            await client.aclose()

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )

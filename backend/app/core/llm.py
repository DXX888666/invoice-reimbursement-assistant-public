"""统一模型网关：所有大模型调用都走这里，便于更换服务商。"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from openai import OpenAI

from app.core.config import get_settings


class LLMError(RuntimeError):
    pass


class LLMClient:
    """兼容 OpenAI 接口的模型客户端。未配置 API Key 时 `configured` 为 False，调用会抛 LLMError。"""

    def __init__(self, settings=None):
        s = settings or get_settings()
        self.model = s.llm_model
        self.vision_model = s.llm_vision_model or s.llm_model
        self._chat = (
            OpenAI(base_url=s.llm_base_url or None, api_key=s.llm_api_key, timeout=60)
            if (s.llm_api_key and s.llm_model)
            else None
        )

    # ------------------------------------------------------------------ status
    @property
    def configured(self) -> bool:
        return self._chat is not None

    # ------------------------------------------------------------------ chat
    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        temperature: float = 0.0,
        max_tokens: int = 2000,
        tools: list[dict] | None = None,
        json_mode: bool = False,
        model: str | None = None,
    ) -> Any:
        if self._chat is None:
            raise LLMError("未配置大模型 API（LLM_API_KEY / LLM_MODEL）")
        kwargs: dict[str, Any] = {}
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        elif json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        try:
            return self._chat.chat.completions.create(
                model=model or self.model,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                **kwargs,
            )
        except Exception as exc:  # noqa: BLE001 - 统一包装便于上层处理
            raise LLMError(f"模型调用失败: {exc}") from exc

    def chat_text(self, messages: list[dict], **kwargs) -> str:
        resp = self.chat(messages, **kwargs)
        return (resp.choices[0].message.content or "").strip()

    def extract_json(self, system: str, user: str, *, model: str | None = None) -> dict:
        """让模型输出 JSON，带一次修复重试；仍不是合法 JSON 时抛 LLMError（由上层降级处理）。"""
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        text = self.chat_text(messages, json_mode=True, model=model)
        try:
            return loads_json_object(text)
        except json.JSONDecodeError:
            fix = [
                *messages,
                {"role": "assistant", "content": text},
                {"role": "user", "content": "上面的内容不是合法 JSON，请只输出修正后的 JSON。"},
            ]
            try:
                return loads_json_object(self.chat_text(fix, json_mode=True, model=model))
            except json.JSONDecodeError as exc:
                raise LLMError(f"模型返回内容不是合法 JSON: {exc}") from exc

    def image_message(self, prompt: str, image_bytes: bytes, mime: str = "image/png") -> list[dict]:
        import base64

        b64 = base64.b64encode(image_bytes).decode("ascii")
        return [
            {
                "type": "text",
                "text": prompt,
            },
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
        ]


_CLIENT_CACHE: dict[tuple, "LLMClient"] = {}


def get_llm(settings=None) -> "LLMClient":
    """按当前模型配置复用 LLMClient（避免每张发票、每次评分都重建 OpenAI 客户端）。

    密钥不进入缓存键明文：只取摘要，配置变化（换 key / 换模型 / 换地址）即生成新客户端。
    """
    s = settings or get_settings()
    key = (
        s.llm_base_url,
        s.llm_model,
        s.llm_vision_model,
        hashlib.sha256((s.llm_api_key or "").encode("utf-8")).hexdigest()[:16],
    )
    client = _CLIENT_CACHE.get(key)
    if client is None:
        if len(_CLIENT_CACHE) >= 8:
            _CLIENT_CACHE.clear()
        client = _CLIENT_CACHE[key] = LLMClient(s)
    return client


def loads_json_object(text: str) -> dict:
    """从模型输出中提取第一个完整 JSON 对象。

    不用“首个 { 到最后一个 }”的贪心切片：推理模型偶尔会输出多个 JSON 对象或正文+JSON，
    贪心切片会得到非法 JSON。这里用 JSONDecoder.raw_decode 只解析第一个完整对象，忽略后续内容。
    """
    if not isinstance(text, str):
        raise json.JSONDecodeError("empty or non-text response", "", 0)
    s = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", s, flags=re.S)
    if m:
        s = m.group(1).strip()
    start = s.find("{")
    if start == -1:
        raise json.JSONDecodeError("no json object", s, 0)
    obj, _end = json.JSONDecoder().raw_decode(s, start)
    if not isinstance(obj, dict):
        raise json.JSONDecodeError("not a json object", s, start)
    return obj


def _loads_lenient(text: str) -> dict:
    return loads_json_object(text)

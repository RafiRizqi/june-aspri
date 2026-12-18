"""Modul otak (Brain): integrasi Google Gemini API dengan memori percakapan singkat."""

from __future__ import annotations

import logging
import re
from typing import Callable

from google import genai
from google.genai import types

from core.config import (
    GEMINI_API_KEY,
    GEMINI_MAX_OUTPUT_TOKENS,
    GEMINI_MODEL,
    GEMINI_TEMPERATURE,
    GEMINI_THINKING_LEVEL,
    HISTORY_LIMIT,
    SYSTEM_PROMPT,
)
from core.memory import Memory

logger = logging.getLogger(__name__)

_MARKDOWN_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_CODE_FENCE_RE = re.compile(r"```[\s\S]*?```")
_BULLET_PREFIX_RE = re.compile(r"(?m)^\s*(?:[-*+•]|(?:\d+[.)]))\s+")
_MARKDOWN_SYMBOLS_RE = re.compile(r"[*#`~>_|\[\]]")
_EMOJI_RE = re.compile(
    "["
    "\U0001F1E0-\U0001F1FF"
    "\U0001F300-\U0001F5FF"
    "\U0001F600-\U0001F64F"
    "\U0001F680-\U0001F6FF"
    "\U0001F700-\U0001F77F"
    "\U0001F780-\U0001F7FF"
    "\U0001F800-\U0001F8FF"
    "\U0001F900-\U0001F9FF"
    "\U0001FA00-\U0001FA6F"
    "\U0001FA70-\U0001FAFF"
    "\u2600-\u27BF"
    "\u200d"
    "\uFE0E\uFE0F"
    "]+",
    flags=re.UNICODE,
)


def sanitize_for_speech(text: str) -> str:
    """Bersihkan simbol markdown dan emoji agar aman serta natural dibacakan TTS."""
    if not text:
        return ""

    cleaned = _MARKDOWN_LINK_RE.sub(r"\1", text)
    cleaned = _CODE_FENCE_RE.sub(" ", cleaned)
    cleaned = _BULLET_PREFIX_RE.sub("", cleaned)
    cleaned = _MARKDOWN_SYMBOLS_RE.sub("", cleaned)
    cleaned = _EMOJI_RE.sub("", cleaned)
    # Ganti tanda hubung beruntun atau pemisah daftar dengan spasi
    cleaned = re.sub(r"\s+-\s+", ", ", cleaned)
    cleaned = re.sub(r"[\r\n]+", " ", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    return cleaned.strip()


class Brain:
    """Menghasilkan respons June menggunakan Google Gemini dan konteks SQLite."""

    def __init__(
        self,
        memory: Memory,
        api_key: str = GEMINI_API_KEY,
        model: str = GEMINI_MODEL,
        system_prompt: str = SYSTEM_PROMPT,
        history_limit: int = HISTORY_LIMIT,
        temperature: float = GEMINI_TEMPERATURE,
        max_output_tokens: int = GEMINI_MAX_OUTPUT_TOKENS,
        thinking_level: str | None = GEMINI_THINKING_LEVEL,
        tools: list[Callable[..., object]] | None = None,
    ) -> None:
        if not api_key:
            raise ValueError("GEMINI_API_KEY belum diisi.")

        self.memory = memory
        self.client = genai.Client(api_key=api_key)
        self.model = model
        self.system_prompt = system_prompt
        self.history_limit = history_limit
        self.temperature = temperature
        self.max_output_tokens = max_output_tokens
        self.thinking_level = thinking_level
        self.tools = tools or []

    def _build_history(self) -> list[types.Content]:
        history = self.memory.get_recent_history(limit=self.history_limit)
        return [
            types.Content(
                role=item["role"],
                parts=[types.Part.from_text(text=item["content"])],
            )
            for item in history
        ]

    def think(self, user_text: str) -> str:
        """Proses input user dengan konteks percakapan singkat dan simpan hasilnya."""
        cleaned_input = user_text.strip()
        if not cleaned_input:
            raise ValueError("Input teks untuk Brain tidak boleh kosong.")

        history = self._build_history()

        config_kwargs: dict[str, object] = {
            "system_instruction": self.system_prompt,
            "temperature": self.temperature,
            "max_output_tokens": self.max_output_tokens,
        }
        if self.thinking_level:
            config_kwargs["thinking_config"] = types.ThinkingConfig(
                thinking_level=self.thinking_level
            )
        if self.tools:
            config_kwargs["tools"] = self.tools

        config = types.GenerateContentConfig(**config_kwargs)
        chat = self.client.chats.create(
            model=self.model,
            config=config,
            history=history,
        )
        response = chat.send_message(cleaned_input)

        raw_reply = getattr(response, "text", None) or ""
        cleaned_reply = sanitize_for_speech(raw_reply)
        if not cleaned_reply:
            logger.warning("Gemini mengembalikan respons kosong; memakai fallback.")
            cleaned_reply = "Maaf, gue agak ngeblank barusan. Boleh lo ulangi lagi?"

        self.memory.add_message("user", cleaned_input)
        self.memory.add_message("model", cleaned_reply)
        return cleaned_reply

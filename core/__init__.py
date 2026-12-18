"""Core engine headless untuk asisten pribadi AI June."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable
from enum import Enum

from core import config
from core.brain import Brain
from core.config import FOLLOW_UP_TIMEOUT, POST_SPEAK_COOLDOWN, validate_config
from core.ear import Ear
from core.memory import Memory
from core.mouth import Mouth
from core.wakeword import WakeWordDetector

logger = logging.getLogger(__name__)


class AssistantState(str, Enum):
    """Status siklus kerja asisten yang mudah disambungkan ke UI di masa depan."""

    IDLE = "idle"
    STANDBY = "standby"
    LISTENING = "listening"
    TRANSCRIBING = "transcribing"
    THINKING = "thinking"
    SPEAKING = "speaking"
    ERROR = "error"


class JuneEngine:
    """Orkestrator headless yang menghubungkan Ear, Brain, Mouth, dan Memory."""

    def __init__(
        self,
        memory: Memory | None = None,
        ear: Ear | None = None,
        brain: Brain | None = None,
        mouth: Mouth | None = None,
        wakeword: WakeWordDetector | None = None,
        tools: list[Callable[..., object]] | None = None,
        follow_up_timeout: float = FOLLOW_UP_TIMEOUT,
        post_speak_cooldown: float = POST_SPEAK_COOLDOWN,
        shutdown_check: Callable[[], bool] | None = None,
        on_state_change: Callable[[AssistantState], None] | None = None,
        on_wake_word: Callable[[str], None] | None = None,
        on_user_text: Callable[[str], None] | None = None,
        on_assistant_text: Callable[[str], None] | None = None,
        on_error: Callable[[Exception], None] | None = None,
        on_shutdown_requested: Callable[[], None] | None = None,
    ) -> None:
        self.memory = memory or Memory()
        self.ear = ear or Ear()
        self.brain = brain or Brain(memory=self.memory, tools=tools)
        self.mouth = mouth or Mouth()
        self.wakeword = wakeword
        self.follow_up_timeout = follow_up_timeout
        self.post_speak_cooldown = post_speak_cooldown
        self._shutdown_check = shutdown_check
        self._shutdown_event = threading.Event()

        self._on_state_change = on_state_change
        self._on_wake_word = on_wake_word
        self._on_user_text = on_user_text
        self._on_assistant_text = on_assistant_text
        self._on_error = on_error
        self._on_shutdown_requested = on_shutdown_requested
        self.state = AssistantState.IDLE

    @property
    def should_shutdown(self) -> bool:
        """True jika penutupan June diminta lewat engine atau tool suara."""
        return self._shutdown_event.is_set() or bool(
            self._shutdown_check is not None and self._shutdown_check()
        )

    def request_shutdown(self) -> None:
        """Tandai agar loop engine berhenti setelah giliran aktif selesai."""
        self._shutdown_event.set()

    def clear_shutdown(self) -> None:
        """Reset flag shutdown internal engine."""
        self._shutdown_event.clear()

    def _notify_if_shutdown(self) -> None:
        if self.should_shutdown and self._on_shutdown_requested is not None:
            self._on_shutdown_requested()

    def ensure_wake_word_ready(
        self,
        speak: bool = True,
        on_status: Callable[[str], None] | None = None,
    ) -> None:
        """Siapkan model wake word lokal dan cache suara sahutan sebelum standby."""
        if self.wakeword is None:
            self.wakeword = WakeWordDetector(on_status=on_status)
        self.wakeword.load_model()
        if speak:
            self.mouth.ensure_ack_cache()

    def wait_for_wake_word(self, stop_event: threading.Event | None = None) -> str | None:
        """Masuk ke mode standby dan tunggu hingga frasa panggilan terdeteksi."""
        if self.wakeword is None:
            self.wakeword = WakeWordDetector()
        self._set_state(AssistantState.STANDBY)
        phrase = self.wakeword.wait_for_wake_word(stop_event=stop_event)
        if phrase is not None and self._on_wake_word is not None:
            self._on_wake_word(phrase)
        return phrase

    def _set_state(self, new_state: AssistantState) -> None:
        self.state = new_state
        if self._on_state_change is not None:
            self._on_state_change(new_state)

    def _emit_error(self, exc: Exception) -> None:
        self._set_state(AssistantState.ERROR)
        if self._on_error is not None:
            self._on_error(exc)

    def process_text(self, user_text: str, speak: bool = True) -> str:
        """Proses input teks secara sinkron dan opsional bacakan respons via TTS."""
        cleaned = user_text.strip()
        if not cleaned:
            raise ValueError("Input teks tidak boleh kosong.")

        try:
            if self._on_user_text is not None:
                self._on_user_text(cleaned)

            self._set_state(AssistantState.THINKING)
            reply = self.brain.think(cleaned)
            if self._on_assistant_text is not None:
                self._on_assistant_text(reply)

            if speak:
                self._set_state(AssistantState.SPEAKING)
                self.mouth.speak(reply)

            self._set_state(AssistantState.IDLE)
            self._notify_if_shutdown()
            return reply
        except Exception as exc:
            self._emit_error(exc)
            raise

    async def process_text_async(self, user_text: str, speak: bool = True) -> str:
        """Proses input teks secara async (non-blocking untuk UI/event loop)."""
        cleaned = user_text.strip()
        if not cleaned:
            raise ValueError("Input teks tidak boleh kosong.")

        try:
            if self._on_user_text is not None:
                self._on_user_text(cleaned)

            self._set_state(AssistantState.THINKING)
            reply = await asyncio.to_thread(self.brain.think, cleaned)
            if self._on_assistant_text is not None:
                self._on_assistant_text(reply)

            if speak:
                self._set_state(AssistantState.SPEAKING)
                await self.mouth.speak_async(reply)

            self._set_state(AssistantState.IDLE)
            self._notify_if_shutdown()
            return reply
        except Exception as exc:
            self._emit_error(exc)
            raise

    def listen_and_respond(
        self,
        speak: bool = True,
        start_speech_timeout: float | None = None,
    ) -> tuple[str, str] | None:
        """Jalankan satu siklus penuh suara: rekam -> STT -> Gemini -> TTS."""
        try:
            self._set_state(AssistantState.LISTENING)
            audio_path = self.ear.record_audio(start_speech_timeout=start_speech_timeout)
            if audio_path is None:
                self._set_state(AssistantState.IDLE)
                return None

            self._set_state(AssistantState.TRANSCRIBING)
            user_text = self.ear.transcribe(audio_path, cleanup=True)
            if not user_text:
                self._set_state(AssistantState.IDLE)
                return None

            if self._on_user_text is not None:
                self._on_user_text(user_text)

            self._set_state(AssistantState.THINKING)
            reply = self.brain.think(user_text)
            if self._on_assistant_text is not None:
                self._on_assistant_text(reply)

            if speak:
                self._set_state(AssistantState.SPEAKING)
                self.mouth.speak(reply)
                if self.post_speak_cooldown > 0 and not self.should_shutdown:
                    time.sleep(self.post_speak_cooldown)

            self._set_state(AssistantState.IDLE)
            self._notify_if_shutdown()
            return user_text, reply
        except Exception as exc:
            self._emit_error(exc)
            raise

    async def listen_and_respond_async(
        self,
        speak: bool = True,
        start_speech_timeout: float | None = None,
    ) -> tuple[str, str] | None:
        """Versi async dari listen_and_respond untuk integrasi UI atau daemon."""
        try:
            self._set_state(AssistantState.LISTENING)
            audio_path = await asyncio.to_thread(
                self.ear.record_audio, None, None, start_speech_timeout
            )
            if audio_path is None:
                self._set_state(AssistantState.IDLE)
                return None

            self._set_state(AssistantState.TRANSCRIBING)
            user_text = await asyncio.to_thread(self.ear.transcribe, audio_path, True)
            if not user_text:
                self._set_state(AssistantState.IDLE)
                return None

            if self._on_user_text is not None:
                self._on_user_text(user_text)

            self._set_state(AssistantState.THINKING)
            reply = await asyncio.to_thread(self.brain.think, user_text)
            if self._on_assistant_text is not None:
                self._on_assistant_text(reply)

            if speak:
                self._set_state(AssistantState.SPEAKING)
                await self.mouth.speak_async(reply)
                if self.post_speak_cooldown > 0 and not self.should_shutdown:
                    await asyncio.sleep(self.post_speak_cooldown)

            self._set_state(AssistantState.IDLE)
            self._notify_if_shutdown()
            return user_text, reply
        except Exception as exc:
            self._emit_error(exc)
            raise

    def run_wake_session(
        self,
        speak: bool = True,
        stop_event: threading.Event | None = None,
    ) -> bool:
        """Tunggu wake word, sahuti instan, lalu layani perintah beserta jendela lanjut obrolan."""
        phrase = self.wait_for_wake_word(stop_event=stop_event)
        if phrase is None:
            return False

        if speak:
            self._set_state(AssistantState.SPEAKING)
            ack_phrase = self.mouth.play_ack()
            if ack_phrase and self._on_assistant_text is not None:
                self._on_assistant_text(ack_phrase)
            if self.post_speak_cooldown > 0:
                time.sleep(self.post_speak_cooldown)

        is_first_turn = True
        while stop_event is None or not stop_event.is_set():
            timeout = self.ear.start_speech_timeout if is_first_turn else self.follow_up_timeout
            result = self.listen_and_respond(speak=speak, start_speech_timeout=timeout)
            if self.should_shutdown:
                return False
            if result is None:
                break
            is_first_turn = False

        return True

    def shutdown(self) -> None:
        """Lepaskan seluruh resource audio saat engine dimatikan."""
        self.mouth.close()
        self._set_state(AssistantState.IDLE)
        logger.debug("JuneEngine dimatikan dengan bersih.")


__all__ = [
    "AssistantState",
    "Brain",
    "Ear",
    "JuneEngine",
    "Memory",
    "Mouth",
    "WakeWordDetector",
    "config",
    "validate_config",
]

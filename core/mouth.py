"""Modul suara (Mouth): sintesis suara Edge-TTS dan pemutaran audio via pygame."""

from __future__ import annotations

import asyncio
import logging
import os
import tempfile
import time
from pathlib import Path
from uuid import uuid4

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
import edge_tts
import pygame

from core.config import TTS_PITCH, TTS_RATE, TTS_VOICE

logger = logging.getLogger(__name__)


def _safe_delete(path: Path, retries: int = 5, delay: float = 0.05) -> None:
    """Hapus file audio sementara dengan retry singkat untuk menghindari lock Windows."""
    for attempt in range(retries):
        if not path.exists():
            return
        try:
            path.unlink()
            return
        except OSError as exc:
            if attempt == retries - 1:
                logger.warning("Gagal menghapus file TTS sementara %s: %s", path, exc)
                return
            time.sleep(delay)


class Mouth:
    """Mengubah teks menjadi suara Bahasa Indonesia dan memutarnya lewat pygame."""

    def __init__(
        self,
        voice: str = TTS_VOICE,
        rate: str = TTS_RATE,
        pitch: str = TTS_PITCH,
    ) -> None:
        self.voice = voice
        self.rate = rate
        self.pitch = pitch
        try:
            self._ensure_mixer()
        except pygame.error as exc:
            logger.debug("Mixer pygame belum siap saat inisialisasi: %s", exc)

    @staticmethod
    def _ensure_mixer() -> None:
        if pygame.mixer.get_init() is None:
            pygame.mixer.init()

    async def synthesize(self, text: str, output_path: Path) -> Path:
        """Render teks menjadi file MP3 menggunakan Edge-TTS."""
        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        communicate = edge_tts.Communicate(
            text=text,
            voice=self.voice,
            rate=self.rate,
            pitch=self.pitch,
        )
        await communicate.save(str(target))
        return target

    async def speak_async(self, text: str) -> None:
        """Sintesis teks ke MP3 sementara, putar via pygame, lalu hapus filenya."""
        cleaned = text.strip()
        if not cleaned:
            return

        mp3_path = Path(tempfile.gettempdir()) / f"june_tts_{uuid4().hex}.mp3"
        try:
            await self.synthesize(cleaned, mp3_path)
            self._ensure_mixer()
            pygame.mixer.music.load(str(mp3_path))
            pygame.mixer.music.play()

            while pygame.mixer.get_init() is not None and pygame.mixer.music.get_busy():
                await asyncio.sleep(0.05)
        finally:
            if pygame.mixer.get_init() is not None:
                try:
                    pygame.mixer.music.stop()
                    pygame.mixer.music.unload()
                except pygame.error as exc:
                    logger.debug("Gagal unload mixer pygame: %s", exc)
            _safe_delete(mp3_path)

    def speak(self, text: str) -> None:
        """Versi sinkron dari speak_async."""
        cleaned = text.strip()
        if not cleaned:
            return
        asyncio.run(self.speak_async(cleaned))

    def stop(self) -> None:
        """Hentikan pemutaran suara yang sedang berjalan."""
        if pygame.mixer.get_init() is not None:
            try:
                pygame.mixer.music.stop()
                pygame.mixer.music.unload()
            except pygame.error as exc:
                logger.debug("Gagal menghentikan audio pygame: %s", exc)

    def close(self) -> None:
        """Bersihkan resource pygame mixer saat aplikasi ditutup."""
        self.stop()
        if pygame.mixer.get_init() is not None:
            pygame.mixer.quit()

"""Modul suara (Mouth): sintesis suara Edge-TTS dan pemutaran audio via pygame."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import random
import tempfile
import time
from pathlib import Path
from uuid import uuid4

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
import edge_tts
import pygame

from core.config import ACK_CACHE_DIR, ACK_PHRASES, TTS_PITCH, TTS_RATE, TTS_VOICE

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
        ack_cache_dir: Path = ACK_CACHE_DIR,
        ack_phrases: tuple[str, ...] = ACK_PHRASES,
    ) -> None:
        self.voice = voice
        self.rate = rate
        self.pitch = pitch
        self.ack_cache_dir = Path(ack_cache_dir)
        self.ack_phrases = tuple(p.strip() for p in ack_phrases if p.strip())
        self._ack_entries: list[tuple[str, Path]] = []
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

    def _ack_file_path(self, index: int, phrase: str) -> Path:
        raw_key = f"{self.voice}|{self.rate}|{self.pitch}|{phrase}"
        digest = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:8]
        return self.ack_cache_dir / f"ack_{index}_{digest}.mp3"

    async def _play_mp3_async(self, mp3_path: Path, delete_after: bool) -> None:
        try:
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
            if delete_after:
                _safe_delete(mp3_path)

    async def ensure_ack_cache_async(self) -> list[tuple[str, Path]]:
        """Pastikan audio sahutan instan (ack) tersedia di cache lokal."""
        self.ack_cache_dir.mkdir(parents=True, exist_ok=True)
        entries: list[tuple[str, Path]] = []
        for idx, phrase in enumerate(self.ack_phrases):
            target = self._ack_file_path(idx, phrase)
            if not target.exists() or target.stat().st_size == 0:
                await self.synthesize(phrase, target)
            entries.append((phrase, target))
        self._ack_entries = entries
        return list(entries)

    def ensure_ack_cache(self) -> list[tuple[str, Path]]:
        """Versi sinkron dari ensure_ack_cache_async."""
        return asyncio.run(self.ensure_ack_cache_async())

    async def play_ack_async(self) -> str:
        """Putar satu sahutan singkat ter-cache secara acak dan kembalikan teksnya."""
        if not self.ack_phrases:
            return ""
        if not self._ack_entries or any(not path.exists() for _, path in self._ack_entries):
            await self.ensure_ack_cache_async()
        phrase, mp3_path = random.choice(self._ack_entries)
        await self._play_mp3_async(mp3_path, delete_after=False)
        return phrase

    def play_ack(self) -> str:
        """Versi sinkron dari play_ack_async."""
        return asyncio.run(self.play_ack_async())

    async def speak_async(self, text: str) -> None:
        """Sintesis teks ke MP3 sementara, putar via pygame, lalu hapus filenya."""
        cleaned = text.strip()
        if not cleaned:
            return

        mp3_path = Path(tempfile.gettempdir()) / f"june_tts_{uuid4().hex}.mp3"
        try:
            await self.synthesize(cleaned, mp3_path)
            await self._play_mp3_async(mp3_path, delete_after=True)
        except Exception:
            _safe_delete(mp3_path)
            raise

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

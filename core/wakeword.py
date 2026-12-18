"""Modul deteksi wake word offline (Vosk) untuk membangunkan June tanpa menekan tombol."""

from __future__ import annotations

import json
import logging
import queue
import threading
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import Path

import sounddevice as sd
import vosk

from core.config import (
    AUDIO_SAMPLE_RATE,
    MODELS_DIR,
    VOSK_MODEL_NAME,
    VOSK_MODEL_URL,
    WAKE_PHRASES,
)

vosk.SetLogLevel(-1)

logger = logging.getLogger(__name__)


def _is_model_ready(model_dir: Path) -> bool:
    return model_dir.is_dir() and ((model_dir / "am").is_dir() or (model_dir / "conf").is_dir())


def _safe_extract_zip(zip_path: Path, target_dir: Path) -> None:
    """Ekstrak arsip zip sambil mencegah path traversal keluar dari target_dir."""
    base = target_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as archive:
        for member in archive.infolist():
            member_path = (target_dir / member.filename).resolve()
            if base != member_path and base not in member_path.parents:
                raise ValueError(f"Path arsip tidak aman: {member.filename}")
        archive.extractall(target_dir)


def ensure_vosk_model(
    models_dir: Path = MODELS_DIR,
    model_name: str = VOSK_MODEL_NAME,
    model_url: str = VOSK_MODEL_URL,
    on_status: Callable[[str], None] | None = None,
) -> Path:
    """Pastikan model Vosk tersedia lokal; unduh sekali jika belum ada."""
    models_root = Path(models_dir)
    model_dir = models_root / model_name
    if _is_model_ready(model_dir):
        return model_dir

    models_root.mkdir(parents=True, exist_ok=True)
    zip_path = models_root / f"{model_name}.zip"

    if on_status is not None:
        on_status(f"Mengunduh model wake word offline ({model_name}, ~39 MB)...")
    logger.info("Mengunduh model Vosk dari %s", model_url)

    try:
        urllib.request.urlretrieve(model_url, zip_path)
        if on_status is not None:
            on_status("Mengekstrak model wake word...")
        _safe_extract_zip(zip_path, models_root)
    finally:
        if zip_path.exists():
            try:
                zip_path.unlink()
            except OSError as exc:
                logger.warning("Gagal menghapus file zip sementara %s: %s", zip_path, exc)

    if not _is_model_ready(model_dir):
        raise RuntimeError(f"Model Vosk gagal disiapkan di {model_dir}.")

    if on_status is not None:
        on_status("Model wake word siap digunakan.")
    return model_dir


class WakeWordDetector:
    """Pendeteksi panggilan suara selalu-aktif menggunakan grammar Vosk lokal."""

    def __init__(
        self,
        model_path: Path | None = None,
        wake_phrases: tuple[str, ...] = WAKE_PHRASES,
        sample_rate: int = AUDIO_SAMPLE_RATE,
        input_device: int | str | None = None,
        on_status: Callable[[str], None] | None = None,
    ) -> None:
        self.model_path = Path(model_path) if model_path is not None else None
        self.wake_phrases = tuple(phrase.strip().lower() for phrase in wake_phrases if phrase.strip())
        self.sample_rate = sample_rate
        self.input_device = input_device
        self._on_status = on_status
        self._model: vosk.Model | None = None

    def load_model(self) -> vosk.Model:
        """Muat model Vosk ke memori (lazy) dan unduh otomatis bila belum ada."""
        if self._model is not None:
            return self._model

        resolved_path = self.model_path or ensure_vosk_model(on_status=self._on_status)
        if not _is_model_ready(resolved_path):
            raise FileNotFoundError(f"Direktori model Vosk tidak valid: {resolved_path}")

        self._model = vosk.Model(str(resolved_path))
        logger.debug("Model Vosk dimuat dari %s", resolved_path)
        return self._model

    def _match_wake_phrase(self, text: str) -> str | None:
        normalized = " ".join(text.strip().lower().split())
        if not normalized or normalized == "[unk]":
            return None
        for phrase in self.wake_phrases:
            if phrase in normalized:
                return phrase
        return None

    def wait_for_wake_word(self, stop_event: threading.Event | None = None) -> str | None:
        """Dengarkan mikrofon hingga salah satu wake phrase terdeteksi atau dibatalkan."""
        model = self.load_model()
        grammar = json.dumps([*self.wake_phrases, "[unk]"])
        recognizer = vosk.KaldiRecognizer(model, self.sample_rate, grammar)
        audio_queue: queue.Queue[bytes] = queue.Queue()

        def _callback(indata: object, frames: int, time_info: object, status: sd.CallbackFlags) -> None:
            del frames, time_info
            if status:
                logger.debug("Status input wake word: %s", status)
            audio_queue.put(bytes(indata))

        with sd.RawInputStream(
            samplerate=self.sample_rate,
            blocksize=4000,
            dtype="int16",
            channels=1,
            device=self.input_device,
            callback=_callback,
        ):
            while stop_event is None or not stop_event.is_set():
                try:
                    data = audio_queue.get(timeout=0.2)
                except queue.Empty:
                    continue

                if recognizer.AcceptWaveform(data):
                    result = json.loads(recognizer.Result())
                    matched = self._match_wake_phrase(str(result.get("text", "")))
                else:
                    partial = json.loads(recognizer.PartialResult())
                    matched = self._match_wake_phrase(str(partial.get("partial", "")))

                if matched is not None:
                    logger.debug("Wake phrase terdeteksi: %s", matched)
                    return matched

        return None

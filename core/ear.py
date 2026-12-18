"""Modul pendengaran (Ear): rekam suara mikrofon dan transkripsi via Groq Whisper."""

from __future__ import annotations

import logging
import queue
import tempfile
import time
from collections import deque
from pathlib import Path
from typing import Callable
from uuid import uuid4

import numpy as np
import sounddevice as sd
from groq import Groq
from scipy.io import wavfile

from core.config import (
    AMBIENT_CALIBRATION_SECONDS,
    AUDIO_CHANNELS,
    AUDIO_SAMPLE_RATE,
    GROQ_API_KEY,
    GROQ_STT_MODEL,
    MAX_RECORD_SECONDS,
    MIN_SPEECH_SECONDS,
    PRE_SPEECH_BUFFER_SECONDS,
    SILENCE_DURATION,
    SILENCE_THRESHOLD,
    START_SPEECH_TIMEOUT,
    STT_LANGUAGE,
    STT_PROMPT,
)

logger = logging.getLogger(__name__)


def _prepare_audio_for_stt(
    chunks: list[np.ndarray],
    last_speech_idx: int,
    sample_rate: int,
    channels: int,
    chunk_duration: float,
) -> np.ndarray:
    """Pangkas jeda senyap berlebih di akhir, buang DC offset, dan normalisasi level."""
    del sample_rate, chunk_duration
    if not chunks:
        return np.zeros(0, dtype=np.float32)

    end_idx = len(chunks) if last_speech_idx < 0 else min(len(chunks), last_speech_idx + 3)
    trimmed = chunks[:end_idx] if end_idx > 0 else chunks
    audio = np.concatenate(trimmed, axis=0).astype(np.float32, copy=False)

    if channels == 1 and audio.ndim == 2:
        audio = audio[:, 0]

    if audio.size == 0:
        return audio

    audio = audio - float(np.mean(audio))
    peak = float(np.max(np.abs(audio)))
    if peak > 0.005:
        audio = audio * (0.9 / peak)

    return np.clip(audio, -1.0, 1.0)


class Ear:
    """Menangkap audio dari mikrofon dengan deteksi senyap dan transkripsi STT."""

    def __init__(
        self,
        api_key: str = GROQ_API_KEY,
        model: str = GROQ_STT_MODEL,
        language: str = STT_LANGUAGE,
        prompt: str = STT_PROMPT,
        sample_rate: int = AUDIO_SAMPLE_RATE,
        channels: int = AUDIO_CHANNELS,
        silence_threshold: float = SILENCE_THRESHOLD,
        silence_duration: float = SILENCE_DURATION,
        max_record_seconds: float = MAX_RECORD_SECONDS,
        start_speech_timeout: float = START_SPEECH_TIMEOUT,
        min_speech_seconds: float = MIN_SPEECH_SECONDS,
        ambient_calibration_seconds: float = AMBIENT_CALIBRATION_SECONDS,
        input_device: int | str | None = None,
    ) -> None:
        if not api_key:
            raise ValueError("GROQ_API_KEY belum diisi.")

        self.client = Groq(api_key=api_key)
        self.model = model
        self.language = language
        self.prompt = prompt.strip()
        self.sample_rate = sample_rate
        self.channels = channels
        self.silence_threshold = silence_threshold
        self.silence_duration = silence_duration
        self.max_record_seconds = max_record_seconds
        self.start_speech_timeout = start_speech_timeout
        self.min_speech_seconds = min_speech_seconds
        self.ambient_calibration_seconds = ambient_calibration_seconds
        self.input_device = input_device

    @staticmethod
    def list_input_devices() -> list[dict[str, object]]:
        """Daftar perangkat input audio yang tersedia di sistem."""
        devices = sd.query_devices()
        result: list[dict[str, object]] = []
        for index, dev in enumerate(devices):
            max_inputs = int(dev.get("max_input_channels", 0))
            if max_inputs > 0:
                result.append(
                    {
                        "index": index,
                        "name": str(dev.get("name", f"Device {index}")),
                        "channels": max_inputs,
                        "default_samplerate": float(dev.get("default_samplerate", 0.0)),
                    }
                )
        return result

    def record_audio(
        self,
        output_path: Path | None = None,
        on_speech_start: Callable[[], None] | None = None,
        start_speech_timeout: float | None = None,
    ) -> Path | None:
        """Rekam suara dari mikrofon hingga jeda senyap terdeteksi.

        Mengembalikan Path file WAV sementara, atau None jika tidak ada suara terdeteksi.
        """
        effective_timeout = (
            self.start_speech_timeout if start_speech_timeout is None else start_speech_timeout
        )
        chunk_duration = 0.1
        blocksize = max(1, int(self.sample_rate * chunk_duration))
        pre_buffer_len = max(1, int(PRE_SPEECH_BUFFER_SECONDS / chunk_duration))
        pre_buffer: deque[np.ndarray] = deque(maxlen=pre_buffer_len)
        recorded_chunks: list[np.ndarray] = []
        audio_queue: queue.Queue[np.ndarray] = queue.Queue()

        def _audio_callback(indata: np.ndarray, frames: int, time_info: object, status: sd.CallbackFlags) -> None:
            if status:
                logger.debug("Status input audio: %s", status)
            audio_queue.put(indata.copy())

        speech_started = False
        wait_start = time.monotonic()
        speech_start_time = 0.0
        silence_elapsed = 0.0
        active_speech_seconds = 0.0
        last_speech_idx = -1

        calibration_target = max(0, int(round(self.ambient_calibration_seconds / chunk_duration)))
        ambient_samples: list[float] = []
        dynamic_threshold = self.silence_threshold
        immediate_speech_floor = max(self.silence_threshold * 1.5, 0.025)

        with sd.InputStream(
            samplerate=self.sample_rate,
            channels=self.channels,
            dtype="float32",
            blocksize=blocksize,
            device=self.input_device,
            callback=_audio_callback,
        ):
            while True:
                try:
                    chunk = audio_queue.get(timeout=0.5)
                except queue.Empty:
                    if not speech_started and (time.monotonic() - wait_start) >= effective_timeout:
                        return None
                    continue

                rms = float(np.sqrt(np.mean(np.square(chunk))))

                if not speech_started:
                    pre_buffer.append(chunk)

                    if len(ambient_samples) < calibration_target and rms < immediate_speech_floor:
                        ambient_samples.append(rms)
                        if len(ambient_samples) == calibration_target and ambient_samples:
                            noise_floor = float(np.median(ambient_samples))
                            dynamic_threshold = max(self.silence_threshold, min(noise_floor * 2.2, 0.08))
                            logger.debug("Ambang suara adaptif: %.4f (noise=%.4f)", dynamic_threshold, noise_floor)
                        if (time.monotonic() - wait_start) >= effective_timeout:
                            return None
                        continue

                    trigger_threshold = (
                        immediate_speech_floor
                        if len(ambient_samples) < calibration_target
                        else dynamic_threshold
                    )
                    if rms >= trigger_threshold:
                        speech_started = True
                        speech_start_time = time.monotonic()
                        silence_elapsed = 0.0
                        active_speech_seconds = chunk_duration
                        recorded_chunks.extend(pre_buffer)
                        last_speech_idx = len(recorded_chunks) - 1
                        if on_speech_start is not None:
                            on_speech_start()
                    elif (time.monotonic() - wait_start) >= effective_timeout:
                        return None
                    continue

                recorded_chunks.append(chunk)
                if rms < dynamic_threshold:
                    silence_elapsed += chunk_duration
                else:
                    silence_elapsed = 0.0
                    active_speech_seconds += chunk_duration
                    last_speech_idx = len(recorded_chunks) - 1

                if silence_elapsed >= self.silence_duration:
                    break
                if (time.monotonic() - speech_start_time) >= self.max_record_seconds:
                    logger.debug("Batas durasi rekam maksimal tercapai.")
                    break

        if not recorded_chunks or active_speech_seconds < self.min_speech_seconds:
            logger.debug("Durasi suara terlalu singkat (%.2fs), diabaikan.", active_speech_seconds)
            return None

        audio_data = _prepare_audio_for_stt(
            chunks=recorded_chunks,
            last_speech_idx=last_speech_idx,
            sample_rate=self.sample_rate,
            channels=self.channels,
            chunk_duration=chunk_duration,
        )
        if audio_data.size == 0:
            return None

        pcm16 = (audio_data * 32767.0).astype(np.int16)

        target_path = (
            Path(output_path)
            if output_path is not None
            else Path(tempfile.gettempdir()) / f"june_input_{uuid4().hex}.wav"
        )
        target_path.parent.mkdir(parents=True, exist_ok=True)
        wavfile.write(str(target_path), self.sample_rate, pcm16)
        return target_path

    def transcribe(self, audio_path: Path, cleanup: bool = True) -> str:
        """Transkripsikan file audio WAV ke teks Bahasa Indonesia via Groq Whisper."""
        target = Path(audio_path)
        try:
            with target.open("rb") as audio_file:
                request_kwargs: dict[str, object] = {
                    "file": (target.name, audio_file.read()),
                    "model": self.model,
                    "language": self.language,
                    "response_format": "json",
                    "temperature": 0.0,
                }
                if self.prompt:
                    request_kwargs["prompt"] = self.prompt
                transcription = self.client.audio.transcriptions.create(**request_kwargs)
            text = getattr(transcription, "text", "") or ""
            return text.strip()
        finally:
            if cleanup and target.exists():
                try:
                    target.unlink()
                except OSError as exc:
                    logger.warning("Gagal menghapus file audio sementara %s: %s", target, exc)

    def listen(
        self,
        on_speech_start: Callable[[], None] | None = None,
        start_speech_timeout: float | None = None,
    ) -> str:
        """Rekam suara dari mikrofon dan langsung ubah menjadi teks."""
        audio_path = self.record_audio(
            on_speech_start=on_speech_start,
            start_speech_timeout=start_speech_timeout,
        )
        if audio_path is None:
            return ""
        return self.transcribe(audio_path, cleanup=True)

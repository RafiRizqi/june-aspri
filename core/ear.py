"""Modul pendengaran (Ear): rekam suara mikrofon (WASAPI/DSP) dan transkripsi via Groq Whisper."""

from __future__ import annotations

import logging
import math
import queue
import re
import tempfile
import time
from collections import deque
from pathlib import Path
from typing import Callable
from uuid import uuid4

import numpy as np
import sounddevice as sd
from groq import Groq
from scipy import signal as sps
from scipy.io import wavfile

from core.config import (
    AMBIENT_CALIBRATION_SECONDS,
    AUDIO_CHANNELS,
    AUDIO_SAMPLE_RATE,
    GROQ_API_KEY,
    GROQ_STT_MODEL,
    HIGHPASS_CUTOFF_HZ,
    MAX_RECORD_SECONDS,
    MIN_SPEECH_SECONDS,
    PRE_SPEECH_BUFFER_SECONDS,
    SILENCE_DURATION,
    SILENCE_THRESHOLD,
    START_SPEECH_TIMEOUT,
    STT_LANGUAGE,
    STT_PROMPT,
    TRAILING_AUDIO_SECONDS,
    USE_WASAPI_DEFAULT,
)

logger = logging.getLogger(__name__)

_PUNCT_STRIP_RE = re.compile(r"[^\w\s]+", flags=re.UNICODE)
_PHANTOM_SILENCE_PHRASES = {
    "terima kasih",
    "terima kasih telah menonton",
    "terima kasih sudah menonton",
    "selamat menikmati",
    "selamat menonton",
    "subtitles by",
    "kata umum",
}


def _resolve_capture_device(
    input_device: int | str | None,
    prefer_wasapi: bool,
    fallback_rate: int = AUDIO_SAMPLE_RATE,
) -> tuple[int | str | None, int]:
    """Pilih perangkat mikrofon terbaik beserta sample rate aslinya (prioritas WASAPI)."""
    if input_device is not None:
        try:
            dev = sd.query_devices(input_device)
            native_rate = int(round(float(dev.get("default_samplerate", fallback_rate))))
            return input_device, native_rate if native_rate > 0 else fallback_rate
        except Exception as exc:
            logger.debug("Gagal membaca sample rate device %s: %s", input_device, exc)
            return input_device, fallback_rate

    if prefer_wasapi:
        try:
            for api in sd.query_hostapis():
                if "wasapi" in str(api.get("name", "")).lower():
                    dev_idx = int(api.get("default_input_device", -1))
                    if dev_idx >= 0:
                        dev = sd.query_devices(dev_idx)
                        if int(dev.get("max_input_channels", 0)) > 0:
                            native_rate = int(round(float(dev.get("default_samplerate", fallback_rate))))
                            if native_rate > 0:
                                return dev_idx, native_rate
        except Exception as exc:
            logger.debug("Gagal memilih default WASAPI input device: %s", exc)

    try:
        default_in = int(sd.default.device[0])
        if default_in >= 0:
            dev = sd.query_devices(default_in)
            native_rate = int(round(float(dev.get("default_samplerate", fallback_rate))))
            if native_rate > 0:
                return default_in, native_rate
    except Exception as exc:
        logger.debug("Gagal membaca default input device: %s", exc)

    return None, fallback_rate


def _build_speech_band_sos(sample_rate: int) -> np.ndarray | None:
    """Bangun filter bandpass 250–3400 Hz agar VAD fokus pada pita frekuensi suara manusia."""
    if sample_rate <= 7000:
        return None
    return sps.butter(2, [250.0, 3400.0], btype="bandpass", fs=float(sample_rate), output="sos")


def _speech_band_rms(chunk: np.ndarray, sos_band: np.ndarray | None) -> float:
    """Hitung RMS pita suara manusia pada satu chunk audio."""
    mono = np.mean(chunk, axis=1) if chunk.ndim == 2 else chunk
    mono = mono.astype(np.float32, copy=False)
    if mono.size == 0:
        return 0.0
    if sos_band is not None and mono.size > 24:
        mono = sps.sosfiltfilt(sos_band, mono)
    return float(np.sqrt(np.mean(np.square(mono))))


def _prepare_audio_for_stt(
    chunks: list[np.ndarray],
    last_speech_idx: int,
    capture_rate: int,
    target_rate: int,
    channels: int,
    chunk_duration: float,
) -> np.ndarray:
    """Pangkas jeda akhir, filter dengung rendah, resample ke target_rate, dan normalisasi."""
    del channels
    if not chunks:
        return np.zeros(0, dtype=np.float32)

    tail_chunks = max(1, math.ceil(TRAILING_AUDIO_SECONDS / max(chunk_duration, 0.01)))
    end_idx = len(chunks) if last_speech_idx < 0 else min(len(chunks), last_speech_idx + 1 + tail_chunks)
    trimmed = chunks[:end_idx] if end_idx > 0 else chunks
    audio = np.concatenate(trimmed, axis=0).astype(np.float32, copy=False)

    if audio.ndim == 2:
        audio = np.mean(audio, axis=1)

    if audio.size == 0:
        return audio

    # Buang DC offset
    audio = audio - float(np.mean(audio))

    # Redam dengung kipas/meja (< HIGHPASS_CUTOFF_HZ)
    if capture_rate > HIGHPASS_CUTOFF_HZ * 2 and audio.size > 24:
        sos_hp = sps.butter(4, HIGHPASS_CUTOFF_HZ, btype="highpass", fs=float(capture_rate), output="sos")
        audio = sps.sosfiltfilt(sos_hp, audio).astype(np.float32, copy=False)

    # Resample bersih ke 16 kHz untuk Whisper
    if capture_rate != target_rate and capture_rate > 0 and target_rate > 0:
        divisor = math.gcd(target_rate, capture_rate)
        audio = sps.resample_poly(audio, target_rate // divisor, capture_rate // divisor).astype(
            np.float32, copy=False
        )

    peak = float(np.max(np.abs(audio)))
    if peak > 0.005:
        audio = audio * (0.85 / peak)

    return np.clip(audio, -1.0, 1.0)


def _segment_get(segment: object, key: str, default: object = None) -> object:
    if isinstance(segment, dict):
        return segment.get(key, default)
    return getattr(segment, key, default)


def _extract_clean_transcript(transcription: object) -> tuple[str, dict[str, float]]:
    """Ambil teks transkripsi bersih dari verbose_json dengan filter segmen halusinasi."""
    raw_text = str(getattr(transcription, "text", "") or "").strip()
    segments = getattr(transcription, "segments", None) or []

    if not segments:
        metrics = {
            "no_speech_prob": 0.0,
            "avg_logprob": 0.0,
            "segments_kept": 1.0 if raw_text else 0.0,
            "segments_total": 0.0,
        }
        return raw_text, metrics

    kept_texts: list[str] = []
    no_speech_vals: list[float] = []
    logprob_vals: list[float] = []

    for seg in segments:
        seg_text = str(_segment_get(seg, "text", "") or "").strip()
        nsp = float(_segment_get(seg, "no_speech_prob", 0.0) or 0.0)
        alp = float(_segment_get(seg, "avg_logprob", 0.0) or 0.0)
        no_speech_vals.append(nsp)
        logprob_vals.append(alp)

        if not seg_text:
            continue
        if nsp >= 0.75 or (nsp >= 0.55 and alp <= -0.9):
            logger.debug("Membuang segmen STT meragukan (nsp=%.2f, alp=%.2f): %s", nsp, alp, seg_text)
            continue
        kept_texts.append(seg_text)

    max_nsp = max(no_speech_vals) if no_speech_vals else 0.0
    min_alp = min(logprob_vals) if logprob_vals else 0.0
    clean_text = " ".join(kept_texts).strip()

    normalized = " ".join(_PUNCT_STRIP_RE.sub("", clean_text.lower()).split())
    is_phantom = normalized in _PHANTOM_SILENCE_PHRASES or normalized.startswith("subtitles by")
    if is_phantom and (max_nsp >= 0.45 or min_alp <= -0.75):
        logger.debug("Membuang halusinasi silence (nsp=%.2f, alp=%.2f): %s", max_nsp, min_alp, clean_text)
        clean_text = ""

    metrics = {
        "no_speech_prob": round(max_nsp, 3),
        "avg_logprob": round(min_alp, 3),
        "segments_kept": float(len(kept_texts)),
        "segments_total": float(len(segments)),
    }
    return clean_text, metrics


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
        prefer_wasapi: bool = USE_WASAPI_DEFAULT,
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
        self.prefer_wasapi = prefer_wasapi

    @staticmethod
    def list_input_devices() -> list[dict[str, object]]:
        """Daftar perangkat input audio yang tersedia di sistem."""
        hostapis = sd.query_hostapis()
        devices = sd.query_devices()
        result: list[dict[str, object]] = []
        for index, dev in enumerate(devices):
            max_inputs = int(dev.get("max_input_channels", 0))
            if max_inputs > 0:
                api_idx = int(dev.get("hostapi", 0))
                api_name = str(hostapis[api_idx].get("name", "")) if 0 <= api_idx < len(hostapis) else ""
                result.append(
                    {
                        "index": index,
                        "name": str(dev.get("name", f"Device {index}")),
                        "hostapi": api_name,
                        "channels": max_inputs,
                        "default_samplerate": float(dev.get("default_samplerate", 0.0)),
                    }
                )
        return result

    def get_capture_info(self) -> tuple[int | str | None, int, str]:
        """Kembalikan (device_id, native_sample_rate, label_device) yang aktif dipakai."""
        dev_id, capture_rate = _resolve_capture_device(
            input_device=self.input_device,
            prefer_wasapi=self.prefer_wasapi,
            fallback_rate=self.sample_rate,
        )
        label = "default"
        if dev_id is not None:
            try:
                dev = sd.query_devices(dev_id)
                hostapis = sd.query_hostapis()
                api_idx = int(dev.get("hostapi", 0))
                api_name = str(hostapis[api_idx].get("name", "")) if 0 <= api_idx < len(hostapis) else ""
                label = f"[{dev_id}] {dev.get('name', 'Microphone')} ({api_name})"
            except Exception:
                label = str(dev_id)
        return dev_id, capture_rate, label

    def _capture_stream(
        self,
        capture_device: int | str | None,
        capture_rate: int,
        effective_timeout: float,
        on_speech_start: Callable[[], None] | None,
    ) -> tuple[list[np.ndarray], int, float, float]:
        chunk_duration = 0.1
        blocksize = max(1, int(capture_rate * chunk_duration))
        pre_buffer_len = max(1, int(PRE_SPEECH_BUFFER_SECONDS / chunk_duration))
        pre_buffer: deque[np.ndarray] = deque(maxlen=pre_buffer_len)
        recorded_chunks: list[np.ndarray] = []
        audio_queue: queue.Queue[np.ndarray] = queue.Queue()
        sos_band = _build_speech_band_sos(capture_rate)

        def _audio_callback(
            indata: np.ndarray,
            frames: int,
            time_info: object,
            status: sd.CallbackFlags,
        ) -> None:
            del frames, time_info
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
        immediate_speech_floor = max(self.silence_threshold * 1.8, 0.018)

        with sd.InputStream(
            samplerate=capture_rate,
            channels=self.channels,
            dtype="float32",
            blocksize=blocksize,
            device=capture_device,
            callback=_audio_callback,
        ):
            while True:
                try:
                    chunk = audio_queue.get(timeout=0.5)
                except queue.Empty:
                    if not speech_started and (time.monotonic() - wait_start) >= effective_timeout:
                        return [], -1, 0.0, chunk_duration
                    continue

                rms = _speech_band_rms(chunk, sos_band)

                if not speech_started:
                    pre_buffer.append(chunk)

                    if len(ambient_samples) < calibration_target and rms < immediate_speech_floor:
                        ambient_samples.append(rms)
                        if len(ambient_samples) == calibration_target and ambient_samples:
                            noise_floor = float(np.median(ambient_samples))
                            dynamic_threshold = max(self.silence_threshold, min(noise_floor * 2.5, 0.06))
                            logger.debug(
                                "Ambang suara adaptif: %.4f (noise=%.4f, rate=%d Hz)",
                                dynamic_threshold,
                                noise_floor,
                                capture_rate,
                            )
                        if (time.monotonic() - wait_start) >= effective_timeout:
                            return [], -1, 0.0, chunk_duration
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
                        return [], -1, 0.0, chunk_duration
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

        return recorded_chunks, last_speech_idx, active_speech_seconds, chunk_duration

    def record_audio(
        self,
        output_path: Path | None = None,
        on_speech_start: Callable[[], None] | None = None,
        start_speech_timeout: float | None = None,
    ) -> Path | None:
        """Rekam suara dari mikrofon hingga jeda senyap terdeteksi.

        Mengembalikan Path file WAV 16 kHz sementara, atau None jika tidak ada suara terdeteksi.
        """
        effective_timeout = (
            self.start_speech_timeout if start_speech_timeout is None else start_speech_timeout
        )
        capture_device, capture_rate = _resolve_capture_device(
            input_device=self.input_device,
            prefer_wasapi=self.prefer_wasapi,
            fallback_rate=self.sample_rate,
        )

        try:
            recorded_chunks, last_speech_idx, active_speech_seconds, chunk_duration = (
                self._capture_stream(
                    capture_device=capture_device,
                    capture_rate=capture_rate,
                    effective_timeout=effective_timeout,
                    on_speech_start=on_speech_start,
                )
            )
        except sd.PortAudioError as exc:
            if capture_rate == self.sample_rate and capture_device == self.input_device:
                raise
            logger.warning(
                "Gagal membuka device %s (%d Hz), fallback ke default %d Hz: %s",
                capture_device,
                capture_rate,
                self.sample_rate,
                exc,
            )
            capture_device = self.input_device
            capture_rate = self.sample_rate
            recorded_chunks, last_speech_idx, active_speech_seconds, chunk_duration = (
                self._capture_stream(
                    capture_device=capture_device,
                    capture_rate=capture_rate,
                    effective_timeout=effective_timeout,
                    on_speech_start=on_speech_start,
                )
            )

        if not recorded_chunks or active_speech_seconds < self.min_speech_seconds:
            logger.debug("Durasi suara terlalu singkat (%.2fs), diabaikan.", active_speech_seconds)
            return None

        audio_data = _prepare_audio_for_stt(
            chunks=recorded_chunks,
            last_speech_idx=last_speech_idx,
            capture_rate=capture_rate,
            target_rate=self.sample_rate,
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

    def transcribe_with_metrics(
        self,
        audio_path: Path,
        cleanup: bool = True,
    ) -> tuple[str, dict[str, float]]:
        """Transkripsikan file audio WAV dan kembalikan teks bersih beserta metrik kepercayaan."""
        target = Path(audio_path)
        try:
            with target.open("rb") as audio_file:
                request_kwargs: dict[str, object] = {
                    "file": (target.name, audio_file.read()),
                    "model": self.model,
                    "language": self.language,
                    "response_format": "verbose_json",
                    "temperature": 0.0,
                }
                if self.prompt:
                    request_kwargs["prompt"] = self.prompt
                transcription = self.client.audio.transcriptions.create(**request_kwargs)
            return _extract_clean_transcript(transcription)
        finally:
            if cleanup and target.exists():
                try:
                    target.unlink()
                except OSError as exc:
                    logger.warning("Gagal menghapus file audio sementara %s: %s", target, exc)

    def transcribe(self, audio_path: Path, cleanup: bool = True) -> str:
        """Transkripsikan file audio WAV ke teks Bahasa Indonesia via Groq Whisper."""
        text, _ = self.transcribe_with_metrics(audio_path=audio_path, cleanup=cleanup)
        return text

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

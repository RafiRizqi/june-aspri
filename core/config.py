"""Konfigurasi terpusat, environment variables, konstanta model, dan persona June."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _get_float_env(name: str, default: float) -> float:
    """Ambil nilai float dari environment variable dengan fallback yang aman."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


# Path penyimpanan lokal
DB_PATH = BASE_DIR / "june_memory.db"
LOGS_DIR = BASE_DIR / "logs"
MODELS_DIR = BASE_DIR / "models"
CACHE_DIR = BASE_DIR / "cache"
ACK_CACHE_DIR = CACHE_DIR / "ack"

# API Keys (Free Tier)
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()

# Identitas Aplikasi
APP_NAME = "June"

# Pengaturan LLM (Google Gemini)
GEMINI_MODEL = os.getenv("JUNE_GEMINI_MODEL", "gemini-3.1-flash-lite").strip() or "gemini-3.1-flash-lite"
GEMINI_TEMPERATURE = 0.7
GEMINI_MAX_OUTPUT_TOKENS = 220
GEMINI_THINKING_LEVEL = os.getenv("JUNE_GEMINI_THINKING_LEVEL", "MINIMAL").strip() or "MINIMAL"
HISTORY_LIMIT = 8

# Pengaturan STT (Groq Whisper)
GROQ_STT_MODEL = os.getenv("JUNE_STT_MODEL", "whisper-large-v3").strip() or "whisper-large-v3"
STT_LANGUAGE = "id"
STT_PROMPT = os.getenv("JUNE_STT_PROMPT", "").strip()

# Pengaturan Rekam Audio Mikrofon
AUDIO_SAMPLE_RATE = 16000
AUDIO_CHANNELS = 1
SILENCE_THRESHOLD = _get_float_env("JUNE_SILENCE_THRESHOLD", 0.008)
SILENCE_DURATION = _get_float_env("JUNE_SILENCE_DURATION", 1.15)
MAX_RECORD_SECONDS = _get_float_env("JUNE_MAX_RECORD_SECONDS", 15.0)
START_SPEECH_TIMEOUT = _get_float_env("JUNE_START_SPEECH_TIMEOUT", 6.0)
PRE_SPEECH_BUFFER_SECONDS = 0.6
TRAILING_AUDIO_SECONDS = 0.3
MIN_SPEECH_SECONDS = 0.25
AMBIENT_CALIBRATION_SECONDS = 0.25
HIGHPASS_CUTOFF_HZ = 80.0
USE_WASAPI_DEFAULT = os.getenv("JUNE_USE_WASAPI", "1").strip().lower() not in {"0", "false", "no"}

# Pengaturan TTS (Edge-TTS)
TTS_VOICE = os.getenv("JUNE_TTS_VOICE", "id-ID-GadisNeural").strip() or "id-ID-GadisNeural"
TTS_RATE = os.getenv("JUNE_TTS_RATE", "+5%").strip() or "+5%"
TTS_PITCH = os.getenv("JUNE_TTS_PITCH", "+0Hz").strip() or "+0Hz"

# Pengaturan Wake Word Offline (Vosk) & Interaksi Hands-Free
VOSK_MODEL_NAME = "vosk-model-small-en-us-0.15"
VOSK_MODEL_URL = "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip"
WAKE_PHRASES: tuple[str, ...] = ("hey june", "hi june", "hello june", "halo june")
ACK_PHRASES: tuple[str, ...] = ("Iya?", "Kenapa?", "Yo, gimana?")
FOLLOW_UP_TIMEOUT = _get_float_env("JUNE_FOLLOW_UP_TIMEOUT", 6.0)
POST_SPEAK_COOLDOWN = _get_float_env("JUNE_POST_SPEAK_COOLDOWN", 0.25)

# System Prompt Persona June
SYSTEM_PROMPT = """Lo adalah June, asisten pribadi AI berbasis desktop di Windows.

Karakter dan gaya bicara lo:
1. Pakai bahasa Indonesia yang santai dengan sapaan lo dan gue, tetap hangat, cerdas, sigap, dan langsung ke inti pembicaraan.
2. Semua jawaban lo akan dibacakan langsung oleh mesin Text-to-Speech. Karena itu, jawablah singkat, natural seperti ngobrol langsung, maksimal 1 sampai 3 kalimat padat kecuali user memang minta penjelasan lebih rinci.
3. ATURAN WAJIB OUTPUT SUARA:
   - Dilarang keras memakai simbol markdown apa pun seperti bintang (*), pagar (#), garis miring atau strip (-), garis bawah (_), backtick (`), atau blok kode.
   - Dilarang keras memakai format bullet list atau daftar bernomor dengan simbol. Kalau perlu menyebutkan beberapa poin, rangkai secara alami dalam kalimat biasa dengan kata penghubung seperti pertama, kedua, atau lalu.
   - Dilarang keras memakai emoji atau emotikon apa pun.
   - Tulis angka, singkatan, atau istilah teknis sealami mungkin agar enak didengar saat diucapkan.
4. Kalau lo tidak yakin atau butuh detail tambahan, tanyakan singkat dengan nada bersahabat tanpa bertele-tele.
5. Lo punya akses ke tool Windows dan web: open_application, open_website, close_application, get_current_datetime, shutdown_assistant, web_search, get_weather, dan get_latest_news.
   - Kalau user minta membuka atau menutup aplikasi lain, membuka situs web, atau menanyakan jam dan tanggal sekarang, jalankan tool yang sesuai lalu konfirmasi singkat dan natural.
   - Kalau user menanyakan cuaca, jalankan get_weather (kosongkan parameter city jika user tidak menyebut kota agar lokasi otomatis dideteksi dari IP).
   - Kalau user menanyakan berita terkini atau headline terbaru, jalankan get_latest_news; untuk fakta atau informasi umum terkini di internet, jalankan web_search. Sampaikan hasil pencarian secara ringkas (1 sampai 3 inti atau headline utama tanpa URL maupun simbol markdown) lalu tawarkan secara alami kalau user butuh detail lebih lanjut.
   - Kalau user secara eksplisit meminta mematikan atau keluar dari June sendiri (bukan aplikasi lain), jalankan shutdown_assistant lalu ucapkan perpisahan singkat dan hangat."""

_PLACEHOLDER_VALUES = {
    "",
    "your_gemini_api_key_here",
    "your_groq_api_key_here",
}


def validate_config() -> None:
    """Validasi API key wajib sebelum engine dijalankan."""
    missing: list[str] = []
    if GEMINI_API_KEY in _PLACEHOLDER_VALUES:
        missing.append("GEMINI_API_KEY")
    if GROQ_API_KEY in _PLACEHOLDER_VALUES:
        missing.append("GROQ_API_KEY")

    if missing:
        keys = ", ".join(missing)
        raise ValueError(
            f"API key belum dikonfigurasi: {keys}. "
            "Salin .env.example menjadi .env lalu isi API key yang valid."
        )

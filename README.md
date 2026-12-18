# June — Asisten Pribadi AI Desktop (Windows)

**June** adalah asisten pribadi AI berbasis desktop Windows yang dibangun dengan Python. Proyek ini berfokus pada arsitektur *headless* yang modular, berjalan 100% menggunakan layanan Free Tier, dan siap ditambahkan antarmuka visual (UI / system tray) di masa depan tanpa merombak `core` engine.

## Fitur Utama

- **Wake Word Offline — Vosk (`vosk-model-small-en-us-0.15`):** Mode standby 100% lokal dan gratis (tanpa API key tambahan & kuota Groq 0 saat diam). Cukup panggil **"Hey June"**, **"Hai June"**, atau **"Halo June"** — June otomatis menyahut instan pakai audio ter-cache lalu mendengar perintahmu. Model (~39 MB) diunduh otomatis sekali ke `models/`.
- **Jendela Lanjut Obrolan (`6 detik`):** Setelah June menjawab, kamu bisa langsung menyambung obrolan tanpa memanggil nama lagi; jika diam 6 detik, June kembali ke mode standby.
- **Pendengaran (STT) — Groq Whisper (`whisper-large-v3`):** Rekam suara mikrofon dengan deteksi jeda senyap adaptif, kalibrasi noise ruangan, buffer pra-ucap `0.5s`, pemangkasan jeda akhir, normalisasi sinyal, dan *prompt* konteks Bahasa Indonesia.
- **Otak (LLM) — Google Gemini (`gemini-3.1-flash-lite`):** Menggunakan `google-genai` SDK (`chats.create` + `thinking_level="MINIMAL"`) untuk respons cepat dan persona santai (lo/gue) yang bersih dari simbol markdown atau emoji agar natural dibacakan TTS.
- **Suara (TTS) — Edge-TTS (`id-ID-GadisNeural`) + `pygame`:** Sintesis suara Bahasa Indonesia natural secara asinkron dengan pembersihan otomatis file `.mp3` sementara setelah selesai diputar.
- **Memori & Logging:** Menyimpan riwayat percakapan singkat di SQLite (`june_memory.db`) dan mencatat log harian otomatis ke `logs/YYYY-MM-DD.md`.
- **Tool Sistem Windows (`tools/system_ops.py`):**
  - `open_application` — Membuka aplikasi desktop lewat alias populer, Windows Registry `App Paths`, `PATH`, URI terdaftar, serta shortcut Start Menu/Desktop.
  - `open_website` — Membuka situs populer atau URL di browser default.
  - `close_application` — Menutup aplikasi secara aman (`taskkill /IM`) dengan proteksi terhadap proses sistem vital.
  - `get_current_datetime` — Membaca hari, tanggal, dan jam lokal Windows saat ini.
  - `shutdown_assistant` — Mematikan June secara bersih lewat perintah suara (misalnya *"Matikan June"* atau *"Keluar dari program"*).
- **Siap UI:** `JuneEngine` di `core/__init__.py` mengekspos `AssistantState` dan callback (`on_state_change`, `on_user_text`, `on_assistant_text`, `on_error`) tanpa memanggil `print()` di dalam modul `core/`.

## Struktur Folder

```text
june-aspri/
├── .env.example          # Template GEMINI_API_KEY, GROQ_API_KEY, dan opsi konfigurasi
├── .gitignore            # Abaikan venv/, .env, __pycache__/, *.wav, *.mp3, *.db, logs/, models/, cache/
├── LICENSE               # Lisensi MIT
├── README.md             # Dokumentasi proyek
├── requirements.txt      # Daftar dependency Python
├── main.py               # Entry point CLI headless
├── core/
│   ├── __init__.py       # Facade JuneEngine & enum AssistantState
│   ├── config.py         # Load env, konstanta model/audio, dan system prompt June
│   ├── wakeword.py       # Deteksi wake word offline via Vosk
│   ├── ear.py            # Rekam audio mikrofon + praproses + Groq Whisper STT
│   ├── brain.py          # Integrasi Google Gemini API + riwayat percakapan
│   ├── mouth.py          # Async Edge-TTS + cache sahutan instan + playback pygame
│   └── memory.py         # SQLite (june_memory.db) + log harian Markdown
└── tools/
    ├── __init__.py       # Registry tool modular untuk Gemini
    └── system_ops.py     # Tool buka/tutup aplikasi, website, dan cek waktu
```

## Instalasi & Setup (Windows PowerShell)

Pastikan **Python 3.10+** sudah terpasang, lalu jalankan:

```powershell
git clone https://github.com/RafiRizqi/june-aspri.git
cd june-aspri
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

> **Catatan:** Jika `.\venv\Scripts\Activate.ps1` diblokir oleh Execution Policy PowerShell, jalankan sekali:
> ```powershell
> Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
> ```

Isi API key Free Tier di file `.env`:
- **`GEMINI_API_KEY`** — dapatkan di [Google AI Studio](https://aistudio.google.com/apikey)
- **`GROQ_API_KEY`** — dapatkan di [Groq Console](https://console.groq.com/keys)

Variabel opsional seperti `JUNE_GEMINI_MODEL`, `JUNE_STT_MODEL`, `JUNE_TTS_VOICE`, `JUNE_TTS_RATE`, dan parameter VAD mikrofon dapat disesuaikan mengikuti contoh di `.env.example`.

## Cara Menjalankan

```powershell
# Default: Mode wake word hands-free (panggil "Hey June" / "Hai June" / "Halo June")
python main.py

# Mode tekan Enter sebelum bicara (push-to-trigger)
python main.py --ptt

# Mode suara berkelanjutan tanpa wake word
python main.py --continuous

# Mode input teks lewat terminal (tetap dijawab dengan suara)
python main.py --text

# Nonaktifkan output suara TTS (hanya teks)
python main.py --text --silent

# Lihat daftar mikrofon yang terdeteksi
python main.py --list-devices
```

Untuk mematikan June, cukup tekan **`Ctrl + C`** di terminal atau ucapkan perintah suara seperti *"Matikan June"* / *"Keluar dari program"*.

## Lisensi

Proyek ini dirilis di bawah lisensi [MIT](LICENSE).

"""Tool operasi sistem Windows untuk membuka/menutup aplikasi, website, dan cek waktu."""

from __future__ import annotations

import difflib
import os
import shutil
import subprocess
import threading
import webbrowser
import winreg
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from tools import default_registry

_shutdown_event = threading.Event()


def is_shutdown_requested() -> bool:
    """Periksa apakah user telah meminta untuk mematikan June lewat perintah suara."""
    return _shutdown_event.is_set()


def clear_shutdown_request() -> None:
    """Reset status permintaan shutdown (misalnya saat engine baru dijalankan)."""
    _shutdown_event.clear()

_DETACHED_FLAGS = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
    subprocess, "CREATE_NEW_PROCESS_GROUP", 0
)

_PROTECTED_PROCESSES = {
    "explorer.exe",
    "csrss.exe",
    "svchost.exe",
    "lsass.exe",
    "winlogon.exe",
    "wininit.exe",
    "smss.exe",
    "dwm.exe",
    "system",
    "python.exe",
    "pythonw.exe",
}

# Pemetaan alias Bahasa Indonesia/Inggris -> daftar kandidat (jenis, target)
_APP_ALIASES: dict[str, list[tuple[str, str]]] = {
    "chrome": [("exe", "chrome.exe")],
    "google chrome": [("exe", "chrome.exe")],
    "browser": [("exe", "chrome.exe"), ("exe", "msedge.exe")],
    "edge": [("exe", "msedge.exe")],
    "microsoft edge": [("exe", "msedge.exe")],
    "firefox": [("exe", "firefox.exe")],
    "mozilla firefox": [("exe", "firefox.exe")],
    "notepad": [("exe", "notepad.exe")],
    "catatan": [("exe", "notepad.exe")],
    "calc": [("exe", "calc.exe")],
    "calculator": [("exe", "calc.exe")],
    "kalkulator": [("exe", "calc.exe")],
    "explorer": [("exe", "explorer.exe")],
    "file explorer": [("exe", "explorer.exe")],
    "paint": [("exe", "mspaint.exe")],
    "cmd": [("exe", "cmd.exe")],
    "command prompt": [("exe", "cmd.exe")],
    "powershell": [("exe", "powershell.exe")],
    "terminal": [("exe", "wt.exe"), ("exe", "powershell.exe")],
    "windows terminal": [("exe", "wt.exe")],
    "task manager": [("exe", "taskmgr.exe")],
    "settings": [("uri", "ms-settings:")],
    "pengaturan": [("uri", "ms-settings:")],
    "vscode": [("exe", "Code.exe")],
    "vs code": [("exe", "Code.exe")],
    "visual studio code": [("exe", "Code.exe")],
    "word": [("exe", "WINWORD.EXE")],
    "microsoft word": [("exe", "WINWORD.EXE")],
    "excel": [("exe", "EXCEL.EXE")],
    "microsoft excel": [("exe", "EXCEL.EXE")],
    "powerpoint": [("exe", "POWERPNT.EXE")],
    "ppt": [("exe", "POWERPNT.EXE")],
    "spotify": [("exe", "Spotify.exe"), ("uri", "spotify:")],
    "whatsapp": [("uri", "whatsapp:"), ("exe", "WhatsApp.exe")],
    "wa": [("uri", "whatsapp:"), ("exe", "WhatsApp.exe")],
    "discord": [("exe", "Discord.exe"), ("exe", "Update.exe")],
    "telegram": [("exe", "Telegram.exe")],
    "steam": [("exe", "steam.exe"), ("uri", "steam:")],
    "zoom": [("exe", "Zoom.exe")],
    "obs": [("exe", "obs64.exe")],
    "obs studio": [("exe", "obs64.exe")],
    "vlc": [("exe", "vlc.exe")],
    "snipping tool": [("exe", "SnippingTool.exe"), ("uri", "ms-screenclip:")],
}

_SITE_ALIASES: dict[str, str] = {
    "youtube": "https://www.youtube.com",
    "google": "https://www.google.com",
    "gmail": "https://mail.google.com",
    "github": "https://github.com",
    "chatgpt": "https://chatgpt.com",
    "whatsapp web": "https://web.whatsapp.com",
    "instagram": "https://www.instagram.com",
    "tiktok": "https://www.tiktok.com",
    "maps": "https://maps.google.com",
    "google maps": "https://maps.google.com",
    "x": "https://x.com",
    "twitter": "https://x.com",
}

_EXCLUDED_SHORTCUT_WORDS = ("uninstall", "readme", "help", "license", "release notes")

_HARI_ID = ("Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu")
_BULAN_ID = (
    "",
    "Januari",
    "Februari",
    "Maret",
    "April",
    "Mei",
    "Juni",
    "Juli",
    "Agustus",
    "September",
    "Oktober",
    "November",
    "Desember",
)


def _lookup_app_path_registry(exe_name: str) -> str | None:
    """Cari path executable di Windows Registry App Paths (HKLM dan HKCU)."""
    subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}"
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(root, subkey) as key:
                value, _ = winreg.QueryValueEx(key, None)
        except OSError:
            continue
        if isinstance(value, str):
            cleaned = value.strip().strip('"')
            if cleaned and Path(cleaned).exists():
                return cleaned
    return None


def _is_uri_scheme_registered(uri: str) -> bool:
    """Pastikan skema URI (misalnya spotify: atau ms-settings:) terdaftar di HKCR."""
    scheme = uri.split(":", 1)[0].strip()
    if not scheme:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, scheme):
            return True
    except OSError:
        return False


def _resolve_executable(exe_name: str) -> str | None:
    """Cari executable lewat Registry App Paths atau PATH."""
    reg_path = _lookup_app_path_registry(exe_name)
    if reg_path:
        return reg_path
    return shutil.which(exe_name)


def _scan_shortcuts() -> dict[str, Path]:
    """Kumpulkan shortcut .lnk dari Start Menu dan Desktop."""
    roots: list[Path] = []
    for env_var, rel in (
        ("ProgramData", r"Microsoft\Windows\Start Menu\Programs"),
        ("APPDATA", r"Microsoft\Windows\Start Menu\Programs"),
        ("USERPROFILE", "Desktop"),
    ):
        base = os.environ.get(env_var)
        if base:
            candidate = Path(base) / rel
            if candidate.exists():
                roots.append(candidate)

    shortcuts: dict[str, Path] = {}
    for root in roots:
        for lnk in root.rglob("*.lnk"):
            stem_lower = lnk.stem.strip().lower()
            if not stem_lower or any(bad in stem_lower for bad in _EXCLUDED_SHORTCUT_WORDS):
                continue
            shortcuts.setdefault(stem_lower, lnk)
    return shortcuts


def _resolve_application(app_name: str) -> tuple[str, str] | None:
    """Cari target aplikasi Windows menggunakan alias, registry, PATH, URI, dan Start Menu."""
    query = app_name.strip().lower()
    if not query:
        return None

    # Tier 1-3: Pemetaan alias populer + Registry App Paths + PATH + URI terdaftar
    candidates = list(_APP_ALIASES.get(query, []))
    if not candidates:
        exe_guess = query if query.endswith(".exe") else f"{query}.exe"
        candidates.append(("exe", exe_guess))

    for kind, target in candidates:
        if kind == "exe":
            resolved = _resolve_executable(target)
            if resolved:
                return ("exe", resolved)
        elif kind == "uri" and _is_uri_scheme_registered(target):
            return ("uri", target)

    # Tier 4: Pindai shortcut Start Menu dan Desktop (.lnk)
    shortcuts = _scan_shortcuts()
    if query in shortcuts:
        return ("file", str(shortcuts[query]))

    substring_matches = [name for name in shortcuts if query in name]
    if substring_matches:
        best = min(substring_matches, key=len)
        return ("file", str(shortcuts[best]))

    close = difflib.get_close_matches(query, list(shortcuts.keys()), n=1, cutoff=0.65)
    if close:
        return ("file", str(shortcuts[close[0]]))

    return None


@default_registry.register
def open_application(app_name: str) -> str:
    """Membuka aplikasi desktop di Windows berdasarkan nama aplikasinya.

    Args:
        app_name: Nama aplikasi seperti Chrome, Notepad, Kalkulator, Spotify,
            WhatsApp, VS Code, Explorer, Word, Excel, atau aplikasi Start Menu lainnya.
    """
    resolved = _resolve_application(app_name)
    if resolved is None:
        return f"Aplikasi {app_name} tidak ditemukan di sistem Windows ini."

    kind, target = resolved
    try:
        if kind == "exe":
            subprocess.Popen([target], creationflags=_DETACHED_FLAGS)
        else:
            os.startfile(target)  # noqa: S606 - target telah tervalidasi dari shortcut/URI terdaftar
    except OSError as exc:
        return f"Gagal membuka {app_name}: {exc}"

    return f"Aplikasi {app_name} berhasil dibuka."


@default_registry.register
def open_website(site_or_url: str) -> str:
    """Membuka situs web atau URL di browser default Windows.

    Args:
        site_or_url: Nama situs populer seperti YouTube, Google, Gmail, GitHub,
            ChatGPT, atau alamat domain/URL lengkap.
    """
    raw = site_or_url.strip()
    if not raw:
        return "Alamat situs tidak boleh kosong."

    lowered = raw.lower()
    if lowered in _SITE_ALIASES:
        url = _SITE_ALIASES[lowered]
    elif "://" in raw:
        url = raw
    elif "." in raw and " " not in raw:
        url = f"https://{raw}"
    else:
        return f"Format situs {site_or_url} tidak dikenali sebagai URL yang valid."

    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return f"URL {url} tidak valid atau skema tidak didukung."

    opened = webbrowser.open(url)
    if not opened:
        return f"Browser gagal membuka {url}."
    return f"Situs {url} berhasil dibuka di browser."


@default_registry.register
def close_application(app_name: str) -> str:
    """Menutup aplikasi Windows secara aman berdasarkan nama aplikasinya.

    Args:
        app_name: Nama aplikasi yang ingin ditutup, misalnya Notepad, Chrome, atau Spotify.
    """
    query = app_name.strip().lower()
    if not query:
        return "Nama aplikasi tidak boleh kosong."

    exe_name: str | None = None
    for kind, target in _APP_ALIASES.get(query, []):
        if kind == "exe":
            exe_name = Path(target).name
            break

    if exe_name is None:
        exe_name = query if query.endswith(".exe") else f"{query}.exe"

    if exe_name.lower() in _PROTECTED_PROCESSES:
        return f"Proses {exe_name} dilindungi sistem dan tidak boleh ditutup."

    result = subprocess.run(
        ["taskkill", "/IM", exe_name],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode == 0:
        return f"Aplikasi {app_name} berhasil ditutup."

    stderr = (result.stderr or result.stdout or "").strip()
    return f"Aplikasi {app_name} tidak sedang berjalan atau gagal ditutup ({stderr})."


@default_registry.register
def get_current_datetime() -> str:
    """Mengambil hari, tanggal, dan jam lokal Windows saat ini."""
    now = datetime.now()
    hari = _HARI_ID[now.weekday()]
    bulan = _BULAN_ID[now.month]
    return f"Sekarang hari {hari}, {now.day} {bulan} {now.year}, jam {now.strftime('%H:%M')}."


@default_registry.register
def shutdown_assistant() -> str:
    """Mematikan program asisten June sendiri secara aman.

    HANYA panggil tool ini jika user secara eksplisit meminta untuk mematikan,
    menonaktifkan, atau keluar dari June/program asisten ini sendiri (misalnya
    "matikan June", "matiin program ini", atau "tidur dulu, keluar"). JANGAN
    panggil tool ini jika user hanya meminta menutup aplikasi lain seperti Chrome,
    Notepad, atau Spotify.
    """
    _shutdown_event.set()
    return (
        "Permintaan mematikan June diterima. "
        "Ucapkan perpisahan singkat dan hangat sebelum aplikasi ditutup."
    )

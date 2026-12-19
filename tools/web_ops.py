"""Tool pencarian web, cuaca real-time (Open-Meteo), dan berita Indonesia terbaru."""

from __future__ import annotations

import logging
import time

import requests
from ddgs import DDGS

from tools import default_registry

logger = logging.getLogger(__name__)

_REQUEST_TIMEOUT = 8.0
_IP_GEO_CACHE_TTL = 900.0
_ip_geo_cache: tuple[float, tuple[str, float, float]] | None = None

_WMO_WEATHER_ID: dict[int, str] = {
    0: "cerah",
    1: "cerah berawan",
    2: "berawan sebagian",
    3: "mendung",
    45: "berkabut",
    48: "berkabut tebal",
    51: "gerimis ringan",
    53: "gerimis sedang",
    55: "gerimis lebat",
    56: "gerimis dingin ringan",
    57: "gerimis dingin lebat",
    61: "hujan ringan",
    63: "hujan sedang",
    65: "hujan lebat",
    66: "hujan dingin ringan",
    67: "hujan dingin lebat",
    71: "salju ringan",
    73: "salju sedang",
    75: "salju lebat",
    77: "butiran salju",
    80: "hujan lokal ringan",
    81: "hujan lokal sedang",
    82: "hujan lokal sangat lebat",
    85: "hujan salju ringan",
    86: "hujan salju lebat",
    95: "badai petir",
    96: "badai petir disertai hujan es ringan",
    99: "badai petir disertai hujan es lebat",
}


def _truncate(text: str, max_len: int = 220) -> str:
    cleaned = " ".join(text.split())
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 3].rsplit(" ", 1)[0] + "..."


def _detect_location_from_ip() -> tuple[str, float, float] | None:
    """Deteksi kota dan koordinat pengguna secara otomatis dari IP (cache 15 menit)."""
    global _ip_geo_cache
    now = time.monotonic()
    if _ip_geo_cache is not None and (now - _ip_geo_cache[0]) < _IP_GEO_CACHE_TTL:
        return _ip_geo_cache[1]

    # Sumber utama: ipwho.is (HTTPS, tanpa API key)
    try:
        resp = requests.get("https://ipwho.is/", timeout=_REQUEST_TIMEOUT)
        resp.raise_for_status()
        data = resp.json()
        if data.get("success") is True and "latitude" in data and "longitude" in data:
            city = str(data.get("city") or data.get("region") or "lokasimu")
            coords = (city, float(data["latitude"]), float(data["longitude"]))
            _ip_geo_cache = (now, coords)
            return coords
    except Exception as exc:
        logger.debug("ipwho.is gagal: %s", exc)

    # Fallback: ip-api.com
    try:
        resp = requests.get("http://ip-api.com/json/", timeout=_REQUEST_TIMEOUT)
        resp.raise_for_status()
        data = resp.json()
        if data.get("status") == "success" and "lat" in data and "lon" in data:
            city = str(data.get("city") or data.get("regionName") or "lokasimu")
            coords = (city, float(data["lat"]), float(data["lon"]))
            _ip_geo_cache = (now, coords)
            return coords
    except Exception as exc:
        logger.debug("ip-api.com gagal: %s", exc)

    return None


def _geocode_city(city: str) -> tuple[str, float, float] | None:
    """Cari koordinat kota menggunakan Open-Meteo Geocoding API."""
    try:
        resp = requests.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": city, "count": 1, "language": "id", "format": "json"},
            timeout=_REQUEST_TIMEOUT,
        )
        resp.raise_for_status()
        results = resp.json().get("results") or []
        if not results:
            return None
        top = results[0]
        name = str(top.get("name") or city)
        admin = str(top.get("admin1") or "").strip()
        display = f"{name}, {admin}" if admin and admin.lower() != name.lower() else name
        return display, float(top["latitude"]), float(top["longitude"])
    except Exception as exc:
        logger.debug("Geocoding kota %s gagal: %s", city, exc)
        return None


@default_registry.register
def web_search(query: str) -> str:
    """Mencari informasi atau fakta terkini di web menggunakan DuckDuckGo.

    Args:
        query: Kata kunci atau pertanyaan yang ingin dicari di internet.
    """
    cleaned_query = query.strip()
    if not cleaned_query:
        return "Kata kunci pencarian tidak boleh kosong."

    try:
        with DDGS() as ddgs:
            results = list(ddgs.text(cleaned_query, region="id-id", max_results=4))
            if not results:
                results = list(ddgs.text(cleaned_query, region="wt-wt", max_results=4))
    except Exception as exc:
        logger.warning("web_search gagal untuk %r: %s", cleaned_query, exc)
        return f"Maaf, pencarian web sedang bermasalah: {exc}"

    if not results:
        return f"Tidak ditemukan hasil pencarian web untuk {cleaned_query}."

    lines: list[str] = []
    for item in results[:4]:
        title = _truncate(str(item.get("title") or ""), 120)
        body = _truncate(str(item.get("body") or ""), 220)
        if title and body:
            lines.append(f"{title}: {body}")
        elif title or body:
            lines.append(title or body)

    return "\n".join(lines) if lines else f"Tidak ada ringkasan hasil untuk {cleaned_query}."


@default_registry.register
def get_weather(city: str = "") -> str:
    """Mengambil kondisi cuaca real-time dan prakiraan hari ini via Open-Meteo.

    Args:
        city: Nama kota (misalnya 'Depok', 'Bandung', 'Jakarta'). Kosongkan jika
            user tidak menyebut kota agar lokasi dideteksi otomatis dari IP.
    """
    cleaned_city = city.strip()
    if cleaned_city:
        resolved = _geocode_city(cleaned_city)
        if resolved is None:
            return f"Kota {cleaned_city} tidak ditemukan atau layanan lokasi sedang bermasalah."
    else:
        resolved = _detect_location_from_ip()
        if resolved is None:
            return "Lokasi otomatis dari IP tidak berhasil dideteksi. Sebutkan nama kotanya ya."

    location_name, lat, lon = resolved
    try:
        resp = requests.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": lat,
                "longitude": lon,
                "current": "temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m",
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                "timezone": "auto",
                "forecast_days": 1,
            },
            timeout=_REQUEST_TIMEOUT,
        )
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        logger.warning("Open-Meteo gagal untuk %s: %s", location_name, exc)
        return f"Gagal mengambil data cuaca untuk {location_name}: {exc}"

    current = data.get("current") or {}
    daily = data.get("daily") or {}

    code = int(current.get("weather_code", -1))
    condition = _WMO_WEATHER_ID.get(code, "kondisi tidak diketahui")
    temp = current.get("temperature_2m")
    feels = current.get("apparent_temperature")
    humidity = current.get("relative_humidity_2m")
    wind = current.get("wind_speed_10m")

    t_max = (daily.get("temperature_2m_max") or [None])[0]
    t_min = (daily.get("temperature_2m_min") or [None])[0]
    rain_prob = (daily.get("precipitation_probability_max") or [None])[0]

    parts = [f"Cuaca di {location_name} saat ini {condition}."]
    if temp is not None:
        temp_text = f"Suhu {round(float(temp))} derajat Celsius"
        if feels is not None:
            temp_text += f", terasa seperti {round(float(feels))} derajat"
        parts.append(temp_text + ".")
    if humidity is not None and wind is not None:
        parts.append(f"Kelembapan {int(humidity)} persen, angin {round(float(wind))} km per jam.")
    if t_min is not None and t_max is not None:
        parts.append(f"Rentang suhu hari ini {round(float(t_min))} sampai {round(float(t_max))} derajat Celsius.")
    if rain_prob is not None:
        parts.append(f"Peluang hujan hari ini sekitar {int(rain_prob)} persen.")

    return " ".join(parts)


@default_registry.register
def get_latest_news(topic: str = "") -> str:
    """Mengambil headline berita Indonesia terbaru menggunakan DuckDuckGo News.

    Args:
        topic: Topik berita opsional (misalnya 'teknologi', 'sepak bola', 'ekonomi').
            Kosongkan untuk berita umum Indonesia hari ini.
    """
    query = topic.strip() or "berita terbaru Indonesia"
    results: list[dict[str, object]] = []
    try:
        with DDGS() as ddgs:
            results = list(ddgs.news(query, region="id-id", timelimit="d", max_results=5))
            if not results:
                results = list(ddgs.news(query, region="id-id", timelimit="w", max_results=5))
            if not results:
                results = list(ddgs.text(query, region="id-id", max_results=4))
    except Exception as exc:
        logger.warning("get_latest_news gagal untuk %r: %s", query, exc)
        return f"Maaf, berita terbaru sedang tidak bisa diambil: {exc}"

    if not results:
        return f"Belum ada berita terbaru yang ditemukan untuk {query}."

    lines: list[str] = []
    for item in results[:4]:
        title = _truncate(str(item.get("title") or ""), 130)
        source = str(item.get("source") or "").strip()
        snippet = _truncate(str(item.get("body") or ""), 160)
        header = f"{title} ({source})" if source and title else title
        if header and snippet:
            lines.append(f"{header}: {snippet}")
        elif header or snippet:
            lines.append(header or snippet)

    return "\n".join(lines) if lines else f"Belum ada ringkasan berita untuk {query}."

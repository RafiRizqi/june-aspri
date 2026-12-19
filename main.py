"""Entry point CLI headless untuk asisten pribadi AI June."""

from __future__ import annotations

import argparse
import logging
import sys

from core import AssistantState, Ear, JuneEngine, validate_config
from tools import clear_shutdown_request, get_registered_tools, is_shutdown_requested

_STATE_LABELS = {
    AssistantState.STANDBY: "[June] Standby — panggil 'Hey June', 'Hai June', atau 'Halo June'...",
    AssistantState.LISTENING: "[June] Mendengarkan...",
    AssistantState.TRANSCRIBING: "[June] Mengubah suara ke teks...",
    AssistantState.THINKING: "[June] Lagi mikir...",
    AssistantState.SPEAKING: "[June] Berbicara...",
}


def _configure_logging(debug: bool) -> None:
    level = logging.DEBUG if debug else logging.WARNING
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="June - Asisten Pribadi AI Desktop Headless (Free Tier)"
    )
    parser.add_argument(
        "--ptt",
        action="store_true",
        help="Mode tekan Enter setiap giliran sebelum bicara (push-to-trigger).",
    )
    parser.add_argument(
        "--continuous",
        action="store_true",
        help="Mode suara berkelanjutan tanpa wake word dan tanpa menekan Enter.",
    )
    parser.add_argument(
        "--text",
        action="store_true",
        help="Mode input teks lewat terminal (tetap bersuara kecuali --silent dipakai).",
    )
    parser.add_argument(
        "--silent",
        action="store_true",
        help="Nonaktifkan output suara TTS (hanya tampilkan teks di terminal).",
    )
    parser.add_argument(
        "--list-devices",
        action="store_true",
        help="Tampilkan daftar mikrofon yang terdeteksi lalu keluar.",
    )
    parser.add_argument(
        "--mic-test",
        action="store_true",
        help="Rekam satu kalimat uji mikrofon dan tampilkan hasil STT beserta metrik kepercayaan.",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Aktifkan log debug detail.",
    )
    return parser


def _print_input_devices() -> None:
    devices = Ear.list_input_devices()
    if not devices:
        print("Tidak ada mikrofon input yang terdeteksi.")
        return

    print("Daftar mikrofon yang tersedia:")
    for dev in devices:
        api = f" [{dev['hostapi']}]" if dev.get("hostapi") else ""
        print(
            f"  [{dev['index']}] {dev['name']}{api} "
            f"(channel: {dev['channels']}, sample rate: {int(dev['default_samplerate'])} Hz)"
        )


def _run_mic_test() -> int:
    try:
        validate_config()
    except ValueError as exc:
        print(f"Konfigurasi belum siap: {exc}", file=sys.stderr)
        return 1

    ear = Ear()
    _, capture_rate, label = ear.get_capture_info()
    print(f"Device aktif : {label}")
    print(f"Sample rate  : {capture_rate} Hz -> di-resample ke {ear.sample_rate} Hz")
    print(f"Model STT    : {ear.model} (bahasa: {ear.language})")
    print("\nSilakan ucapkan satu kalimat uji setelah ini...")

    audio_path = ear.record_audio(on_speech_start=lambda: print("[Mikrofon] Suara terdeteksi, merekam..."))
    if audio_path is None:
        print("[Mikrofon] Tidak ada suara yang cukup jelas terdeteksi.")
        return 1

    print("[STT] Mengirim ke Groq Whisper...")
    text, metrics = ear.transcribe_with_metrics(audio_path, cleanup=True)
    print(f"Transkrip    : {text or '(kosong / terfilter sebagai noise)'}")
    print(
        f"Metrik       : no_speech_prob={metrics['no_speech_prob']}, "
        f"avg_logprob={metrics['avg_logprob']}, "
        f"segments={int(metrics['segments_kept'])}/{int(metrics['segments_total'])}"
    )
    return 0


def _on_state_change(state: AssistantState) -> None:
    label = _STATE_LABELS.get(state)
    if label:
        print(label)


def _on_wake_word(phrase: str) -> None:
    print(f"[June] Terpanggil ({phrase})!")


def _on_user_text(text: str) -> None:
    print(f"Lo   : {text}")


def _on_assistant_text(text: str) -> None:
    print(f"June : {text}")


def _on_error(exc: Exception) -> None:
    print(f"[Error] {exc}", file=sys.stderr)


def _run_text_loop(engine: JuneEngine, speak: bool) -> None:
    print("Mode teks aktif. Ketik pesan lalu Enter ('exit' atau 'q' untuk keluar).")
    while True:
        user_input = input("\nLo > ").strip()
        if not user_input:
            continue
        if user_input.lower() in {"exit", "quit", "q"}:
            break
        try:
            engine.process_text(user_input, speak=speak)
        except Exception:
            continue
        if engine.should_shutdown:
            break


def _run_wake_word_loop(engine: JuneEngine, speak: bool) -> None:
    print("Menyiapkan mode wake word offline...")
    engine.ensure_wake_word_ready(speak=speak, on_status=print)
    print(
        "Mode wake word aktif. Panggil 'Hey June', 'Hai June', atau 'Halo June'. "
        "Bilang 'Matikan June' atau tekan Ctrl+C untuk berhenti."
    )

    while not engine.should_shutdown:
        try:
            keep_running = engine.run_wake_session(speak=speak)
            if not keep_running or engine.should_shutdown:
                break
        except Exception:
            continue


def _run_voice_loop(engine: JuneEngine, continuous: bool, speak: bool) -> None:
    if continuous:
        print("Mode suara berkelanjutan aktif. Bilang 'Matikan June' atau tekan Ctrl+C untuk berhenti.")
    else:
        print("Mode suara aktif. Tekan Enter untuk bicara, atau ketik 'q' lalu Enter untuk keluar.")

    while not engine.should_shutdown:
        if not continuous:
            cmd = input("\nTekan [Enter] untuk bicara (atau 'q' untuk keluar): ").strip().lower()
            if cmd in {"q", "quit", "exit"}:
                break

        try:
            result = engine.listen_and_respond(speak=speak)
            if engine.should_shutdown:
                break
            if result is None and not continuous:
                print("[June] Tidak ada suara yang terdeteksi. Coba lagi ya.")
        except Exception:
            if not continuous:
                continue


def main() -> int:
    parser = _build_arg_parser()
    args = parser.parse_args()
    _configure_logging(debug=args.debug)

    if args.list_devices:
        _print_input_devices()
        return 0

    if args.mic_test:
        return _run_mic_test()

    try:
        validate_config()
    except ValueError as exc:
        print(f"Konfigurasi belum siap: {exc}", file=sys.stderr)
        return 1

    clear_shutdown_request()

    engine = JuneEngine(
        tools=get_registered_tools(),
        shutdown_check=is_shutdown_requested,
        on_state_change=_on_state_change,
        on_wake_word=_on_wake_word,
        on_user_text=None if args.text else _on_user_text,
        on_assistant_text=_on_assistant_text,
        on_error=_on_error,
    )

    speak = not args.silent
    try:
        if args.text:
            _run_text_loop(engine=engine, speak=speak)
        elif args.ptt:
            _run_voice_loop(engine=engine, continuous=False, speak=speak)
        elif args.continuous:
            _run_voice_loop(engine=engine, continuous=True, speak=speak)
        else:
            _run_wake_word_loop(engine=engine, speak=speak)
        if engine.should_shutdown:
            print("\nJune dimatikan. Sampai ketemu lagi!")
    except KeyboardInterrupt:
        print("\nJune dimatikan. Sampai ketemu lagi!")
    finally:
        engine.shutdown()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

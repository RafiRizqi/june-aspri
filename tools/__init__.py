"""Placeholder modular untuk tools fase berikutnya (reminder dan operasi sistem Windows).

Pada fase berikutnya, setiap modul tool (misalnya ``tools/reminders.py`` atau
``tools/system_ops.py``) dapat mendaftarkan fungsi Python bertipe anotasi jelas ke
``default_registry`` agar langsung terbaca oleh ``Brain(tools=get_registered_tools())``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

F = TypeVar("F", bound=Callable[..., object])


class ToolRegistry:
    """Registry sederhana untuk mendaftarkan callable tool yang siap dipakai Gemini."""

    def __init__(self) -> None:
        self._tools: dict[str, Callable[..., object]] = {}

    def register(self, func: F) -> F:
        """Daftarkan fungsi sebagai tool asisten."""
        self._tools[func.__name__] = func
        return func

    def get_tools(self) -> list[Callable[..., object]]:
        """Ambil daftar fungsi tool yang sudah terdaftar."""
        return list(self._tools.values())

    def list_names(self) -> list[str]:
        """Ambil daftar nama tool yang sudah terdaftar."""
        return list(self._tools.keys())


default_registry = ToolRegistry()

# Muat seluruh modul tool bawaan agar otomatis terdaftar di default_registry
from tools import system_ops as _system_ops  # noqa: E402, F401
from tools import web_ops as _web_ops  # noqa: E402, F401
from tools.system_ops import clear_shutdown_request, is_shutdown_requested  # noqa: E402


def get_registered_tools() -> list[Callable[..., object]]:
    """Kembalikan seluruh tool aktif untuk disuntikkan ke ``Brain``."""
    return default_registry.get_tools()


__all__ = [
    "ToolRegistry",
    "clear_shutdown_request",
    "default_registry",
    "get_registered_tools",
    "is_shutdown_requested",
]

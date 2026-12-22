"""Optional C++20 acceleration for deterministic terrain and ecology kernels.

The Python implementation is the reference and remains available whenever the
compiled extension is absent.  Set ``YAM_NATIVE=0`` to force the pure-Python
path.  Set ``YAM_NATIVE=1`` to require native acceleration and fail loudly at
import time if the extension cannot be loaded.
"""

from __future__ import annotations

import importlib
import os
from typing import Any

_DISABLE_VALUES = {"0", "false", "off", "no", "pure", "python"}
_REQUIRE_VALUES = {"1", "true", "on", "yes", "require"}


def _load_backend() -> tuple[Any | None, str | None]:
    requested = os.environ.get("YAM_NATIVE", "auto").strip().lower()
    if requested in _DISABLE_VALUES:
        return None, "disabled by YAM_NATIVE"
    try:
        backend = importlib.import_module("adventure.native._native")
    except Exception as exc:  # ImportError, OSError (missing DLL), ABI errors
        message = f"{type(exc).__name__}: {exc}"
        if requested in _REQUIRE_VALUES:
            raise ImportError(
                "native acceleration was required by YAM_NATIVE but could not "
                f"be imported: {message}"
            ) from exc
        return None, message
    return backend, None


_backend, _import_error = _load_backend()


def get_backend() -> Any | None:
    """Return the loaded extension module or ``None`` for the Python fallback."""
    return _backend


def is_available() -> bool:
    return _backend is not None


def status() -> dict[str, Any]:
    """Machine-readable runtime diagnostic (also exposed by ecology debug API)."""
    backend = _backend
    return {
        "available": backend is not None,
        "mode": "native" if backend is not None else "python-fallback",
        "version": getattr(backend, "__version__", None),
        "compiler": getattr(backend, "compiler", None),
        "cppStandard": getattr(backend, "cpp_standard", None),
        "importError": _import_error,
    }


__all__ = ["get_backend", "is_available", "status"]

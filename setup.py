"""Build the optional C++20 kernels as ``adventure.native._native``.

The project intentionally keeps the pure-Python implementation as a runtime
fallback.  This file only packages the compiled accelerator; it does not
install or require a specific C++ standard library DLL at runtime.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pybind11
from setuptools import Extension, setup
from setuptools.command.build_ext import build_ext

def _configure_mingw() -> str | None:
    """Put a usable MinGW g++ on PATH for distutils' mingw32 compiler."""
    if os.name != "nt":
        return None
    candidates = [os.environ.get("YAM_GXX"), shutil.which("g++")]
    root = os.environ.get("YAM_MINGW_ROOT")
    if root:
        candidates.append(str(Path(root) / "bin" / "g++.exe"))
    candidates.extend(
        [
            r"E:\develop_language\mingw64\bin\g++.exe",
            r"C:\msys64\mingw64\bin\g++.exe",
        ]
    )
    for candidate in candidates:
        if not candidate:
            continue
        path = Path(candidate)
        if not path.is_file():
            continue
        bin_dir = str(path.resolve().parent)
        current = os.environ.get("PATH", "")
        if bin_dir.lower() not in current.lower().split(os.pathsep):
            os.environ["PATH"] = bin_dir + os.pathsep + current
        return bin_dir
    return None


_MINGW_BIN = _configure_mingw()


class NativeBuildExt(build_ext):
    """Select MinGW on Windows when the default MSVC toolchain is unavailable."""

    def finalize_options(self) -> None:
        super().finalize_options()
        if os.name == "nt" and self.compiler is None and shutil.which("g++"):
            self.compiler = "mingw32"


compile_args = ["-O3", "-std=c++20", "-ffp-contract=off", "-fvisibility=hidden"]
link_args: list[str] = []
if os.name == "nt":
    # Bundle the MinGW C++/GCC/pthread runtime into the extension so the wheel
    # and PyInstaller onedir bundle do not depend on extra DLLs on PATH.
    link_args.extend(
        [
            "-static-libgcc",
            "-static-libstdc++",
            "-Wl,-Bstatic",
            "-lstdc++",
            "-lwinpthread",
            "-Wl,-Bdynamic",
        ]
    )

extension = Extension(
    "adventure.native._native",
    sources=["adventure/native/_native.cpp"],
    include_dirs=[pybind11.get_include()],
    language="c++",
    extra_compile_args=compile_args,
    extra_link_args=link_args,
)

setup(
    ext_modules=[extension],
    cmdclass={"build_ext": NativeBuildExt},
)

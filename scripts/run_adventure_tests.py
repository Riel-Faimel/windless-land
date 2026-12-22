#!/usr/bin/env python3
"""Run Python adventure test modules in parallel, one subprocess per module.

Usage:
    python scripts/run_adventure_tests.py
    python scripts/run_adventure_tests.py adventure.tests.test_api adventure.tests.test_chat
    python scripts/run_adventure_tests.py --pattern "*ecology*"
    python scripts/run_adventure_tests.py --serial

The runner is deliberately dependency-free.  Each module gets its own process,
stdout/stderr are captured to a readable log file, and failures/timeouts are
summarized with the log path.  Exit status is non-zero if any module fails or
times out.
"""

from __future__ import annotations

import argparse
import fnmatch
import os
import signal
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

ROOT = Path(__file__).resolve().parents[1]
TEST_DIRECTORIES = (
    ROOT / "adventure" / "tests",
    ROOT / "adventure" / "terrain" / "tests",
)
DEFAULT_MAX_WORKERS = 8
DEFAULT_TIMEOUT_SECONDS = 600.0
DEFAULT_LOG_ROOT = ROOT / ".cache" / "test-runner"

_ACTIVE_PROCESSES: dict[int, subprocess.Popen[str]] = {}
_ACTIVE_LOCK = threading.Lock()


@dataclass(frozen=True, slots=True)
class TestModule:
    name: str
    short: str
    path: Path


@dataclass(frozen=True, slots=True)
class ModuleResult:
    module: TestModule
    returncode: int
    duration: float
    timed_out: bool
    log_path: Path

    @property
    def passed(self) -> bool:
        return self.returncode == 0 and not self.timed_out


def discover_modules(root: Path = ROOT) -> tuple[TestModule, ...]:
    modules: list[TestModule] = []
    for directory in TEST_DIRECTORIES:
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("test*.py")):
            if path.name.startswith("_"):
                continue
            relative = path.relative_to(root).with_suffix("")
            modules.append(
                TestModule(
                    name=".".join(relative.parts),
                    short=path.stem,
                    path=path,
                )
            )
    modules.sort(key=lambda module: module.name)
    return tuple(modules)


def _matches_pattern(module: TestModule, pattern: str) -> bool:
    needle = pattern.strip().lower()
    if needle == "":
        return False
    candidates = (module.name.lower(), module.short.lower())
    if any(fnmatch.fnmatchcase(candidate, needle) for candidate in candidates):
        return True
    # A bare substring is convenient for quick development selection.
    return needle in module.name.lower()


def select_modules(
    discovered: Sequence[TestModule],
    requested: Sequence[str],
    patterns: Sequence[str],
) -> tuple[TestModule, ...]:
    by_name = {module.name: module for module in discovered}
    by_short: dict[str, list[TestModule]] = {}
    for module in discovered:
        by_short.setdefault(module.short, []).append(module)

    if requested:
        selected: list[TestModule] = []
        seen: set[str] = set()
        for raw_name in requested:
            name = raw_name.strip()
            if name.endswith(".py"):
                name = name[:-3].replace("/", ".").replace("\\", ".")
            module = by_name.get(name)
            if module is None:
                candidates = by_short.get(name, [])
                if len(candidates) == 1:
                    module = candidates[0]
                elif len(candidates) > 1:
                    names = ", ".join(candidate.name for candidate in candidates)
                    raise ValueError(
                        f"short module name {raw_name!r} is ambiguous: {names}"
                    )
            if module is None:
                raise ValueError(f"unknown test module {raw_name!r}")
            if module.name not in seen:
                selected.append(module)
                seen.add(module.name)
    else:
        selected = list(discovered)

    if patterns:
        selected = [
            module
            for module in selected
            if any(_matches_pattern(module, pattern) for pattern in patterns)
        ]
    return tuple(selected)


def _child_environment() -> dict[str, str]:
    environment = os.environ.copy()
    environment["QT_QPA_PLATFORM"] = "offscreen"
    environment["PYTHONIOENCODING"] = "utf-8"
    environment["PYTHONUTF8"] = "1"
    environment["PYTHONUNBUFFERED"] = "1"
    return environment


def _as_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _kill_process_tree(process: subprocess.Popen[str]) -> None:
    if process.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        except (OSError, ProcessLookupError, PermissionError):
            pass
    try:
        process.kill()
    except OSError:
        pass


def _kill_active_processes() -> None:
    with _ACTIVE_LOCK:
        processes = list(_ACTIVE_PROCESSES.values())
    for process in processes:
        _kill_process_tree(process)


def _run_module(
    module: TestModule,
    *,
    timeout: float,
    log_dir: Path,
) -> ModuleResult:
    command = [sys.executable, "-m", "unittest", "-v", module.name]
    log_path = log_dir / f"{module.name}.log"
    started = time.perf_counter()
    stdout = ""
    stderr = ""
    timed_out = False
    returncode = -1
    popen_kwargs: dict[str, object] = {
        "cwd": str(ROOT),
        "env": _child_environment(),
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
    else:
        popen_kwargs["start_new_session"] = True

    process: subprocess.Popen[str] | None = None
    try:
        process = subprocess.Popen(command, **popen_kwargs)
        with _ACTIVE_LOCK:
            _ACTIVE_PROCESSES[process.pid] = process
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired as error:
            timed_out = True
            stdout = _as_text(error.stdout)
            stderr = _as_text(error.stderr)
            _kill_process_tree(process)
            try:
                tail_out, tail_err = process.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                tail_out, tail_err = "", ""
            stdout += _as_text(tail_out)
            stderr += _as_text(tail_err)
        returncode = process.returncode if process.returncode is not None else -1
    except OSError as error:
        stderr = f"Failed to launch test module: {error}\n{stderr}"
        returncode = -1
    finally:
        if process is not None:
            with _ACTIVE_LOCK:
                _ACTIVE_PROCESSES.pop(process.pid, None)
            if process.poll() is None:
                _kill_process_tree(process)

    duration = time.perf_counter() - started
    log_lines = [
        f"module: {module.name}",
        f"command: {' '.join(command)}",
        f"returncode: {returncode}",
        f"duration: {duration:.3f}s",
        f"timed_out: {timed_out}",
        "--- stdout ---",
        stdout,
        "--- stderr ---",
        stderr,
    ]
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text("\n".join(log_lines), encoding="utf-8", errors="replace")
    return ModuleResult(
        module=module,
        returncode=returncode,
        duration=duration,
        timed_out=timed_out,
        log_path=log_path,
    )


def _format_result(result: ModuleResult) -> str:
    if result.timed_out:
        status = "TIMEOUT"
    elif result.returncode == 0:
        status = "PASS"
    else:
        status = f"FAIL({result.returncode})"
    line = f"[{status}] {result.module.name} {result.duration:.2f}s"
    if not result.passed:
        line += f" log={result.log_path}"
    return line


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "modules",
        nargs="*",
        help="explicit test module names (full dotted name or unique short name)",
    )
    parser.add_argument(
        "--pattern",
        action="append",
        default=[],
        help="glob or substring filter against discovered module names; repeatable",
    )
    parser.add_argument(
        "--jobs",
        type=int,
        default=None,
        help=(
            "parallel module workers (default: min(8, cpu_count); "
            "--serial is equivalent to --jobs 1)"
        ),
    )
    parser.add_argument(
        "--serial",
        action="store_true",
        help="run modules one at a time (fallback for diagnosis/full serial acceptance)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help=f"per-module timeout in seconds (default: {DEFAULT_TIMEOUT_SECONDS:g})",
    )
    parser.add_argument(
        "--log-dir",
        type=Path,
        default=None,
        help="directory for per-module logs (default: .cache/test-runner/<run-id>)",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="list the selected test modules and exit",
    )
    args = parser.parse_args(argv)

    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    if args.jobs is not None and args.jobs < 1:
        parser.error("--jobs must be at least 1")
    if args.serial and args.jobs is not None:
        parser.error("--serial and --jobs cannot be combined")
    jobs = (
        1
        if args.serial
        else args.jobs
        if args.jobs is not None
        else min(DEFAULT_MAX_WORKERS, os.cpu_count() or 1)
    )

    discovered = discover_modules()
    try:
        selected = select_modules(discovered, args.modules, args.pattern)
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    if args.list:
        for module in selected:
            print(module.name)
        return 0
    if not selected:
        print("No test modules matched.", file=sys.stderr)
        return 2

    if args.log_dir is None:
        run_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
        log_dir = DEFAULT_LOG_ROOT / run_id
    else:
        log_dir = args.log_dir.resolve()
    log_dir.mkdir(parents=True, exist_ok=True)

    print(
        f"Running {len(selected)} test modules with {jobs} worker(s), "
        f"timeout {args.timeout:g}s per module; logs: {log_dir}",
        flush=True,
    )
    started = time.perf_counter()
    results: list[ModuleResult] = []
    executor = ThreadPoolExecutor(max_workers=jobs, thread_name_prefix="test-module")
    try:
        futures = {
            executor.submit(
                _run_module,
                module,
                timeout=args.timeout,
                log_dir=log_dir,
            ): module
            for module in selected
        }
        for future in as_completed(futures):
            module = futures[future]
            try:
                result = future.result()
            except Exception as error:  # defensive: keep other modules running
                result = ModuleResult(
                    module=module,
                    returncode=-1,
                    duration=0.0,
                    timed_out=False,
                    log_path=log_dir / f"{module.name}.log",
                )
                print(f"[ERROR] {module.name}: {error}", flush=True)
            results.append(result)
            print(_format_result(result), flush=True)
    except KeyboardInterrupt:
        _kill_active_processes()
        for future in futures:
            future.cancel()
        print("\nInterrupted; child test processes terminated.", file=sys.stderr)
        return 130
    finally:
        executor.shutdown(wait=True, cancel_futures=True)

    total = time.perf_counter() - started
    failed = sorted(
        (result for result in results if not result.passed),
        key=lambda result: result.module.name,
    )
    print()
    print(
        f"=== {len(results) - len(failed)} passed, {len(failed)} failed "
        f"in {total:.2f}s ==="
    )
    if failed:
        print("Failed modules:")
        for result in failed:
            if result.timed_out:
                detail = f"TIMEOUT after {args.timeout:g}s"
            else:
                detail = f"exit {result.returncode}"
            print(f"  {result.module.name}: {detail}, {result.duration:.2f}s")
            print(f"    log: {result.log_path}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

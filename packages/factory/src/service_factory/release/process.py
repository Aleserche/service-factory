"""Minimal subprocess helper with allowlisted environment and redacted output."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from factory_harness.redaction import Redactor

_SAFE_ENV_KEYS: tuple[str, ...] = (
    "PATH",
    "HOME",
    "TMPDIR",
    "TMP",
    "TEMP",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "USER",
    "LOGNAME",
    "XDG_RUNTIME_DIR",
    "XDG_CONFIG_HOME",
)


@dataclass(frozen=True)
class CommandResult:
    """Result of one deterministic external command with redacted streams."""

    display: str
    exit_code: int
    output: str
    stdout: str
    stderr: str
    timed_out: bool

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out


def safe_environment(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Builds a subprocess environment without FACTORY_* secrets or ambient tokens."""

    env = {key: os.environ[key] for key in _SAFE_ENV_KEYS if key in os.environ}
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if extra:
        env.update(extra)
    return env


def run_command(
    argv: list[str],
    *,
    cwd: str | Path | None = None,
    env: dict[str, str] | None = None,
    timeout_s: float,
    redactor: Redactor,
    display: str | None = None,
) -> CommandResult:
    """Runs an argv command without a shell and redacts its output/display."""

    raw_display = display if display is not None else " ".join(argv)
    redacted_display = redactor.redact_text(raw_display)
    try:
        completed = subprocess.run(
            argv,
            cwd=cwd,
            env=env if env is not None else safe_environment(),
            capture_output=True,
            text=True,
            timeout=max(0.1, timeout_s),
            check=False,
        )
        stdout_text = redactor.redact_text(completed.stdout)
        stderr_text = redactor.redact_text(completed.stderr)
        output_text = redactor.redact_text(completed.stdout + completed.stderr)
        exit_code = completed.returncode
        timed_out = False
    except subprocess.TimeoutExpired as exc:
        raw_stdout = (
            exc.stdout
            if isinstance(exc.stdout, str)
            else (exc.stdout or b"").decode("utf-8", errors="replace")
        )
        raw_stderr = (
            exc.stderr
            if isinstance(exc.stderr, str)
            else (exc.stderr or b"").decode("utf-8", errors="replace")
        )
        stdout_text = redactor.redact_text(raw_stdout)
        stderr_text = redactor.redact_text(
            f"{raw_stderr}\ncommand timed out after {timeout_s:.1f}s"
        )
        output_text = redactor.redact_text(
            f"{raw_stdout}{raw_stderr}\ncommand timed out after {timeout_s:.1f}s"
        )
        exit_code = -1
        timed_out = True
    except OSError as exc:
        stdout_text = ""
        stderr_text = redactor.redact_text(f"command failed to start: {type(exc).__name__}")
        output_text = stderr_text
        exit_code = 127
        timed_out = False
    return CommandResult(
        display=redacted_display,
        exit_code=exit_code,
        output=output_text,
        stdout=stdout_text,
        stderr=stderr_text,
        timed_out=timed_out,
    )


__all__ = ["CommandResult", "run_command", "safe_environment"]

"""Workstation-side wrapper for running Service Factory pipelines on a Docker VM."""

from __future__ import annotations

import argparse
import json
import os
import posixpath
import re
import shlex
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import urlsplit
from uuid import uuid4

ENV_VM_HOST = "FACTORY_VM_HOST"
ENV_PUSHGATEWAY_URL = "FACTORY_PUSHGATEWAY_URL"
REMOTE_ROOT = "/srv/factory"
REMOTE_RUNS_DIR = "/srv/factory/runs"
REMOTE_CONFIG_DIR = "/srv/factory/config"
REMOTE_LIVE_CONFIG = f"{REMOTE_CONFIG_DIR}/factory.live.toml"
REMOTE_LIVE_CONFIG_CONTAINER = "/factory-config/factory.live.toml"
REMOTE_META_DIR = "/srv/factory/meta"
REMOTE_REPO_DIR = "/srv/factory/repo"
REMOTE_SECRETS_ENV = "/etc/factory/secrets.env"
RUNNER_IMAGE_REPO = "service-factory-runner"
DEFAULT_PUSHGATEWAY_PORT = 30991

_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/+-]*$")
_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@:-]*$")
_IMAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]*$")
_CONTAINER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,254}$")
_REVISION_RE = re.compile(r"^[0-9a-fA-F]{4,64}$")
_MAX_NOTES_LENGTH = 1024
_MAX_FIELD_LENGTH = 128
_SAFE_OUTPUT_LIMIT = 600
_DEPLOY_INCLUDES: tuple[str, ...] = (
    "/packages/factory/src/service_factory/templates/golden_path/.env.example*",
    ".env.example",
    ".env.example.*",
)
_DEPLOY_EXCLUDES: tuple[str, ...] = (
    # Version control, local environments and caches
    ".git",
    ".gitignore",
    ".venv",
    "**/.venv",
    ".import_linter_cache",
    "**/.import_linter_cache",
    ".pytest_cache",
    "**/.pytest_cache",
    ".ruff_cache",
    "**/.ruff_cache",
    ".mypy_cache",
    "**/.mypy_cache",
    ".ty_cache",
    "**/.ty_cache",
    "__pycache__",
    "**/__pycache__",
    "*.py[cod]",
    "**/*.py[cod]",
    "*.egg-info",
    "**/*.egg-info",
    ".coverage",
    "**/.coverage",
    "htmlcov",
    "**/htmlcov",
    "dist",
    "**/dist",
    "build",
    "**/build",
    # Local run state, planning artifacts and agent assets
    "runs",
    "**/runs",
    ".superpowers",
    ".agents",
    "_bmad",
    "_bmad-output",
    ".vscode",
    ".idea",
    "skills-lock.json",
    # Docs, screenshots and large report assets are not needed at runtime
    "docs/superpowers",
    "docs/runs",
    "docs/live-runs",
    "docs/assets",
    "screenshots",
    "**/*.png",
    "**/*.jpg",
    "**/*.jpeg",
    "**/*.gif",
    "**/*.webp",
    # Local secrets and machine-specific overrides (never copy to the VM)
    ".env",
    "**/.env",
    ".env.*",
    "**/.env.*",
    ".env.local",
    "**/.env.local",
    "*.env",
    "**/*.env",
    "secrets",
    "secrets/",
    "**/secrets/",
    "secrets.local.md",
    "**/secrets.local.md",
    "**/secrets.env",
    "*.pem",
    "**/*.pem",
    "*.key",
    "**/*.key",
    "*.log",
    "**/*.log",
)
_META_KEYS = frozenset({"run_id", "model", "spec_folder", "image"})


def _has_control_characters(value: str) -> bool:
    return any(ord(character) < 0x20 or ord(character) == 0x7F for character in value)


def validate_run_id(value: str) -> str:
    """Validates a run identifier used in remote paths and container names."""

    if not isinstance(value, str) or _RUN_ID_RE.fullmatch(value) is None:
        raise ValueError("invalid run id")
    return value


def validate_model_id(value: str) -> str:
    """Validates an explicit live model identifier."""

    if not isinstance(value, str) or _MODEL_ID_RE.fullmatch(value) is None:
        raise ValueError("invalid model id")
    return value


def validate_spec_folder(value: str) -> str:
    """Validates and normalizes a repo-relative spec folder path."""

    if not isinstance(value, str) or not value:
        raise ValueError("invalid spec folder")
    if _has_control_characters(value) or "\\" in value:
        raise ValueError("invalid spec folder")
    if value.startswith("/") or value.startswith("-") or not value.strip():
        raise ValueError("invalid spec folder")
    if any(part == ".." for part in value.split("/")):
        raise ValueError("invalid spec folder")
    normalized = posixpath.normpath(value)
    if normalized in {"", ".", ".."} or normalized.startswith("/") or normalized.startswith("../"):
        raise ValueError("invalid spec folder")
    if any(part in {"", ".."} for part in normalized.split("/")):
        raise ValueError("invalid spec folder")
    if normalized.startswith("-"):
        raise ValueError("invalid spec folder")
    return normalized


def _validate_host(value: str) -> str:
    if not isinstance(value, str) or _HOST_RE.fullmatch(value) is None:
        raise ValueError("invalid VM host")
    return value


def _validate_image(value: str) -> str:
    if not isinstance(value, str) or _IMAGE_RE.fullmatch(value) is None:
        raise ValueError("invalid image")
    return value


def _validate_container_name(value: str) -> str:
    if not isinstance(value, str) or _CONTAINER_NAME_RE.fullmatch(value) is None:
        raise ValueError("invalid container name")
    return value


def _validate_pushgateway_url(value: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("invalid pushgateway URL")
    if _has_control_characters(value) or any(character.isspace() for character in value):
        raise ValueError("invalid pushgateway URL")
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("invalid pushgateway URL")
    if not parsed.netloc or not parsed.hostname:
        raise ValueError("invalid pushgateway URL")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("invalid pushgateway URL")
    if parsed.query or parsed.fragment:
        raise ValueError("invalid pushgateway URL")
    try:
        _ = parsed.port
    except ValueError:
        raise ValueError("invalid pushgateway URL") from None
    return value


def _validate_approver(value: str) -> str:
    if not isinstance(value, str) or not value or len(value) > _MAX_FIELD_LENGTH:
        raise ValueError("invalid approver")
    if value != value.strip() or value.startswith("-") or _has_control_characters(value):
        raise ValueError("invalid approver")
    return value


def _validate_note(value: str) -> str:
    if not isinstance(value, str) or len(value) > _MAX_NOTES_LENGTH:
        raise ValueError("invalid approval note")
    if value.startswith("-") or _has_control_characters(value):
        raise ValueError("invalid approval note")
    return value


def image_tag_for_revision(revision: str) -> str:
    """Builds the runner image tag for a git revision."""

    if not isinstance(revision, str) or _REVISION_RE.fullmatch(revision) is None:
        raise ValueError("invalid revision")
    return f"{RUNNER_IMAGE_REPO}:{revision[:12]}"


@dataclass(frozen=True)
class RunMetadata:
    """Per-run metadata persisted on the VM for later approve/resume phases."""

    run_id: str
    model: str
    spec_folder: str
    image: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "run_id", validate_run_id(self.run_id))
        object.__setattr__(self, "model", validate_model_id(self.model))
        object.__setattr__(self, "spec_folder", validate_spec_folder(self.spec_folder))
        object.__setattr__(self, "image", _validate_image(self.image))

    def to_dict(self) -> dict[str, str]:
        return {
            "run_id": self.run_id,
            "model": self.model,
            "spec_folder": self.spec_folder,
            "image": self.image,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True)

    def encode(self) -> str:
        return self.to_json()

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RunMetadata:
        if not isinstance(data, Mapping) or set(data) != _META_KEYS:
            raise ValueError("invalid run metadata")
        run_id = data.get("run_id")
        model = data.get("model")
        spec_folder = data.get("spec_folder")
        image = data.get("image")
        if not all(isinstance(item, str) for item in (run_id, model, spec_folder, image)):
            raise ValueError("invalid run metadata")
        assert isinstance(run_id, str)
        assert isinstance(model, str)
        assert isinstance(spec_folder, str)
        assert isinstance(image, str)
        try:
            return cls(
                run_id=validate_run_id(run_id),
                model=validate_model_id(model),
                spec_folder=validate_spec_folder(spec_folder),
                image=_validate_image(image),
            )
        except ValueError:
            raise ValueError("invalid run metadata") from None

    @classmethod
    def from_json(cls, text: str) -> RunMetadata:
        try:
            payload = json.loads(text)
        except json.JSONDecodeError, TypeError:
            raise ValueError("invalid run metadata") from None
        if not isinstance(payload, dict):
            raise ValueError("invalid run metadata")
        return cls.from_dict(payload)

    @classmethod
    def decode(cls, text: str) -> RunMetadata:
        return cls.from_json(text)


def docker_run_argv(
    *,
    image: str,
    name: str,
    command: Sequence[str],
    model: str,
    pushgateway_url: str | None,
    pricing_exists: bool,
    acceptance_exists: bool,
    live_config_exists: bool,
    detach: bool,
    with_docker_socket: bool,
) -> list[str]:
    """Builds the remote ``docker run`` argv for one runner container."""

    _validate_image(image)
    _validate_container_name(name)
    validated_model = validate_model_id(model)
    if not command or any(not isinstance(part, str) for part in command):
        raise ValueError("invalid command")
    argv = ["docker", "run", "--rm"]
    if detach:
        argv.append("-d")
    argv.extend(
        [
            "--name",
            name,
            "--network",
            "host",
            "-v",
            f"{REMOTE_RUNS_DIR}:/runs",
            "-v",
            f"{REMOTE_CONFIG_DIR}:/factory-config:ro",
            "--env-file",
            REMOTE_SECRETS_ENV,
            "-e",
            "FACTORY_RUNS_DIR=/runs",
            "-e",
            "FACTORY_MODEL_MODE=live",
            "-e",
            "FACTORY_LLM_PROVIDER=opencode",
            "-e",
            f"FACTORY_LLM_MODEL={validated_model}",
            "-e",
            "FACTORY_LLM_BASE_URL=",
        ]
    )
    if pushgateway_url is not None and pushgateway_url.strip():
        validated_url = _validate_pushgateway_url(pushgateway_url.strip())
        argv.extend(["-e", f"FACTORY_PUSHGATEWAY_URL={validated_url}"])
    if pricing_exists:
        argv.extend(["-e", "FACTORY_PRICING_FILE=/factory-config/pricing.json"])
    if acceptance_exists:
        argv.extend(["-e", "FACTORY_ACCEPTANCE_FILE=/factory-config/acceptance.json"])
    if live_config_exists:
        argv.extend(["-e", f"FACTORY_CONFIG={REMOTE_LIVE_CONFIG_CONTAINER}"])
    if with_docker_socket:
        argv.extend(["-v", "/var/run/docker.sock:/var/run/docker.sock"])
    argv.append(image)
    argv.extend(command)
    return argv


@dataclass(frozen=True)
class _CommandResult:
    returncode: int = 0
    stdout: str = ""
    stderr: str = ""


def _coerce_result(raw: Any) -> _CommandResult:
    if raw is None:
        return _CommandResult()
    if hasattr(raw, "returncode"):
        returncode = int(raw.returncode)
        stdout = str(getattr(raw, "stdout", "") or "")
        stderr = str(getattr(raw, "stderr", "") or "")
        return _CommandResult(returncode, stdout, stderr)
    if isinstance(raw, tuple):
        if len(raw) == 3:
            return _CommandResult(int(raw[0]), str(raw[1] or ""), str(raw[2] or ""))
        if len(raw) == 2:
            return _CommandResult(int(raw[0]), str(raw[1] or ""), "")
    raise TypeError("unsupported transport result")


def _exit_code(returncode: int) -> int:
    return returncode if returncode > 0 else 1


def _sanitize_text(text: str) -> str:
    cleaned = "".join(
        character
        for character in text
        if character in {"\n", "\t"} or (ord(character) >= 0x20 and ord(character) != 0x7F)
    )
    return cleaned.strip()


def _safe_text(text: str, *, limit: int = _SAFE_OUTPUT_LIMIT) -> str:
    cleaned = _sanitize_text(text)
    if len(cleaned) > limit:
        cleaned = cleaned[: limit - 3].rstrip() + "..."
    return cleaned


def _print_output(stream: TextIO, text: str) -> None:
    cleaned = _safe_text(text, limit=4000)
    if cleaned:
        print(cleaned, file=stream)


def _write_stream_text(stream: TextIO, text: str) -> None:
    """Writes captured log output without the error-summary truncation limit."""

    cleaned = "".join(
        character
        for character in text
        if character in {"\n", "\t"} or (ord(character) >= 0x20 and ord(character) != 0x7F)
    )
    if cleaned:
        stream.write(cleaned)
        if not cleaned.endswith("\n"):
            stream.write("\n")
        stream.flush()


def _report_failure(prefix: str, result: _CommandResult, *, err: TextIO | None = None) -> None:
    stream = sys.stderr if err is None else err
    detail = _safe_text(result.stderr.strip() or result.stdout.strip())
    if detail:
        print(f"error: {prefix} (exit {result.returncode}): {detail}", file=stream)
    else:
        print(f"error: {prefix} (exit {result.returncode})", file=stream)


def _print_safe_error(message: str, *, err: TextIO | None = None) -> None:
    stream = sys.stderr if err is None else err
    print(f"error: {_safe_text(message)}", file=stream)


def _local_revision(repo: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            text=True,
            capture_output=True,
            check=False,
        )
    except OSError:
        raise ValueError("unable to determine local git revision") from None
    revision = result.stdout.strip()
    if result.returncode != 0 or not revision:
        raise ValueError("unable to determine local git revision")
    return revision


class SshTransport:
    """Production transport over SSH and rsync."""

    def __init__(self, host: str) -> None:
        self.host = host

    def _ssh_argv(self, argv: Sequence[str]) -> list[str]:
        remote_command = shlex.join([str(part) for part in argv])
        return ["ssh", "-o", "BatchMode=yes", self.host, remote_command]

    def run(
        self, argv: Sequence[str], input_text: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            self._ssh_argv(argv),
            input=input_text,
            text=True,
            capture_output=True,
            check=False,
        )

    def stream(self, argv: Sequence[str]) -> int:
        """Runs an SSH command inheriting stdio so logs stream incrementally."""

        result = subprocess.run(self._ssh_argv(argv), check=False)
        return int(result.returncode)

    def rsync(
        self,
        source: str,
        destination: str,
        excludes: Sequence[str],
        includes: Sequence[str] = (),
    ) -> subprocess.CompletedProcess[str]:
        argv = ["rsync", "-az", "--delete"]
        for pattern in includes:
            argv.extend(["--include", pattern])
        for pattern in excludes:
            argv.extend(["--exclude", pattern])
        argv.extend([source, destination])
        return subprocess.run(argv, text=True, capture_output=True, check=False)


class VmRunner:
    """Drives Service Factory runner containers on the Docker VM."""

    def __init__(
        self,
        host: str,
        local_repo: Path,
        transport: Any | None = None,
        pushgateway_url: str | None = None,
        remote_node_ip: str | None = None,
    ) -> None:
        self.host = _validate_host(host)
        self.local_repo = Path(local_repo)
        self.transport = transport if transport is not None else SshTransport(self.host)
        if pushgateway_url is not None and not pushgateway_url.strip():
            pushgateway_url = None
        if pushgateway_url is not None:
            pushgateway_url = _validate_pushgateway_url(pushgateway_url.strip())
        self.pushgateway_url = pushgateway_url
        self.remote_node_ip = remote_node_ip

    def _exec(self, argv: Sequence[str], *, input_text: str | None = None) -> _CommandResult:
        try:
            raw = self.transport.run(list(argv), input_text=input_text)
        except Exception:
            return _CommandResult(127, "", "transport failure")
        try:
            return _coerce_result(raw)
        except TypeError, ValueError:
            return _CommandResult(127, "", "invalid transport result")

    def _stream_exec(self, argv: Sequence[str]) -> _CommandResult:
        stream_method = getattr(self.transport, "stream", None)
        if not callable(stream_method):
            return self._exec(argv)
        try:
            raw = stream_method(list(argv))
        except Exception:
            return _CommandResult(127, "", "transport failure")
        if isinstance(raw, int):
            return _CommandResult(raw)
        try:
            return _coerce_result(raw)
        except TypeError, ValueError:
            return _CommandResult(127, "", "invalid transport result")

    def _rsync(
        self,
        source: str,
        destination: str,
        excludes: Sequence[str],
        includes: Sequence[str] = (),
    ) -> _CommandResult:
        try:
            raw = self.transport.rsync(source, destination, list(excludes), includes=list(includes))
        except Exception:
            return _CommandResult(127, "", "transport failure")
        try:
            return _coerce_result(raw)
        except TypeError, ValueError:
            return _CommandResult(127, "", "invalid transport result")

    def _image(self) -> str:
        return image_tag_for_revision(_local_revision(self.local_repo))

    def _remote_file_exists(self, path: str) -> tuple[bool | None, _CommandResult]:
        result = self._exec(["test", "-f", path])
        if result.returncode == 0:
            return True, result
        if result.returncode == 1:
            return False, result
        return None, result

    def _env_for_remote_phase(self) -> tuple[bool, bool, bool] | None:
        secrets_exists, secrets_result = self._remote_file_exists(REMOTE_SECRETS_ENV)
        if secrets_exists is None:
            _report_failure("failed to inspect remote secrets env file", secrets_result)
            return None
        if not secrets_exists:
            _print_safe_error(
                "remote secrets env file is missing; the owner must create it on the VM"
            )
            return None
        pricing_exists, pricing_result = self._remote_file_exists(
            f"{REMOTE_CONFIG_DIR}/pricing.json"
        )
        if pricing_exists is None:
            _report_failure("failed to inspect remote config directory", pricing_result)
            return None
        acceptance_exists, acceptance_result = self._remote_file_exists(
            f"{REMOTE_CONFIG_DIR}/acceptance.json"
        )
        if acceptance_exists is None:
            _report_failure("failed to inspect remote config directory", acceptance_result)
            return None
        live_config_exists, live_config_result = self._remote_file_exists(REMOTE_LIVE_CONFIG)
        if live_config_exists is None:
            _report_failure("failed to inspect remote config directory", live_config_result)
            return None
        return pricing_exists, acceptance_exists, live_config_exists

    def _write_metadata(self, metadata: RunMetadata) -> int:
        path = f"{REMOTE_META_DIR}/{metadata.run_id}.json"
        result = self._exec(
            ["sh", "-c", f"cat > {shlex.quote(path)}"], input_text=metadata.to_json()
        )
        if result.returncode != 0:
            _report_failure(f"failed to write metadata for run {metadata.run_id}", result)
            return _exit_code(result.returncode)
        return 0

    def _read_metadata(self, run_id: str) -> tuple[RunMetadata | None, str]:
        result = self._exec(["cat", f"{REMOTE_META_DIR}/{run_id}.json"])
        if result.returncode != 0:
            return None, "missing"
        try:
            return RunMetadata.from_json(result.stdout), ""
        except ValueError:
            return None, "invalid"

    @staticmethod
    def _parse_run_summary(stdout: str) -> tuple[str | None, str | None]:
        run_id: str | None = None
        status: str | None = None
        for line in stdout.splitlines():
            stripped = line.strip()
            if stripped.startswith("run_id:") and run_id is None:
                run_id = stripped.split(":", 1)[1].strip() or None
            elif stripped.startswith("status:") and status is None:
                status = stripped.split(":", 1)[1].strip() or None
        return run_id, status

    @staticmethod
    def _model_slug(model: str) -> str:
        slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", model).strip("._-")
        return slug[:40] or "model"

    def deploy(self) -> int:
        try:
            image = self._image()
        except ValueError as exc:
            _print_safe_error(str(exc))
            return 2
        mkdir_result = self._exec(
            ["mkdir", "-p", REMOTE_RUNS_DIR, REMOTE_CONFIG_DIR, REMOTE_META_DIR]
        )
        if mkdir_result.returncode != 0:
            _report_failure("failed to create remote directories", mkdir_result)
            return _exit_code(mkdir_result.returncode)
        rsync_result = self._rsync(
            f"{self.local_repo}/",
            f"{self.host}:{REMOTE_REPO_DIR}/",
            _DEPLOY_EXCLUDES,
            includes=_DEPLOY_INCLUDES,
        )
        if rsync_result.returncode != 0:
            _report_failure("failed to sync repository to the VM", rsync_result)
            return _exit_code(rsync_result.returncode)
        steps: list[tuple[list[str], str]] = [
            (
                [
                    "docker",
                    "build",
                    "-t",
                    image,
                    "-f",
                    f"{REMOTE_REPO_DIR}/deploy/docker-vm/Dockerfile",
                    REMOTE_REPO_DIR,
                ],
                "failed to build runner image",
            ),
            (
                [
                    "docker",
                    "compose",
                    "-f",
                    f"{REMOTE_REPO_DIR}/deploy/docker-vm/monitoring.compose.yaml",
                    "up",
                    "-d",
                ],
                "failed to start VM monitoring",
            ),
        ]
        for argv, label in steps:
            result = self._exec(argv)
            if result.returncode != 0:
                _report_failure(label, result)
                return _exit_code(result.returncode)
        print(f"image: {image}")
        return 0

    def _run_one(
        self,
        *,
        model: str,
        spec_folder: str,
        image: str,
        pricing_exists: bool,
        acceptance_exists: bool,
        live_config_exists: bool,
    ) -> tuple[str, str | None, str | None, int]:
        name = f"sf-run-{self._model_slug(model)}-{uuid4().hex[:8]}"
        try:
            argv = docker_run_argv(
                image=image,
                name=name,
                command=["factory", "run", spec_folder],
                model=model,
                pushgateway_url=self.pushgateway_url,
                pricing_exists=pricing_exists,
                acceptance_exists=acceptance_exists,
                live_config_exists=live_config_exists,
                detach=False,
                with_docker_socket=True,
            )
        except ValueError as exc:
            _print_safe_error(str(exc))
            return model, None, "invalid", 2
        result = self._exec(argv)
        run_id, status = self._parse_run_summary(result.stdout)
        exit_code = result.returncode
        if exit_code == 0:
            _write_stream_text(sys.stderr, result.stderr)
        else:
            _report_failure(f"runner container failed for model {model}", result)
        if run_id is None:
            if exit_code == 0:
                _print_safe_error(f"run id missing from container output for model {model}")
                exit_code = 1
            return model, None, status, _exit_code(exit_code) if exit_code != 0 else 1
        try:
            validated_run_id = validate_run_id(run_id)
        except ValueError:
            _print_safe_error(f"invalid run id in container output for model {model}")
            return model, None, status, 1
        metadata = RunMetadata(
            run_id=validated_run_id,
            model=model,
            spec_folder=spec_folder,
            image=image,
        )
        metadata_result = self._write_metadata(metadata)
        if metadata_result != 0:
            return model, validated_run_id, status, metadata_result
        if exit_code != 0:
            return model, validated_run_id, status, _exit_code(exit_code)
        return model, validated_run_id, status or "unknown", 0

    def run(self, spec_folder: str, models: Sequence[str]) -> int:
        try:
            validated_spec = validate_spec_folder(spec_folder)
            if not models:
                raise ValueError("at least one model is required")
            validated_models = [validate_model_id(model) for model in models]
            if len(set(validated_models)) != len(validated_models):
                raise ValueError("duplicate models are not allowed")
        except ValueError as exc:
            _print_safe_error(str(exc))
            return 2
        env = self._env_for_remote_phase()
        if env is None:
            return 2
        pricing_exists, acceptance_exists, live_config_exists = env
        try:
            image = self._image()
        except ValueError as exc:
            _print_safe_error(str(exc))
            return 2
        with ThreadPoolExecutor(max_workers=len(validated_models)) as executor:
            futures = [
                executor.submit(
                    self._run_one,
                    model=model,
                    spec_folder=validated_spec,
                    image=image,
                    pricing_exists=pricing_exists,
                    acceptance_exists=acceptance_exists,
                    live_config_exists=live_config_exists,
                )
                for model in validated_models
            ]
            rows = [future.result() for future in futures]
        print("model\trun_id\tstatus")
        failures: list[int] = []
        for model, run_id, status, code in rows:
            print(f"{model}\t{run_id or '-'}\t{status or '-'}")
            if code != 0:
                failures.append(code)
        return failures[0] if failures else 0

    def _launch_resume(
        self,
        metadata: RunMetadata,
        *,
        pricing_exists: bool,
        acceptance_exists: bool,
        live_config_exists: bool,
    ) -> int:
        name = f"sf-resume-{metadata.run_id}"
        try:
            argv = docker_run_argv(
                image=metadata.image,
                name=name,
                command=["factory", "run", "--resume", metadata.run_id],
                model=metadata.model,
                pushgateway_url=self.pushgateway_url,
                pricing_exists=pricing_exists,
                acceptance_exists=acceptance_exists,
                live_config_exists=live_config_exists,
                detach=True,
                with_docker_socket=True,
            )
        except ValueError as exc:
            _print_safe_error(str(exc))
            return 2
        result = self._exec(argv)
        if result.returncode != 0:
            _report_failure(f"failed to start resume container for run {metadata.run_id}", result)
            return _exit_code(result.returncode)
        print(f"resume_container: {name}")
        return 0

    def approve(
        self,
        run_id: str,
        *,
        by: str,
        note: str = "",
        resume: bool = True,
    ) -> int:
        try:
            validated_run_id = validate_run_id(run_id)
            validated_by = _validate_approver(by)
            validated_note = _validate_note(note)
        except ValueError as exc:
            _print_safe_error(str(exc))
            return 2
        metadata, metadata_error = self._read_metadata(validated_run_id)
        if metadata is None:
            _print_safe_error(f"run metadata {metadata_error} for run {validated_run_id}")
            return 2
        env = self._env_for_remote_phase()
        if env is None:
            return 2
        pricing_exists, acceptance_exists, live_config_exists = env
        try:
            argv = docker_run_argv(
                image=metadata.image,
                name=f"sf-approve-{validated_run_id}",
                command=[
                    "factory",
                    "approve",
                    validated_run_id,
                    "--by",
                    validated_by,
                    "--note",
                    validated_note,
                ],
                model=metadata.model,
                pushgateway_url=self.pushgateway_url,
                pricing_exists=pricing_exists,
                acceptance_exists=acceptance_exists,
                live_config_exists=live_config_exists,
                detach=False,
                with_docker_socket=False,
            )
        except ValueError as exc:
            _print_safe_error(str(exc))
            return 2
        result = self._exec(argv)
        if result.returncode != 0:
            _report_failure(f"approval failed for run {validated_run_id}", result)
            return _exit_code(result.returncode)
        _write_stream_text(sys.stderr, result.stderr)
        _print_output(sys.stdout, result.stdout)
        if not resume:
            print("resume: skipped")
            return 0
        return self._launch_resume(
            metadata,
            pricing_exists=pricing_exists,
            acceptance_exists=acceptance_exists,
            live_config_exists=live_config_exists,
        )

    def resume(self, run_id: str) -> int:
        try:
            validated_run_id = validate_run_id(run_id)
        except ValueError as exc:
            _print_safe_error(str(exc))
            return 2
        metadata, metadata_error = self._read_metadata(validated_run_id)
        if metadata is None:
            _print_safe_error(f"run metadata {metadata_error} for run {validated_run_id}")
            return 2
        env = self._env_for_remote_phase()
        if env is None:
            return 2
        pricing_exists, acceptance_exists, live_config_exists = env
        return self._launch_resume(
            metadata,
            pricing_exists=pricing_exists,
            acceptance_exists=acceptance_exists,
            live_config_exists=live_config_exists,
        )

    def _status_one(self, run_id: str) -> int:
        metadata, metadata_error = self._read_metadata(run_id)
        print(f"run_id: {run_id}")
        if metadata is None:
            print(f"metadata: {metadata_error or 'missing'}")
        else:
            print(f"model: {metadata.model}")
            print(f"spec: {metadata.spec_folder}")
            print(f"image: {metadata.image}")
        economics_result = self._exec(["cat", f"{REMOTE_RUNS_DIR}/{run_id}/economics.json"])
        persisted_status = "unknown"
        if economics_result.returncode == 0:
            try:
                document = json.loads(economics_result.stdout)
            except json.JSONDecodeError, TypeError:
                document = None
            if isinstance(document, dict) and isinstance(document.get("status"), str):
                persisted_status = document["status"]
        print(f"status: {persisted_status}")
        container_result = self._exec(
            [
                "docker",
                "ps",
                "-a",
                "--filter",
                f"name=^/sf-resume-{run_id}$",
                "--format",
                "{{.Status}}",
            ]
        )
        container_status = "none"
        if container_result.returncode == 0:
            lines = [line.strip() for line in container_result.stdout.splitlines() if line.strip()]
            if lines:
                container_status = lines[0]
        print(f"container: {container_status}")
        return 0

    def status(self, run_id: str | None = None) -> int:
        if run_id is not None:
            try:
                validated_run_id = validate_run_id(run_id)
            except ValueError as exc:
                _print_safe_error(str(exc))
                return 2
            return self._status_one(validated_run_id)
        listing = self._exec(["ls", "-1", REMOTE_META_DIR])
        if listing.returncode != 0:
            print("runs: none")
            return 0
        names = sorted(
            line.strip() for line in listing.stdout.splitlines() if line.strip().endswith(".json")
        )
        if not names:
            print("runs: none")
            return 0
        any_error = False
        for name in names:
            candidate = name[: -len(".json")]
            try:
                validated_run_id = validate_run_id(candidate)
            except ValueError:
                continue
            if self._status_one(validated_run_id) != 0:
                any_error = True
        return 1 if any_error else 0

    def logs(self, run_id: str, *, follow: bool = False) -> int:
        try:
            validated_run_id = validate_run_id(run_id)
        except ValueError as exc:
            _print_safe_error(str(exc))
            return 2
        argv = ["docker", "logs"]
        if follow:
            argv.append("-f")
        argv.append(f"sf-resume-{validated_run_id}")
        result = self._stream_exec(argv)
        if result.stdout:
            _write_stream_text(sys.stdout, result.stdout)
        if result.stderr:
            _write_stream_text(sys.stderr, result.stderr)
        if result.returncode != 0:
            print(
                f"error: failed to read logs for run {validated_run_id} (exit {result.returncode})",
                file=sys.stderr,
            )
            return _exit_code(result.returncode)
        return 0


def _default_local_repo() -> Path:
    candidate = Path(__file__).resolve().parents[4]
    if (candidate / "pyproject.toml").is_file():
        return candidate
    return Path.cwd()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="factory_vm",
        description="Deploy and run Service Factory pipelines on the Docker VM.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("deploy", help="sync the repo and rebuild the runner image")
    run_parser = subparsers.add_parser("run", help="start phase-1 runs for one or more models")
    run_parser.add_argument("spec_folder", help="repo-relative spec folder")
    run_parser.add_argument(
        "--model",
        dest="models",
        action="append",
        required=True,
        help="explicit live model id (repeatable)",
    )
    approve_parser = subparsers.add_parser("approve", help="record an explicit human approval")
    approve_parser.add_argument("run_id")
    approve_parser.add_argument("--by", dest="approver", required=True, metavar="NAME")
    approve_parser.add_argument("--note", default="")
    approve_parser.add_argument("--no-resume", dest="no_resume", action="store_true")
    resume_parser = subparsers.add_parser("resume", help="start a detached resume container")
    resume_parser.add_argument("run_id")
    status_parser = subparsers.add_parser("status", help="show runner containers and run status")
    status_parser.add_argument("run_id", nargs="?")
    logs_parser = subparsers.add_parser("logs", help="show runner container logs")
    logs_parser.add_argument("run_id")
    logs_parser.add_argument("-f", "--follow", action="store_true")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    runner_factory: Callable[..., Any] | None = None,
    environ: Mapping[str, str] | None = None,
) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    env = os.environ if environ is None else environ
    raw_host = env.get(ENV_VM_HOST, "")
    if not isinstance(raw_host, str) or not raw_host.strip():
        _print_safe_error(f"{ENV_VM_HOST} is required")
        return 2
    try:
        _validate_host(raw_host)
    except ValueError as exc:
        _print_safe_error(str(exc))
        return 2
    raw_pushgateway = env.get(ENV_PUSHGATEWAY_URL, "")
    pushgateway_url = (
        raw_pushgateway.strip()
        if isinstance(raw_pushgateway, str) and raw_pushgateway.strip()
        else None
    )
    factory = runner_factory if runner_factory is not None else VmRunner
    try:
        runner = factory(raw_host, _default_local_repo(), pushgateway_url=pushgateway_url)
    except ValueError as exc:
        _print_safe_error(str(exc))
        return 2
    if args.command == "deploy":
        return int(runner.deploy())
    if args.command == "run":
        return int(runner.run(args.spec_folder, list(args.models)))
    if args.command == "approve":
        return int(
            runner.approve(
                args.run_id,
                by=args.approver,
                note=args.note,
                resume=not args.no_resume,
            )
        )
    if args.command == "resume":
        return int(runner.resume(args.run_id))
    if args.command == "status":
        return int(runner.status(args.run_id))
    if args.command == "logs":
        return int(runner.logs(args.run_id, follow=args.follow))
    return 2


__all__ = [
    "DEFAULT_PUSHGATEWAY_PORT",
    "ENV_PUSHGATEWAY_URL",
    "ENV_VM_HOST",
    "REMOTE_CONFIG_DIR",
    "REMOTE_LIVE_CONFIG",
    "REMOTE_LIVE_CONFIG_CONTAINER",
    "REMOTE_META_DIR",
    "REMOTE_REPO_DIR",
    "REMOTE_ROOT",
    "REMOTE_RUNS_DIR",
    "REMOTE_SECRETS_ENV",
    "RUNNER_IMAGE_REPO",
    "RunMetadata",
    "SshTransport",
    "VmRunner",
    "build_parser",
    "docker_run_argv",
    "image_tag_for_revision",
    "main",
    "validate_model_id",
    "validate_run_id",
    "validate_spec_folder",
]

"""Optional per-run Pushgateway export and expired group cleanup."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from factory_harness.metrics.run_export import (
    delete_run_metrics,
    push_run_metrics,
    render_run_metrics,
)
from factory_harness.redaction import Redactor

ENV_PUSHGATEWAY_URL = "FACTORY_PUSHGATEWAY_URL"
PUSHGATEWAY_TTL_SECONDS = 24 * 3600


class _ExportFailure(Exception):
    def __init__(self, code: str) -> None:
        self.code = code


def _validated_base_url(raw: str) -> str:
    if any(
        character.isspace() or ord(character) < 0x20 or ord(character) == 0x7F for character in raw
    ):
        raise ValueError("invalid pushgateway base URL")
    parsed = urlsplit(raw)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("invalid pushgateway base URL")
    if not parsed.netloc or not parsed.hostname:
        raise ValueError("invalid pushgateway base URL")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("invalid pushgateway base URL")
    if parsed.query or parsed.fragment:
        raise ValueError("invalid pushgateway base URL")
    try:
        _ = parsed.port
    except ValueError:
        raise ValueError("invalid pushgateway base URL") from None
    return raw


def _configured_base_url() -> str | None:
    raw = os.environ.get(ENV_PUSHGATEWAY_URL)
    if raw is None:
        return None
    candidate = raw.strip()
    if not candidate:
        return None
    try:
        return _validated_base_url(candidate)
    except ValueError:
        raise _ExportFailure("pushgateway_url_invalid") from None


def _load_economics_document(run_dir: Path) -> Mapping[str, Any]:
    path = run_dir / "economics.json"
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except OSError, UnicodeDecodeError, json.JSONDecodeError:
        raise _ExportFailure("economics_unavailable") from None
    if not isinstance(document, Mapping):
        raise _ExportFailure("economics_unavailable")
    return document


def _cleanup_old_run_groups(
    *,
    run_dir: Path,
    base_url: str,
    current_run_id: str,
    client: httpx.Client | None,
    now: float,
) -> None:
    try:
        cutoff = now - PUSHGATEWAY_TTL_SECONDS
        try:
            entries = sorted(run_dir.parent.iterdir(), key=lambda path: path.name)
        except OSError:
            return
        for entry in entries:
            try:
                if entry.name == current_run_id or entry.name == run_dir.name:
                    continue
                if entry.is_symlink() or not entry.is_dir():
                    continue
                state_path = entry / "state.sqlite3"
                if state_path.is_symlink() or not state_path.is_file():
                    continue
                if state_path.stat().st_mtime >= cutoff:
                    continue
                delete_run_metrics(base_url, run_id=entry.name, client=client)
            except Exception:
                continue
    except Exception:
        return


def export_run_metrics(
    run_dir: str | Path,
    *,
    redactor: Redactor,
    client: httpx.Client | None = None,
    now: float | None = None,
) -> str | None:
    """Exports one run snapshot to Pushgateway; failures return a safe warning code."""

    try:
        base_url = _configured_base_url()
        if base_url is None:
            return None
        run_path = Path(run_dir)
        document = _load_economics_document(run_path)
        try:
            text = render_run_metrics(document)
        except Exception:
            raise _ExportFailure("economics_unavailable") from None
        run_id = document.get("run_id")
        if not isinstance(run_id, str):
            raise _ExportFailure("economics_unavailable")
        try:
            push_run_metrics(base_url, run_id=run_id, text=text, client=client)
        except ValueError:
            raise _ExportFailure("pushgateway_url_invalid") from None
        except Exception:
            raise _ExportFailure("pushgateway_error") from None
        _cleanup_old_run_groups(
            run_dir=run_path,
            base_url=base_url,
            current_run_id=run_id,
            client=client,
            now=time.time() if now is None else now,
        )
        return None
    except _ExportFailure as exc:
        return redactor.redact_text(f"metrics export failed: {exc.code}")
    except Exception:
        return redactor.redact_text("metrics export failed: pushgateway_error")


__all__ = [
    "ENV_PUSHGATEWAY_URL",
    "PUSHGATEWAY_TTL_SECONDS",
    "export_run_metrics",
]

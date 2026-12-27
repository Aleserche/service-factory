"""Offline scripted model adapter backed by JSON fixture files."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import ValidationError

from factory_harness.model.protocol import (
    ModelAdapterError,
    ModelRequest,
    ModelResponse,
    ScriptedFixtureMissing,
)
from factory_harness.model.usage import usage_from_scripted_response


class ScriptedAdapter:
    """Returns fixture responses from <fixtures_dir>/<scenario>/<stage>/<call_index>.json."""

    def __init__(self, fixtures_dir: str | Path) -> None:
        self.fixtures_dir = Path(fixtures_dir)

    def complete(self, request: ModelRequest) -> ModelResponse:
        scenario = request.metadata.get("scenario")
        stage = request.metadata.get("stage")
        call_index = request.metadata.get("model_call_index")
        if not isinstance(scenario, str) or not scenario:
            raise ScriptedFixtureMissing("scripted fixture metadata missing scenario")
        if not isinstance(stage, str) or not stage:
            raise ScriptedFixtureMissing("scripted fixture metadata missing stage")
        if not isinstance(call_index, int) or isinstance(call_index, bool):
            raise ScriptedFixtureMissing("scripted fixture metadata missing model_call_index")

        fixture_ref = f"{scenario}/{stage}/{call_index}.json"
        path = self.fixtures_dir / scenario / stage / f"{call_index}.json"
        if not path.is_file():
            raise ScriptedFixtureMissing(f"scripted fixture not found: {fixture_ref}")

        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            response = ModelResponse.model_validate(payload)
            has_tokens_in = isinstance(payload, dict) and "tokens_in" in payload
            has_tokens_out = isinstance(payload, dict) and "tokens_out" in payload
            usage = usage_from_scripted_response(
                tokens_in=response.tokens_in if has_tokens_in else None,
                tokens_out=response.tokens_out if has_tokens_out else None,
                explicit=response.usage,
            )
            return response.model_copy(update={"usage": usage})
        except (OSError, ValueError, ValidationError) as exc:
            raise ModelAdapterError(f"scripted fixture invalid: {fixture_ref}") from exc


__all__ = ["ScriptedAdapter"]

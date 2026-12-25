from __future__ import annotations

import pytest
from factory_harness.digests import canonical_json, canonical_sha256, sha256_bytes
from pydantic import BaseModel


class _Inner(BaseModel):
    z: str
    a: int


class _Outer(BaseModel):
    beta: list[_Inner]
    alpha: str


def test_canonical_json_sorts_keys_and_is_compact() -> None:
    assert canonical_json({"b": 1, "a": {"d": 4, "c": 3}}) == '{"a":{"c":3,"d":4},"b":1}'


def test_canonical_json_preserves_unicode() -> None:
    value = {"z": "héllo", "a": "世界"}
    assert canonical_json(value) == '{"a":"世界","z":"héllo"}'


def test_canonical_json_serializes_pydantic_models() -> None:
    model = _Outer(beta=[_Inner(z="é", a=1)], alpha="x")
    assert canonical_json(model) == '{"alpha":"x","beta":[{"a":1,"z":"é"}]}'


def test_canonical_json_rejects_nan() -> None:
    with pytest.raises(ValueError):
        canonical_json({"value": float("nan")})


def test_known_sha256_digests() -> None:
    assert (
        canonical_sha256({"b": 1, "a": 2})
        == "sha256:d3626ac30a87e6f7a6428233b3c68299976865fa5508e4267c5415c76af7a772"
    )
    assert (
        canonical_sha256({"z": "héllo", "a": "世界"})
        == "sha256:373349455d690466ce59a312dbfc52d8412964a7e87e2cc6efb5ade44fae5cc8"
    )
    assert (
        sha256_bytes(b"abc")
        == "sha256:ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    )

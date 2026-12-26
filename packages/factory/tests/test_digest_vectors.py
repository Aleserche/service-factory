from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from service_factory.digest_vectors import verify_golden_digest_vectors

REPO_ROOT = Path(__file__).resolve().parents[3]
VECTORS_DIR = REPO_ROOT / "contracts" / "digest-vectors"
VECTORS_FILE = VECTORS_DIR / "pingpong.json"


def test_golden_digest_vectors_pass_and_cover_four_names() -> None:
    results = verify_golden_digest_vectors()
    assert set(results) == {
        "spec_digest",
        "plan_digest",
        "dod_digest",
        "template_manifest_digest",
    }
    assert results == {
        "spec_digest": "sha256:a862ff68ebb3a0cf0237cfbe239b15505f19220ddb151ee266d8aa9c87d531e8",
        "plan_digest": "sha256:a92abef9ef573360aa6e62ff759c733ba9a5574b23f08482ced969173f84fd0a",
        "dod_digest": "sha256:feffaaa402465c4ec657112c021a71a6860f3aa5747c4093650be995688b6c29",
        "template_manifest_digest": (
            "sha256:999908fe599d0c94e308bd0e5066590f7db7364c060c19b04e9a962e4ec3f9f6"
        ),
    }


def test_digest_vectors_contract_document_shape() -> None:
    document = json.loads(VECTORS_FILE.read_text(encoding="utf-8"))
    assert set(document) == {"schema_version", "vectors"}
    assert document["schema_version"] == "1"
    assert isinstance(document["vectors"], list)
    assert len(document["vectors"]) == 4
    for vector in document["vectors"]:
        assert set(vector) == {"name", "fixture", "digest"}
        assert vector["digest"].startswith("sha256:")
        assert len(vector["digest"]) == len("sha256:") + 64


def test_digest_vector_drift_fails_on_tampered_vector(tmp_path: Path) -> None:
    vectors_root = tmp_path / "vectors"
    vectors_root.mkdir()
    document = json.loads(VECTORS_FILE.read_text(encoding="utf-8"))
    for vector in document["vectors"]:
        if vector["name"] == "plan_digest":
            vector["digest"] = "sha256:" + "0" * 64
    (vectors_root / "pingpong.json").write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError) as exc:
        verify_golden_digest_vectors(vectors_root=vectors_root, project_root=REPO_ROOT)
    message = str(exc.value)
    assert "plan_digest" in message
    assert "expected sha256:" + "0" * 64 in message
    assert "actual sha256:a92abef9" in message


def test_digest_vector_drift_fails_on_tampered_fixture(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    shutil.copytree(REPO_ROOT / "specs" / "pingpong", project_root / "specs" / "pingpong")
    planner_fixture = project_root / "fixtures" / "scripted" / "default" / "planner" / "1.json"
    planner_fixture.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(
        REPO_ROOT / "fixtures" / "scripted" / "default" / "planner" / "1.json",
        planner_fixture,
    )
    manifest_target = (
        project_root
        / "packages"
        / "factory"
        / "src"
        / "service_factory"
        / "golden_path"
        / "template_manifest.json"
    )
    manifest_target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(
        REPO_ROOT
        / "packages"
        / "factory"
        / "src"
        / "service_factory"
        / "golden_path"
        / "template_manifest.json",
        manifest_target,
    )
    shutil.copytree(VECTORS_DIR, project_root / "contracts" / "digest-vectors")
    assert verify_golden_digest_vectors(project_root=project_root)

    data = json.loads(planner_fixture.read_text(encoding="utf-8"))
    data["structured"]["plan"]["operations"][0]["use_case"] = "tampered_use_case"
    planner_fixture.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError) as exc:
        verify_golden_digest_vectors(project_root=project_root)
    assert "plan_digest" in str(exc.value)

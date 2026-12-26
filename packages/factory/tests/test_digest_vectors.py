from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from service_factory.digest_vectors import verify_golden_digest_vectors

REPO_ROOT = Path(__file__).resolve().parents[3]
VECTORS_DIR = REPO_ROOT / "contracts" / "digest-vectors"
MANIFEST_DIGEST = "sha256:abc399a57e2ff247e4efc0dec75791f8edb9217e8db96d7a4077b72263f916d7"


def test_golden_digest_vectors_pass_and_cover_both_fixtures() -> None:
    results = verify_golden_digest_vectors()
    assert set(results) == {"pingpong", "echo-chain"}
    assert results["pingpong"] == {
        "spec_digest": "sha256:a862ff68ebb3a0cf0237cfbe239b15505f19220ddb151ee266d8aa9c87d531e8",
        "plan_digest": "sha256:a92abef9ef573360aa6e62ff759c733ba9a5574b23f08482ced969173f84fd0a",
        "dod_digest": "sha256:feffaaa402465c4ec657112c021a71a6860f3aa5747c4093650be995688b6c29",
        "template_manifest_digest": MANIFEST_DIGEST,
    }
    assert results["echo-chain"] == {
        "spec_digest": "sha256:e9675c76610e9daabdeef68baf5b9b737cda7aa0a406a31727803891d1ccaade",
        "plan_digest": "sha256:227edae9fd64de89b7aa1878e24f3393971ccb349c312d0520ce1f0c061457cf",
        "dod_digest": "sha256:0b7451bd94c8dedd9ac1d198f2c8e2f3c1edd1e6245ddd14db3e083de5de0054",
        "template_manifest_digest": MANIFEST_DIGEST,
    }


def test_digest_vectors_contract_documents_shape() -> None:
    files = sorted(VECTORS_DIR.glob("*.json"))
    assert [path.name for path in files] == ["echo-chain.json", "pingpong.json"]
    for path in files:
        document = json.loads(path.read_text(encoding="utf-8"))
        assert set(document) == {"schema_version", "vectors"}
        assert document["schema_version"] == "1"
        assert len(document["vectors"]) == 4
        for vector in document["vectors"]:
            assert set(vector) == {"name", "fixture", "digest"}
            assert vector["digest"].startswith("sha256:")
            assert len(vector["digest"]) == len("sha256:") + 64


def test_digest_vector_lookup_is_service_agnostic_for_arbitrary_vector_filename(
    tmp_path: Path,
) -> None:
    source = json.loads((VECTORS_DIR / "pingpong.json").read_text(encoding="utf-8"))
    custom = {
        "schema_version": "1",
        "vectors": [
            vector
            for vector in source["vectors"]
            if vector["name"] in {"spec_digest", "template_manifest_digest"}
        ],
    }
    vectors_root = tmp_path / "custom-vectors"
    vectors_root.mkdir()
    (vectors_root / "arbitrary-service-vectors.json").write_text(
        json.dumps(custom), encoding="utf-8"
    )
    results = verify_golden_digest_vectors(vectors_root=vectors_root, project_root=REPO_ROOT)
    assert set(results) == {"arbitrary-service-vectors"}
    assert results["arbitrary-service-vectors"]["spec_digest"] == source["vectors"][0]["digest"]


def test_digest_vector_drift_fails_on_tampered_vector(tmp_path: Path) -> None:
    vectors_root = tmp_path / "vectors"
    vectors_root.mkdir()
    for source in sorted(VECTORS_DIR.glob("*.json")):
        document = json.loads(source.read_text(encoding="utf-8"))
        if source.name == "pingpong.json":
            for vector in document["vectors"]:
                if vector["name"] == "plan_digest":
                    vector["digest"] = "sha256:" + "0" * 64
        (vectors_root / source.name).write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError) as exc:
        verify_golden_digest_vectors(vectors_root=vectors_root, project_root=REPO_ROOT)
    message = str(exc.value)
    assert "plan_digest" in message
    assert "expected sha256:" + "0" * 64 in message
    assert "actual sha256:a92abef9" in message


def test_digest_vector_drift_fails_on_tampered_fixture(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    shutil.copytree(REPO_ROOT / "specs" / "pingpong", project_root / "specs" / "pingpong")
    shutil.copytree(REPO_ROOT / "specs" / "echo-chain", project_root / "specs" / "echo-chain")
    for scenario in ("default", "echo-chain"):
        shutil.copytree(
            REPO_ROOT / "fixtures" / "scripted" / scenario / "planner",
            project_root / "fixtures" / "scripted" / scenario / "planner",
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

    planner_fixture = project_root / "fixtures" / "scripted" / "default" / "planner" / "1.json"
    data = json.loads(planner_fixture.read_text(encoding="utf-8"))
    data["structured"]["plan"]["operations"][0]["use_case"] = "tampered_use_case"
    planner_fixture.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError) as exc:
        verify_golden_digest_vectors(project_root=project_root)
    assert "plan_digest" in str(exc.value)

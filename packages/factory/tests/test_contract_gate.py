from __future__ import annotations

from pathlib import Path

from factory_harness.limits import LimitTracker, RunLimits
from factory_harness.redaction import Redactor
from service_factory.gates import runner as gate_runner
from service_factory.gates.evidence import GateEvidence
from service_factory.gates.identity import gate_input_digest


def _make_workspace(tmp_path: Path, test_source: str) -> Path:
    workspace = tmp_path / "workspace"
    (workspace / "src").mkdir(parents=True)
    (workspace / "tests" / "integration").mkdir(parents=True)
    (workspace / "tests" / "__init__.py").write_text("", encoding="utf-8")
    (workspace / "tests" / "integration" / "__init__.py").write_text("", encoding="utf-8")
    (workspace / "tests" / "integration" / "test_contract.py").write_text(
        test_source, encoding="utf-8"
    )
    return workspace


def _run_g5(
    workspace: Path,
    tmp_path: Path,
    required_nodes: tuple[str, ...] | None = None,
) -> GateEvidence:
    return gate_runner._gate_pytest(
        gate_id="G5",
        name="integration_tests",
        target="tests/integration",
        require_contract=True,
        required_contract_test_nodes=(
            required_nodes
            if required_nodes is not None
            else (gate_runner._FACTORY_CONTRACT_TEST_NODES[0],)
        ),
        workspace=workspace,
        run_dir=tmp_path / "run",
        limits=LimitTracker(RunLimits()),
        redactor=Redactor(),
        attempt=0,
    )


def test_g5_requires_exact_factory_contract_test_node(tmp_path: Path) -> None:
    workspace = _make_workspace(
        tmp_path,
        "def test_contract_http_kafka_schema() -> None:\n    assert True\n",
    )

    gate = _run_g5(workspace, tmp_path)

    assert gate.status == "fail"
    assert gate.facts["contract_test_nodes"] == []
    assert gate.facts["failed"] == 0
    assert gate.facts["errors"] == 0
    assert gate.facts["skipped"] == 0
    assert gate.facts["http_tests"] >= 1
    assert gate.facts["kafka_tests"] >= 1
    assert gate.facts["contract_schema_tests"] >= 1


def test_g5_passes_when_exact_factory_contract_node_passes(tmp_path: Path) -> None:
    workspace = _make_workspace(
        tmp_path,
        "def test_http_kafka_event_contract_schema() -> None:\n    assert True\n",
    )

    gate = _run_g5(workspace, tmp_path)

    assert gate.status == "pass"
    assert gate.facts["contract_test_nodes"] == [gate_runner._FACTORY_CONTRACT_TEST_NODES[0]]


def test_g5_fails_when_exact_factory_contract_node_fails(tmp_path: Path) -> None:
    workspace = _make_workspace(
        tmp_path,
        "def test_http_kafka_event_contract_schema() -> None:\n    assert False\n",
    )

    gate = _run_g5(workspace, tmp_path)

    assert gate.status == "fail"
    assert gate.facts["failed"] == 1
    assert gate.facts["contract_test_nodes"] == []


def test_g5_gate_definition_declares_required_contract_nodes(tmp_path: Path) -> None:
    definitions = gate_runner._gate_definitions()
    assert definitions["G5"]["required_contract_test_nodes"] == list(
        gate_runner._FACTORY_CONTRACT_TEST_NODES
    )
    assert (
        "tests.integration.test_contract::test_http_kafka_event_contract_schema"
        in (definitions["G5"]["required_contract_test_nodes"])
    )
    assert any(
        "test_runtime_surfaces" in node
        for node in definitions["G5"]["required_contract_test_nodes"]
    )
    assert "required_contract_test_nodes" not in definitions["G4"]

    workspace = _make_workspace(
        tmp_path,
        "def test_http_kafka_event_contract_schema() -> None:\n    assert True\n",
    )
    environment = gate_runner._environment(workspace)
    original = gate_input_digest(
        workspace=workspace,
        gate_id="G5",
        gate_definition=definitions["G5"],
        environment=environment,
    )
    modified_definition = {
        **definitions["G5"],
        "required_contract_test_nodes": ["tests.integration.test_contract::test_other"],
    }
    modified = gate_input_digest(
        workspace=workspace,
        gate_id="G5",
        gate_definition=modified_definition,
        environment=environment,
    )
    assert modified != original


def test_g5_requires_factory_runtime_surface_nodes(tmp_path: Path) -> None:
    workspace = _make_workspace(
        tmp_path,
        "def test_http_kafka_event_contract_schema() -> None:\n    assert True\n",
    )
    runtime_nodes = tuple(
        node for node in gate_runner._FACTORY_CONTRACT_TEST_NODES if "test_runtime_surfaces" in node
    )
    assert runtime_nodes
    gate = _run_g5(
        workspace,
        tmp_path,
        required_nodes=gate_runner._FACTORY_CONTRACT_TEST_NODES,
    )
    assert gate.status == "fail"
    assert (
        "tests.integration.test_runtime_surfaces::test_http_metric_labels_are_bounded"
        not in (gate.facts["contract_test_nodes"])
    )

    runtime_source = "".join(
        f"def {node.split('::', 1)[1]}() -> None:\n    assert True\n\n" for node in runtime_nodes
    )
    (workspace / "tests" / "integration" / "test_runtime_surfaces.py").write_text(
        runtime_source, encoding="utf-8"
    )
    gate = _run_g5(
        workspace,
        tmp_path,
        required_nodes=gate_runner._FACTORY_CONTRACT_TEST_NODES,
    )
    assert gate.status == "pass"
    assert set(gate.facts["contract_test_nodes"]) == set(gate_runner._FACTORY_CONTRACT_TEST_NODES)


def test_g5_does_not_count_skipped_exact_node_with_passing_bystander(tmp_path: Path) -> None:
    workspace = _make_workspace(
        tmp_path,
        "import pytest\n\n"
        "@pytest.mark.skip(reason='not exercised')\n"
        "def test_http_kafka_event_contract_schema():\n"
        "    pass\n\n"
        "def test_contract_http_kafka_bystander():\n"
        "    pass\n",
    )
    gate = _run_g5(workspace, tmp_path)

    assert gate.status == "fail"
    assert gate.facts["skipped"] == 1
    assert gate.facts["contract_test_nodes"] == []

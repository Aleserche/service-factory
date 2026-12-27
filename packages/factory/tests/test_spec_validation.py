from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest
import yaml
from service_factory.spec.deterministic import RULE_IDS, run_deterministic_validation
from service_factory.spec.models import (
    CheckResult,
    DeterministicValidation,
    HttpSmokeCheck,
    KafkaEventCheck,
    ValidationFinding,
    verdict_from_deterministic,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
PINGPONG_DIR = REPO_ROOT / "specs" / "pingpong"
PINGPONG_SPEC_DIGEST = "sha256:a862ff68ebb3a0cf0237cfbe239b15505f19220ddb151ee266d8aa9c87d531e8"
PINGPONG_PURPOSE = (
    'purpose: "Accepts a ping over HTTP and synchronously publishes one pong event '
    'to Kafka before returning 202."'
)


def _copy_pingpong(tmp_path: Path) -> Path:
    destination = tmp_path / "spec"
    shutil.copytree(PINGPONG_DIR, destination)
    return destination


def _replace(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text, f"{old!r} not found in {path}"
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def _find(
    result: DeterministicValidation,
    *,
    code: str,
    rule_id: str | None = None,
    location_prefix: str | None = None,
    feature: str | None = None,
) -> ValidationFinding:
    for finding in result.errors:
        if finding.code != code:
            continue
        if rule_id is not None and finding.rule_id != rule_id:
            continue
        if location_prefix is not None and not finding.location.startswith(location_prefix):
            continue
        if feature is not None and finding.feature != feature:
            continue
        return finding
    raise AssertionError(
        f"no finding code={code} rule={rule_id} prefix={location_prefix} feature={feature}; "
        f"got {[(f.code, f.rule_id, f.location, f.feature) for f in result.errors]}"
    )


@pytest.mark.parametrize("status", ["422", "503"])
def test_error_response_requires_problem_json(tmp_path: Path, status: str) -> None:
    spec_dir = _copy_pingpong(tmp_path)
    path = spec_dir / "contracts" / "openapi.yaml"
    document = yaml.safe_load(path.read_bytes())
    content = document["paths"]["/ping"]["post"]["responses"][status]["content"]
    content["Application/JSON; charset=utf-8"] = content.pop("application/problem+json")
    path.write_text(yaml.safe_dump(document), encoding="utf-8")

    result = run_deterministic_validation(spec_dir)

    finding = _find(
        result, code="unsupported_feature", rule_id="contracts_api", feature="content_type"
    )
    assert status in finding.location
    assert "Error responses must use application/problem+json" in finding.message


def test_pingpong_fixture_passes_and_normalizes() -> None:
    result = run_deterministic_validation(PINGPONG_DIR)

    assert result.errors == []
    assert result.warnings == []
    assert result.checks == [CheckResult(rule_id=rule_id, status="pass") for rule_id in RULE_IDS]
    assert result.spec is not None
    spec = result.spec
    assert result.spec_digest == PINGPONG_SPEC_DIGEST
    assert spec.spec_digest == PINGPONG_SPEC_DIGEST
    assert spec.schema_version == "1"
    assert spec.api_version == "service-factory/v1"
    assert spec.service_name == "pingpong"
    assert spec.requires == ["http_api", "kafka_producer", "prometheus_metrics"]

    assert len(spec.api) == 1
    operation = spec.api[0]
    assert operation.method == "POST"
    assert operation.path == "/ping"
    assert operation.operation_id == "ping"
    assert operation.request_schema is not None
    assert operation.request_schema["required"] == ["message"]
    assert operation.request_schema["properties"]["message"]["minLength"] == 1
    assert operation.request_schema["properties"]["message"]["maxLength"] == 256
    responses = {response.status_code: response for response in operation.responses}
    assert set(responses) == {202, 422, 503}
    accepted = responses[202]
    assert accepted.content_type == "application/json"
    assert accepted.body_schema is not None
    assert accepted.body_schema["required"] == ["ping_id", "status"]
    assert accepted.body_schema["properties"]["status"]["enum"] == ["accepted"]
    assert accepted.body_schema["properties"]["ping_id"] == {"type": "string", "format": "uuid"}
    assert responses[422].content_type == "application/problem+json"
    assert responses[503].content_type == "application/problem+json"

    assert len(spec.events) == 1
    event = spec.events[0]
    assert event.name == "pong"
    assert event.role == "produced"
    assert event.topic == "pingpong.pongs.v1"
    assert event.key == "ping_id"
    assert event.schema_version == 1
    assert "data" in event.payload_schema["properties"]

    assert len(spec.dod) == 2
    first, second = spec.dod
    assert isinstance(first, HttpSmokeCheck)
    assert first.id == "ping-accepted"
    assert first.method == "POST"
    assert first.path == "/ping"
    assert first.request_body == {"message": "ping ${run_marker}"}
    assert first.expect_status == 202
    assert first.capture == {"ping_id": "$.ping_id"}
    assert isinstance(second, KafkaEventCheck)
    assert second.id == "pong-emitted"
    assert second.after == "ping-accepted"
    assert second.event == "pong"
    assert second.key == "${ping_id}"
    assert second.match == {
        "data.ping_id": "${ping_id}",
        "data.message": "ping ${run_marker}",
    }
    assert second.timeout_s == 30

    verdict = verdict_from_deterministic(result)
    assert verdict.schema_version == "1"
    assert verdict.status == "pass"
    assert verdict.spec_digest == PINGPONG_SPEC_DIGEST
    assert verdict.errors == []
    assert verdict.warnings == []
    assert verdict.checks == result.checks


def test_deterministic_validation_is_read_only(tmp_path: Path) -> None:
    spec_dir = _copy_pingpong(tmp_path)
    before = {
        str(path.relative_to(tmp_path)): path.read_bytes()
        for path in sorted(tmp_path.rglob("*"))
        if path.is_file()
    }

    result = run_deterministic_validation(spec_dir)
    assert result.errors == []

    after = {
        str(path.relative_to(tmp_path)): path.read_bytes()
        for path in sorted(tmp_path.rglob("*"))
        if path.is_file()
    }
    assert before == after
    for forbidden in ("workspace", "build", "dist", "runs"):
        assert not (tmp_path / forbidden).exists()
        assert not (spec_dir / forbidden).exists()


def test_verdict_merges_semantic_findings_by_severity() -> None:
    base = DeterministicValidation(
        spec=None,
        checks=[CheckResult(rule_id="spec_schema", status="pass")],
        errors=[],
        warnings=[],
        spec_digest="sha256:" + "0" * 64,
    )
    semantic_error = ValidationFinding(
        code="semantic_contradiction",
        rule_id="semantic_review",
        location="spec.yaml:purpose",
        message="purpose contradicts contract",
    )
    semantic_warning = ValidationFinding(
        code="semantic_incomplete",
        rule_id="semantic_review",
        location="spec.yaml:dod[0]",
        message="consider another smoke check",
        severity="warning",
    )
    rejected = verdict_from_deterministic(base, [semantic_error, semantic_warning])
    assert rejected.status == "rejected"
    assert rejected.errors == [semantic_error]
    assert rejected.warnings == [semantic_warning]
    assert rejected.checks == base.checks
    assert rejected.spec_digest == base.spec_digest

    accepted = verdict_from_deterministic(base, [semantic_warning])
    assert accepted.status == "pass"
    assert accepted.errors == []
    assert accepted.warnings == [semantic_warning]

    deterministic_error = ValidationFinding(
        code="spec_schema_error",
        rule_id="spec_schema",
        location="spec.yaml:service.name",
        message="invalid name",
    )
    base_with_error = DeterministicValidation(
        spec=None,
        checks=[CheckResult(rule_id="spec_schema", status="fail")],
        errors=[deterministic_error],
        warnings=[],
        spec_digest=base.spec_digest,
    )
    merged = verdict_from_deterministic(base_with_error, [semantic_warning])
    assert merged.status == "rejected"
    assert merged.errors == [deterministic_error]
    assert merged.warnings == [semantic_warning]
    assert merged.checks == base_with_error.checks


def test_invalid_spec_digest_fallback_is_always_sha256(tmp_path: Path) -> None:
    spec_dir = _copy_pingpong(tmp_path)
    _replace(spec_dir / "spec.yaml", "api_version: service-factory/v1", "api_version: [oops")
    result = run_deterministic_validation(spec_dir)
    assert result.spec is None
    assert result.errors
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", result.spec_digest)

    missing = run_deterministic_validation(tmp_path / "does-not-exist")
    assert missing.spec is None
    assert missing.errors
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", missing.spec_digest)


def test_spec_schema_errors_have_locations(tmp_path: Path) -> None:
    spec_dir = _copy_pingpong(tmp_path)
    _replace(spec_dir / "spec.yaml", "  name: pingpong", "  name: Ping_Pong")
    result = run_deterministic_validation(spec_dir)
    finding = _find(
        result,
        code="spec_schema_error",
        rule_id="spec_schema",
        location_prefix="spec.yaml:service.name",
    )
    assert finding.location == "spec.yaml:service.name"
    assert result.spec is None
    checks = {check.rule_id: check.status for check in result.checks}
    assert checks["spec_schema"] == "fail"
    assert checks["contracts_api"] == "pass"

    missing_dir = _copy_pingpong(tmp_path / "missing")
    spec_path = missing_dir / "spec.yaml"
    lines = [
        line
        for line in spec_path.read_text(encoding="utf-8").splitlines()
        if not line.startswith("purpose:")
    ]
    spec_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    missing_result = run_deterministic_validation(missing_dir)
    _find(
        missing_result,
        code="spec_schema_error",
        rule_id="spec_schema",
        location_prefix="spec.yaml:purpose",
    )


def test_unsupported_capability_and_requires_mismatch(tmp_path: Path) -> None:
    unsupported = _copy_pingpong(tmp_path / "unsupported")
    _replace(
        unsupported / "spec.yaml",
        "requires: [http_api, kafka_producer, prometheus_metrics]",
        "requires: [http_api, kafka_producer, prometheus_metrics, postgres]",
    )
    result = run_deterministic_validation(unsupported)
    finding = _find(
        result,
        code="unsupported_feature",
        rule_id="golden_path_profile",
        location_prefix="spec.yaml:requires[3]",
        feature="postgres",
    )
    assert finding.feature == "postgres"
    assert finding.location == "spec.yaml:requires[3]"

    mismatch = _copy_pingpong(tmp_path / "mismatch")
    _replace(
        mismatch / "spec.yaml",
        "requires: [http_api, kafka_producer, prometheus_metrics]",
        "requires: [http_api, prometheus_metrics]",
    )
    mismatch_result = run_deterministic_validation(mismatch)
    inconsistency = _find(
        mismatch_result,
        code="contract_inconsistency",
        rule_id="golden_path_profile",
        location_prefix="spec.yaml:requires",
    )
    assert inconsistency.location == "spec.yaml:requires"
    assert {check.rule_id: check.status for check in mismatch_result.checks}[
        "golden_path_profile"
    ] == "fail"


def test_openapi_unsupported_constructs(tmp_path: Path) -> None:
    put_dir = _copy_pingpong(tmp_path / "put")
    _replace(put_dir / "contracts/openapi.yaml", "    post:\n", "    put:\n")
    put_result = run_deterministic_validation(put_dir)
    put_finding = _find(
        put_result,
        code="unsupported_feature",
        rule_id="contracts_api",
        location_prefix="contracts/openapi.yaml:paths./ping.put",
        feature="put_method",
    )
    assert put_finding.feature == "put_method"
    assert put_finding.location == "contracts/openapi.yaml:paths./ping.put"

    security_dir = _copy_pingpong(tmp_path / "security")
    api_path = security_dir / "contracts/openapi.yaml"
    api_path.write_text(
        api_path.read_text(encoding="utf-8") + "security:\n  - bearerAuth: []\n",
        encoding="utf-8",
    )
    security_result = run_deterministic_validation(security_dir)
    security_finding = _find(
        security_result,
        code="unsupported_feature",
        rule_id="contracts_api",
        location_prefix="contracts/openapi.yaml:security",
        feature="security",
    )
    assert security_finding.location == "contracts/openapi.yaml:security"

    webhooks_dir = _copy_pingpong(tmp_path / "webhooks")
    api_path = webhooks_dir / "contracts/openapi.yaml"
    api_path.write_text(
        api_path.read_text(encoding="utf-8") + "webhooks: {}\n",
        encoding="utf-8",
    )
    webhooks_result = run_deterministic_validation(webhooks_dir)
    _find(
        webhooks_result,
        code="unsupported_feature",
        rule_id="contracts_api",
        location_prefix="contracts/openapi.yaml:webhooks",
        feature="webhooks",
    )

    templating_dir = _copy_pingpong(tmp_path / "templating")
    _replace(templating_dir / "contracts/openapi.yaml", "  /ping:\n", "  /ping/{id}:\n")
    templating_result = run_deterministic_validation(templating_dir)
    _find(
        templating_result,
        code="unsupported_feature",
        rule_id="contracts_api",
        location_prefix="contracts/openapi.yaml:paths./ping/{id}",
        feature="path_templating",
    )

    multipart_dir = _copy_pingpong(tmp_path / "multipart")
    _replace(
        multipart_dir / "contracts/openapi.yaml",
        "          application/json:\n",
        "          multipart/form-data:\n",
    )
    multipart_result = run_deterministic_validation(multipart_dir)
    _find(
        multipart_result,
        code="unsupported_feature",
        rule_id="contracts_api",
        location_prefix="contracts/openapi.yaml:paths./ping.post.requestBody.content",
        feature="multipart",
    )


def test_events_validation_errors(tmp_path: Path) -> None:
    topic_dir = _copy_pingpong(tmp_path / "topic")
    _replace(
        topic_dir / "contracts/events.yaml",
        "topic: pingpong.pongs.v1",
        "topic: PingPong_Pongs",
    )
    topic_result = run_deterministic_validation(topic_dir)
    finding = _find(
        topic_result,
        code="contract_parse_error",
        rule_id="contracts_events",
        location_prefix="contracts/events.yaml:events[0].topic",
    )
    assert finding.location == "contracts/events.yaml:events[0].topic"

    schema_dir = _copy_pingpong(tmp_path / "schema")
    (schema_dir / "contracts/events.yaml").write_text(
        "events:\n"
        "  - name: pong\n"
        "    role: produced\n"
        "    topic: pingpong.pongs.v1\n"
        "    key: ping_id\n"
        "    schema_version: 1\n"
        "    schema: not-a-schema\n",
        encoding="utf-8",
    )
    schema_result = run_deterministic_validation(schema_dir)
    schema_finding = _find(
        schema_result,
        code="unsupported_feature",
        rule_id="contracts_events",
        location_prefix="contracts/events.yaml:events[0].schema",
        feature="non_json_schema_payload",
    )
    assert schema_finding.feature == "non_json_schema_payload"


def test_dod_reference_and_structure_errors(tmp_path: Path) -> None:
    refs_dir = _copy_pingpong(tmp_path / "refs")
    spec_path = refs_dir / "spec.yaml"
    _replace(spec_path, "    after: ping-accepted\n", "    after: missing-check\n")
    _replace(spec_path, "    event: pong\n", "    event: nonexistent-event\n")
    _replace(spec_path, '    key: "${ping_id}"\n', '    key: "${missing_capture}"\n')
    refs_result = run_deterministic_validation(refs_dir)
    _find(
        refs_result,
        code="dod_reference_error",
        rule_id="dod_checks",
        location_prefix="spec.yaml:dod[1].after",
    )
    _find(
        refs_result,
        code="dod_reference_error",
        rule_id="dod_checks",
        location_prefix="spec.yaml:dod[1].event",
    )
    _find(
        refs_result,
        code="dod_reference_error",
        rule_id="dod_checks",
        location_prefix="spec.yaml:dod[1].key",
    )

    duplicate_dir = _copy_pingpong(tmp_path / "duplicate")
    _replace(
        duplicate_dir / "spec.yaml",
        "  - id: pong-emitted\n",
        "  - id: ping-accepted\n",
    )
    duplicate_result = run_deterministic_validation(duplicate_dir)
    duplicate_finding = _find(
        duplicate_result,
        code="dod_invalid",
        rule_id="dod_checks",
        location_prefix="spec.yaml:dod[1].id",
    )
    assert duplicate_finding.location == "spec.yaml:dod[1].id"

    capture_dir = _copy_pingpong(tmp_path / "capture")
    _replace(
        capture_dir / "spec.yaml",
        '      ping_id: "$.ping_id"',
        '      ping_id: "ping_id"',
    )
    capture_result = run_deterministic_validation(capture_dir)
    capture_finding = _find(
        capture_result,
        code="dod_invalid",
        rule_id="dod_checks",
        location_prefix="spec.yaml:dod[0].capture.ping_id",
    )
    assert capture_finding.location == "spec.yaml:dod[0].capture.ping_id"


def test_sensitive_data_scan_findings_do_not_echo_values(tmp_path: Path) -> None:
    secret_dir = _copy_pingpong(tmp_path / "secret")
    _replace(
        secret_dir / "spec.yaml",
        PINGPONG_PURPOSE,
        'purpose: "Uses Authorization: Bearer abcdef1234567890 to accept a ping."',
    )
    secret_result = run_deterministic_validation(secret_dir)
    secret_finding = _find(
        secret_result,
        code="secret_detected",
        rule_id="sensitive_data_scan",
        location_prefix="spec.yaml:line",
    )
    assert secret_finding.location.startswith("spec.yaml:line")
    assert "abcdef1234567890" not in secret_finding.message
    assert "abcdef1234567890" not in secret_finding.location
    for finding in secret_result.errors:
        assert "abcdef1234567890" not in finding.message
        assert "abcdef1234567890" not in finding.location

    private_dir = _copy_pingpong(tmp_path / "private")
    _replace(
        private_dir / "spec.yaml",
        PINGPONG_PURPOSE,
        'purpose: "Accepts a ping from kafka.lab.svc and publishes a pong event."',
    )
    private_result = run_deterministic_validation(private_dir)
    private_finding = _find(
        private_result,
        code="private_address_detected",
        rule_id="sensitive_data_scan",
        location_prefix="spec.yaml:line",
    )
    assert private_finding.location.startswith("spec.yaml:line")
    assert "kafka.lab.svc" not in private_finding.message
    assert "kafka.lab.svc" not in private_finding.location


def test_schema_property_names_do_not_trigger_secret_scan(tmp_path: Path) -> None:
    spec_dir = _copy_pingpong(tmp_path)
    api_path = spec_dir / "contracts" / "openapi.yaml"
    old = (
        "                  status:\n"
        "                    type: string\n"
        "                    enum: [accepted]\n"
    )
    new = (
        old + "                  token:\n"
        "                    type: string\n"
        "                  password:\n"
        "                    type: string\n"
        "                  api_key:\n"
        "                    type: string\n"
    )
    _replace(api_path, old, new)

    result = run_deterministic_validation(spec_dir)

    assert result.errors == []
    assert result.spec is not None
    body_schema = result.spec.api[0].responses[0].body_schema
    assert body_schema is not None
    properties = body_schema["properties"]
    assert {"token", "password", "api_key"} <= set(properties)


def test_noncanonical_contract_paths_are_rejected(tmp_path: Path) -> None:
    api_dir = _copy_pingpong(tmp_path / "api")
    (api_dir / "api").mkdir(parents=True)
    shutil.copyfile(
        api_dir / "contracts" / "openapi.yaml",
        api_dir / "api" / "openapi.yaml",
    )
    _replace(
        api_dir / "spec.yaml",
        "  api: contracts/openapi.yaml",
        "  api: api/openapi.yaml",
    )
    api_result = run_deterministic_validation(api_dir)
    api_finding = _find(
        api_result,
        code="spec_schema_error",
        rule_id="spec_schema",
        location_prefix="spec.yaml:contracts.api",
    )
    assert api_finding.location == "spec.yaml:contracts.api"
    assert api_result.spec is None

    events_dir = _copy_pingpong(tmp_path / "events")
    (events_dir / "events").mkdir(parents=True)
    shutil.copyfile(
        events_dir / "contracts" / "events.yaml",
        events_dir / "events" / "events.yaml",
    )
    _replace(
        events_dir / "spec.yaml",
        "  events: contracts/events.yaml",
        "  events: events/events.yaml",
    )
    events_result = run_deterministic_validation(events_dir)
    events_finding = _find(
        events_result,
        code="spec_schema_error",
        rule_id="spec_schema",
        location_prefix="spec.yaml:contracts.events",
    )
    assert events_finding.location == "spec.yaml:contracts.events"
    assert events_result.spec is None


def test_escaping_and_dangling_contract_symlinks_are_rejected(tmp_path: Path) -> None:
    spec_dir = _copy_pingpong(tmp_path)
    outside_api = tmp_path / "outside-openapi.yaml"
    outside_api.write_text(
        (spec_dir / "contracts" / "openapi.yaml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    api_path = spec_dir / "contracts" / "openapi.yaml"
    api_path.unlink()
    api_path.symlink_to(outside_api)

    events_path = spec_dir / "contracts" / "events.yaml"
    events_path.unlink()
    events_path.symlink_to(tmp_path / "missing-events.yaml")

    result = run_deterministic_validation(spec_dir)

    assert result.spec is None
    api_finding = _find(
        result,
        code="contract_parse_error",
        rule_id="contracts_api",
        location_prefix="spec.yaml:contracts.api",
    )
    assert api_finding.location == "spec.yaml:contracts.api"
    events_finding = _find(
        result,
        code="contract_parse_error",
        rule_id="contracts_events",
        location_prefix="spec.yaml:contracts.events",
    )
    assert events_finding.location == "spec.yaml:contracts.events"


def test_openapi_version_must_match_3_1_or_3_1_x(tmp_path: Path) -> None:
    for index, version in enumerate(("3.10.0", "3.1foo", "3.2.0")):
        spec_dir = _copy_pingpong(tmp_path / f"version-{index}")
        _replace(
            spec_dir / "contracts" / "openapi.yaml",
            "openapi: 3.1.0",
            f"openapi: {version}",
        )
        result = run_deterministic_validation(spec_dir)
        finding = _find(
            result,
            code="contract_parse_error",
            rule_id="contracts_api",
            location_prefix="contracts/openapi.yaml:openapi",
        )
        assert finding.location == "contracts/openapi.yaml:openapi"
        assert result.spec is None


def test_private_ipv4_in_spec_is_rejected(tmp_path: Path) -> None:
    spec_dir = _copy_pingpong(tmp_path)
    _replace(
        spec_dir / "spec.yaml",
        PINGPONG_PURPOSE,
        'purpose: "Accepts a ping forwarded from 10.20.30.40 and publishes a pong event."',
    )
    result = run_deterministic_validation(spec_dir)
    finding = _find(
        result,
        code="private_address_detected",
        rule_id="sensitive_data_scan",
        location_prefix="spec.yaml:line",
    )
    assert finding.location.startswith("spec.yaml:line")
    assert "10.20.30.40" not in finding.message


def test_invalid_event_json_schema_type_is_rejected(tmp_path: Path) -> None:
    spec_dir = _copy_pingpong(tmp_path)
    events_path = spec_dir / "contracts" / "events.yaml"
    _replace(
        events_path,
        "      type: object\n      required: [event_id",
        "      type: banana\n      required: [event_id",
    )
    result = run_deterministic_validation(spec_dir)
    finding = _find(
        result,
        code="unsupported_feature",
        rule_id="contracts_events",
        location_prefix="contracts/events.yaml:events[0].schema.type",
        feature="non_json_schema_payload",
    )
    assert finding.location == "contracts/events.yaml:events[0].schema.type"


def test_get_operation_and_consumed_event_pass_deterministically(tmp_path: Path) -> None:
    spec_dir = tmp_path / "statusconsumer"
    (spec_dir / "contracts").mkdir(parents=True)
    (spec_dir / "spec.yaml").write_text(
        """\
api_version: service-factory/v1
service:
  name: statusconsumer
purpose: "Exposes status over HTTP GET and consumes lifecycle events from Kafka."
requires: [http_api, kafka_consumer]
contracts:
  api: contracts/openapi.yaml
  events: contracts/events.yaml
dod:
  - id: status-ok
    type: http_smoke
    method: GET
    path: /status
    expect_status: 200
    expect_json_fields:
      status: ok
""",
        encoding="utf-8",
    )
    (spec_dir / "contracts" / "openapi.yaml").write_text(
        """\
openapi: 3.1.0
info:
  title: Status
  version: 0.1.0
paths:
  /status:
    get:
      operationId: getStatus
      responses:
        "200":
          description: Status response
          content:
            application/json:
              schema:
                type: object
                required: [status]
                additionalProperties: false
                properties:
                  status:
                    type: string
                    enum: [ok]
""",
        encoding="utf-8",
    )
    (spec_dir / "contracts" / "events.yaml").write_text(
        """\
events:
  - name: lifecycle
    role: consumed
    topic: status.lifecycle.v1
    key: id
    schema_version: 1
    schema:
      type: object
      required: [id]
      additionalProperties: false
      properties:
        id:
          type: string
""",
        encoding="utf-8",
    )

    result = run_deterministic_validation(spec_dir)

    assert result.errors == []
    assert result.spec is not None
    assert result.spec.api[0].method == "GET"
    assert result.spec.api[0].path == "/status"
    assert len(result.spec.events) == 1
    assert result.spec.events[0].role == "consumed"

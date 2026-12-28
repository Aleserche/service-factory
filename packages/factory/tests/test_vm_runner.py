from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from service_factory import vm_runner
from service_factory.vm_runner import (
    DEFAULT_PUSHGATEWAY_PORT,
    ENV_PUSHGATEWAY_URL,
    ENV_VM_HOST,
    REMOTE_CONFIG_DIR,
    REMOTE_LIVE_CONFIG,
    REMOTE_LIVE_CONFIG_CONTAINER,
    REMOTE_META_DIR,
    REMOTE_REPO_DIR,
    REMOTE_ROOT,
    REMOTE_RUNS_DIR,
    REMOTE_SECRETS_ENV,
    RUNNER_IMAGE_REPO,
    RunMetadata,
    SshTransport,
    VmRunner,
    docker_run_argv,
    image_tag_for_revision,
    main,
    validate_model_id,
    validate_run_id,
    validate_spec_folder,
)

SHA = "0123456789abcdef0123456789abcdef01234567"
IMAGE = f"{RUNNER_IMAGE_REPO}:{SHA[:12]}"
RUN_ID_A = "20261227T120000Z-pingpong-a1b2c3"
RUN_ID_B = "20261227T120000Z-pingpong-d4e5f6"
META_PATH_A = f"{REMOTE_META_DIR}/{RUN_ID_A}.json"


@dataclass
class Result:
    returncode: int = 0
    stdout: str = ""
    stderr: str = ""


@dataclass
class Call:
    kind: str
    argv: list[str] | None = None
    input_text: str | None = None
    source: str | None = None
    destination: str | None = None
    excludes: list[str] | None = None
    includes: list[str] | None = None


class FakeTransport:
    def __init__(self, handler: Any | None = None) -> None:
        self.handler = handler
        self.calls: list[Call] = []
        self._lock = threading.Lock()

    def run(self, argv: list[str], input_text: str | None = None) -> Result:
        with self._lock:
            self.calls.append(Call("run", argv=list(argv), input_text=input_text))
        if self.handler is not None:
            return self.handler(list(argv), input_text)
        return Result()

    def rsync(
        self,
        source: str,
        destination: str,
        excludes: list[str],
        includes: list[str] | None = None,
    ) -> Result:
        with self._lock:
            self.calls.append(
                Call(
                    "rsync",
                    source=source,
                    destination=destination,
                    excludes=list(excludes),
                    includes=list(includes or []),
                )
            )
        if self.handler is not None:
            return self.handler(["rsync", source, destination], None)
        return Result()

    def run_calls(self) -> list[Call]:
        return [call for call in self.calls if call.kind == "run"]

    def docker_run_calls(self) -> list[list[str]]:
        return [
            call.argv
            for call in self.run_calls()
            if call.argv is not None and call.argv[:2] == ["docker", "run"]
        ]


def _arg_after(argv: list[str], flag: str) -> str:
    return argv[argv.index(flag) + 1]


def _env_value(argv: list[str], key: str) -> str | None:
    prefix = f"{key}="
    for index, item in enumerate(argv):
        if item == "-e" and index + 1 < len(argv) and argv[index + 1].startswith(prefix):
            return argv[index + 1][len(prefix) :]
    return None


def _command_after_image(argv: list[str], image: str = IMAGE) -> list[str]:
    return argv[argv.index(image) + 1 :]


def _env_handler(
    *,
    secrets: bool = True,
    pricing: bool = False,
    acceptance: bool = False,
    live_config: bool = False,
    docker: Any | None = None,
    other: Any | None = None,
) -> Any:
    def handler(argv: list[str], input_text: str | None) -> Result:
        if argv[:2] == ["test", "-f"]:
            path = argv[2]
            exists = {
                REMOTE_SECRETS_ENV: secrets,
                f"{REMOTE_CONFIG_DIR}/pricing.json": pricing,
                f"{REMOTE_CONFIG_DIR}/acceptance.json": acceptance,
                REMOTE_LIVE_CONFIG: live_config,
            }.get(path)
            if exists is None:
                return Result(2)
            return Result(0 if exists else 1)
        if argv[:2] == ["docker", "run"] and docker is not None:
            return docker(argv, input_text)
        if other is not None:
            return other(argv, input_text)
        return Result()

    return handler


def _metadata_handler(
    metadata: RunMetadata | None,
    *,
    env: Any | None = None,
    docker: Any | None = None,
    economics: str | None = None,
    pricing: bool = False,
    acceptance: bool = False,
    live_config: bool = False,
) -> Any:
    base = _env_handler(
        pricing=pricing,
        acceptance=acceptance,
        live_config=live_config,
        docker=docker,
        other=env,
    )

    def handler(argv: list[str], input_text: str | None) -> Result:
        if argv[:2] == ["test", "-f"]:
            return base(argv, input_text)
        if argv[:1] == ["cat"] and metadata is not None and argv[1] == META_PATH_A:
            return Result(0, metadata.to_json())
        if argv[:1] == ["cat"] and economics is not None and argv[1].endswith("economics.json"):
            return Result(0, economics)
        if env is not None:
            result = env(argv, input_text)
            if result is not None:
                return result
        if argv[:2] == ["docker", "run"]:
            if docker is not None:
                return docker(argv, input_text)
            return Result(0)
        return Result(1, "", "not found")

    return handler


@pytest.fixture(autouse=True)
def _revision(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vm_runner, "_local_revision", lambda repo: SHA)


def _runner(
    transport: FakeTransport,
    *,
    host: str = "factory-vm",
    pushgateway_url: str | None = None,
    local_repo: Path | None = None,
) -> VmRunner:
    return VmRunner(
        host,
        local_repo if local_repo is not None else Path("/home/al/projects/my/service-factory"),
        transport=transport,
        pushgateway_url=pushgateway_url,
    )


def test_constants() -> None:
    assert ENV_VM_HOST == "FACTORY_VM_HOST"
    assert ENV_PUSHGATEWAY_URL == "FACTORY_PUSHGATEWAY_URL"
    assert REMOTE_ROOT == "/srv/factory"
    assert REMOTE_RUNS_DIR == "/srv/factory/runs"
    assert REMOTE_CONFIG_DIR == "/srv/factory/config"
    assert REMOTE_LIVE_CONFIG == "/srv/factory/config/factory.live.toml"
    assert REMOTE_LIVE_CONFIG_CONTAINER == "/factory-config/factory.live.toml"
    assert REMOTE_META_DIR == "/srv/factory/meta"
    assert REMOTE_REPO_DIR == "/srv/factory/repo"
    assert REMOTE_SECRETS_ENV == "/etc/factory/secrets.env"
    assert RUNNER_IMAGE_REPO == "service-factory-runner"
    assert DEFAULT_PUSHGATEWAY_PORT == 30991


@pytest.mark.parametrize(
    "value",
    [
        "20261227T120000Z-demo-a1b2c3",
        "run-1",
        "A",
        "a" * 128,
    ],
)
def test_validate_run_id_accepts(value: str) -> None:
    assert validate_run_id(value) == value


@pytest.mark.parametrize(
    "value",
    ["", " ", "-run", "../run", "a/b", "a b", "run\n", "a" * 129, "run\x00", "run.x/"],
)
def test_validate_run_id_rejects(value: str) -> None:
    with pytest.raises(ValueError):
        validate_run_id(value)


@pytest.mark.parametrize(
    "value",
    [
        "deepseek-v4.1-flash",
        "openai/gpt-6.2-sol",
        "provider:model+tag",
        "model_a",
        "A1",
    ],
)
def test_validate_model_id_accepts(value: str) -> None:
    assert validate_model_id(value) == value


@pytest.mark.parametrize(
    "value",
    ["", " ", "-model", "model name", "model\nname", "model\tname", "model\x00", " model"],
)
def test_validate_model_id_rejects(value: str) -> None:
    with pytest.raises(ValueError):
        validate_model_id(value)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("specs/pingpong", "specs/pingpong"),
        ("specs/./pingpong", "specs/pingpong"),
        ("specs//pingpong", "specs/pingpong"),
        ("specs/echo-chain", "specs/echo-chain"),
    ],
)
def test_validate_spec_folder_accepts(value: str, expected: str) -> None:
    assert validate_spec_folder(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "",
        " ",
        "/etc/passwd",
        "../specs",
        "specs/../pingpong",
        "specs\\pingpong",
        "-specs",
        "./../specs",
        "specs/pingpong\n",
        "specs\x00/pingpong",
        ".",
    ],
)
def test_validate_spec_folder_rejects(value: str) -> None:
    with pytest.raises(ValueError):
        validate_spec_folder(value)


def test_image_tag_for_revision() -> None:
    assert image_tag_for_revision(SHA) == IMAGE
    assert image_tag_for_revision("abcdef1234567890") == "service-factory-runner:abcdef123456"
    for bad in ("", " ", "-abc", "abc def", "xyz12345", "abc\n"):
        with pytest.raises(ValueError):
            image_tag_for_revision(bad)


def test_run_metadata_json_roundtrip() -> None:
    meta = RunMetadata(
        run_id=RUN_ID_A,
        model="deepseek-v4.1-flash",
        spec_folder="specs/pingpong",
        image=IMAGE,
    )
    decoded = RunMetadata.from_json(meta.to_json())
    assert decoded == meta
    assert RunMetadata.from_dict(meta.to_dict()) == meta
    assert RunMetadata.decode(meta.encode()) == meta


@pytest.mark.parametrize(
    "payload",
    [
        "not json",
        "[]",
        json.dumps({"run_id": "../evil", "model": "m", "spec_folder": "specs/x", "image": IMAGE}),
        json.dumps(
            {"run_id": RUN_ID_A, "model": "bad model", "spec_folder": "specs/x", "image": IMAGE}
        ),
        json.dumps({"run_id": RUN_ID_A, "model": "m", "spec_folder": "/abs", "image": IMAGE}),
        json.dumps(
            {"run_id": RUN_ID_A, "model": "m", "spec_folder": "specs/x", "image": "bad image"}
        ),
        json.dumps({"run_id": RUN_ID_A, "model": "m"}),
    ],
)
def test_run_metadata_decode_rejects_invalid(payload: str) -> None:
    with pytest.raises(ValueError):
        RunMetadata.from_json(payload)


def test_docker_run_argv_full_construction() -> None:
    argv = docker_run_argv(
        image=IMAGE,
        name="sf-run-test",
        command=["factory", "run", "specs/pingpong"],
        model="deepseek-v4.1-flash",
        pushgateway_url="http://10.0.0.5:30991",
        pricing_exists=True,
        acceptance_exists=True,
        live_config_exists=True,
        detach=True,
        with_docker_socket=True,
    )
    assert argv == [
        "docker",
        "run",
        "--rm",
        "-d",
        "--name",
        "sf-run-test",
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
        "FACTORY_LLM_MODEL=deepseek-v4.1-flash",
        "-e",
        "FACTORY_LLM_BASE_URL=",
        "-e",
        "FACTORY_PUSHGATEWAY_URL=http://10.0.0.5:30991",
        "-e",
        "FACTORY_PRICING_FILE=/factory-config/pricing.json",
        "-e",
        "FACTORY_ACCEPTANCE_FILE=/factory-config/acceptance.json",
        "-e",
        "FACTORY_CONFIG=/factory-config/factory.live.toml",
        "-v",
        "/var/run/docker.sock:/var/run/docker.sock",
        IMAGE,
        "factory",
        "run",
        "specs/pingpong",
    ]


def test_docker_run_argv_omits_detach_socket_and_optional_files() -> None:
    argv = docker_run_argv(
        image=IMAGE,
        name="sf-approve-run",
        command=["factory", "approve", RUN_ID_A, "--by", "alice", "--note", ""],
        model="openai/gpt-6.2-sol",
        pushgateway_url=None,
        pricing_exists=False,
        acceptance_exists=False,
        live_config_exists=False,
        detach=False,
        with_docker_socket=False,
    )
    assert "-d" not in argv
    assert "/var/run/docker.sock:/var/run/docker.sock" not in argv
    assert _env_value(argv, "FACTORY_PUSHGATEWAY_URL") is None
    assert _env_value(argv, "FACTORY_PRICING_FILE") is None
    assert _env_value(argv, "FACTORY_ACCEPTANCE_FILE") is None
    assert _env_value(argv, "FACTORY_CONFIG") is None
    assert _env_value(argv, "FACTORY_LLM_MODEL") == "openai/gpt-6.2-sol"
    assert _env_value(argv, "FACTORY_LLM_BASE_URL") == ""
    assert argv[-7:] == ["factory", "approve", RUN_ID_A, "--by", "alice", "--note", ""]


def test_docker_run_argv_never_bind_mounts_secrets_file() -> None:
    argv = docker_run_argv(
        image=IMAGE,
        name="sf-run-test",
        command=["factory", "run", "specs/pingpong"],
        model="deepseek-v4.1-flash",
        pushgateway_url=None,
        pricing_exists=True,
        acceptance_exists=False,
        live_config_exists=True,
        detach=False,
        with_docker_socket=True,
    )
    mounts = [argv[index + 1] for index, item in enumerate(argv) if item == "-v"]
    assert all(REMOTE_SECRETS_ENV not in mount for mount in mounts)
    assert mounts == [
        f"{REMOTE_RUNS_DIR}:/runs",
        f"{REMOTE_CONFIG_DIR}:/factory-config:ro",
        "/var/run/docker.sock:/var/run/docker.sock",
    ]
    assert _arg_after(argv, "--env-file") == REMOTE_SECRETS_ENV


def test_docker_run_argv_validates_inputs() -> None:
    base: dict[str, Any] = {
        "image": IMAGE,
        "name": "sf-run-test",
        "command": ["factory", "run", "specs/pingpong"],
        "model": "deepseek-v4.1-flash",
        "pushgateway_url": None,
        "pricing_exists": False,
        "acceptance_exists": False,
        "live_config_exists": False,
        "detach": False,
        "with_docker_socket": False,
    }
    untyped_call: Any = docker_run_argv
    for key, bad in (
        ("model", "bad model"),
        ("model", ""),
        ("image", "-bad"),
        ("name", "-bad"),
        ("pushgateway_url", "ftp://host:9091"),
        ("pushgateway_url", "http://user:pw@host:9091"),
        ("pushgateway_url", "http://host:9091?x=1"),
        ("pushgateway_url", "http://host:9091#frag"),
        ("command", []),
    ):
        with pytest.raises(ValueError):
            untyped_call(**{**base, key: bad})


def test_run_two_models_concurrently_writes_metadata_and_summary(
    capsys: pytest.CaptureFixture[str],
) -> None:
    barrier = threading.Barrier(2, timeout=5)
    seen_models: list[str] = []

    def docker(argv: list[str], input_text: str | None) -> Result:
        model = _env_value(argv, "FACTORY_LLM_MODEL")
        assert model is not None
        seen_models.append(model)
        barrier.wait()
        suffix = "a1b2c3" if "flash" in model else "d4e5f6"
        return Result(
            0,
            f"run_id: 20261227T120000Z-pingpong-{suffix}\nstatus: paused_for_approval\n",
        )

    transport = FakeTransport(
        _env_handler(secrets=True, pricing=True, acceptance=False, live_config=True, docker=docker)
    )
    runner = _runner(transport, pushgateway_url="http://10.0.0.5:30991")
    rc = runner.run("specs/pingpong", ["deepseek-v4.1-flash", "openai/gpt-6.2-sol"])
    assert rc == 0
    assert sorted(seen_models) == ["deepseek-v4.1-flash", "openai/gpt-6.2-sol"]

    docker_calls = transport.docker_run_calls()
    assert len(docker_calls) == 2
    models_by_name = {}
    for argv in docker_calls:
        model = _env_value(argv, "FACTORY_LLM_MODEL")
        assert model is not None
        assert _command_after_image(argv) == ["factory", "run", "specs/pingpong"]
        assert "-d" not in argv
        assert "/var/run/docker.sock:/var/run/docker.sock" in argv
        assert _env_value(argv, "FACTORY_PUSHGATEWAY_URL") == "http://10.0.0.5:30991"
        assert _env_value(argv, "FACTORY_PRICING_FILE") == "/factory-config/pricing.json"
        assert _env_value(argv, "FACTORY_ACCEPTANCE_FILE") is None
        assert _env_value(argv, "FACTORY_CONFIG") == REMOTE_LIVE_CONFIG_CONTAINER
        models_by_name[_arg_after(argv, "--name")] = model
    assert sorted(models_by_name.values()) == ["deepseek-v4.1-flash", "openai/gpt-6.2-sol"]

    writes = [
        call
        for call in transport.run_calls()
        if call.argv is not None
        and call.argv[:2] == ["sh", "-c"]
        and REMOTE_META_DIR in call.argv[2]
    ]
    assert len(writes) == 2
    metadata = [RunMetadata.from_json(call.input_text or "") for call in writes]
    assert {meta.run_id for meta in metadata} == {RUN_ID_A, RUN_ID_B}
    assert {meta.model for meta in metadata} == {"deepseek-v4.1-flash", "openai/gpt-6.2-sol"}
    assert all(meta.spec_folder == "specs/pingpong" for meta in metadata)
    assert all(meta.image == IMAGE for meta in metadata)

    out = capsys.readouterr().out
    assert "deepseek-v4.1-flash" in out
    assert "openai/gpt-6.2-sol" in out
    assert RUN_ID_A in out
    assert RUN_ID_B in out
    assert "paused_for_approval" in out


def test_run_missing_secrets_refuses_before_launch(capsys: pytest.CaptureFixture[str]) -> None:
    transport = FakeTransport(_env_handler(secrets=False))
    runner = _runner(transport)
    rc = runner.run("specs/pingpong", ["deepseek-v4.1-flash"])
    assert rc != 0
    assert transport.docker_run_calls() == []
    assert "secrets" in capsys.readouterr().err.lower()


def test_run_rejects_duplicate_and_invalid_models() -> None:
    transport = FakeTransport()
    runner = _runner(transport)
    assert runner.run("specs/pingpong", ["m1", "m1"]) != 0
    assert runner.run("specs/pingpong", []) != 0
    assert runner.run("specs/pingpong", ["bad model"]) != 0
    assert runner.run("../specs", ["m1"]) != 0
    assert transport.calls == []


def test_run_one_failing_model_still_reports_other(capsys: pytest.CaptureFixture[str]) -> None:
    def docker(argv: list[str], input_text: str | None) -> Result:
        model = _env_value(argv, "FACTORY_LLM_MODEL")
        if model == "model-fail":
            return Result(1, "", "error: container failed")
        return Result(0, f"run_id: {RUN_ID_A}\nstatus: paused_for_approval\n")

    transport = FakeTransport(_env_handler(docker=docker))
    runner = _runner(transport)
    rc = runner.run("specs/pingpong", ["model-ok", "model-fail"])
    assert rc != 0
    out = capsys.readouterr().out
    assert "model-ok" in out
    assert RUN_ID_A in out
    assert "model-fail" in out

    writes = [
        call
        for call in transport.run_calls()
        if call.argv is not None
        and call.argv[:2] == ["sh", "-c"]
        and REMOTE_META_DIR in call.argv[2]
    ]
    assert len(writes) == 1
    meta = RunMetadata.from_json(writes[0].input_text or "")
    assert meta.run_id == RUN_ID_A
    assert meta.model == "model-ok"


def test_run_forwards_sanitized_container_stderr_on_success(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def docker(argv: list[str], input_text: str | None) -> Result:
        return Result(
            0,
            f"run_id: {RUN_ID_A}\nstatus: paused_for_approval\n",
            "warning: metrics export failed: pushgateway_error\nbad\x07\x00line\n",
        )

    transport = FakeTransport(_env_handler(docker=docker))
    runner = _runner(transport)
    rc = runner.run("specs/pingpong", ["model-a"])
    assert rc == 0
    captured = capsys.readouterr()
    assert "warning: metrics export failed: pushgateway_error" in captured.err
    assert "badline" in captured.err
    assert "\x07" not in captured.err
    assert "\x00" not in captured.err
    assert RUN_ID_A in captured.out


def test_run_rejects_invalid_parsed_run_id(capsys: pytest.CaptureFixture[str]) -> None:
    def docker(argv: list[str], input_text: str | None) -> Result:
        return Result(0, "run_id: ../escape\nstatus: paused_for_approval\n")

    transport = FakeTransport(_env_handler(docker=docker))
    runner = _runner(transport)
    rc = runner.run("specs/pingpong", ["model-a"])
    assert rc != 0
    writes = [
        call
        for call in transport.run_calls()
        if call.input_text is not None and REMOTE_META_DIR in " ".join(call.argv or [])
    ]
    assert writes == []
    assert "error" in capsys.readouterr().err.lower()


def _meta() -> RunMetadata:
    return RunMetadata(
        run_id=RUN_ID_A,
        model="deepseek-v4.1-flash",
        spec_folder="specs/pingpong",
        image=IMAGE,
    )


def test_approve_runs_container_and_starts_detached_resume(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def docker(argv: list[str], input_text: str | None) -> Result:
        if "-d" in argv:
            return Result(0, "sf-resume-container\n")
        return Result(0, f"run_id: {RUN_ID_A}\nstatus: approved\ndecision: approved\n")

    transport = FakeTransport(_metadata_handler(_meta(), docker=docker, live_config=True))
    runner = _runner(transport)
    rc = runner.approve(RUN_ID_A, by="alice", note="looks good")
    assert rc == 0

    docker_calls = transport.docker_run_calls()
    assert len(docker_calls) == 2
    approve_argv, resume_argv = docker_calls
    assert "-d" not in approve_argv
    assert "/var/run/docker.sock:/var/run/docker.sock" not in approve_argv
    assert _env_value(approve_argv, "FACTORY_LLM_MODEL") == "deepseek-v4.1-flash"
    assert _env_value(approve_argv, "FACTORY_LLM_BASE_URL") == ""
    assert _arg_after(approve_argv, "--env-file") == REMOTE_SECRETS_ENV
    assert _env_value(approve_argv, "FACTORY_CONFIG") == REMOTE_LIVE_CONFIG_CONTAINER
    assert _command_after_image(approve_argv) == [
        "factory",
        "approve",
        RUN_ID_A,
        "--by",
        "alice",
        "--note",
        "looks good",
    ]
    assert "--from-artifact" not in approve_argv
    assert _arg_after(approve_argv, "--name").startswith("sf-approve-")

    assert "-d" in resume_argv
    assert _arg_after(resume_argv, "--name") == f"sf-resume-{RUN_ID_A}"
    assert "/var/run/docker.sock:/var/run/docker.sock" in resume_argv
    assert _env_value(resume_argv, "FACTORY_LLM_MODEL") == "deepseek-v4.1-flash"
    assert _env_value(resume_argv, "FACTORY_CONFIG") == REMOTE_LIVE_CONFIG_CONTAINER
    assert _command_after_image(resume_argv) == ["factory", "run", "--resume", RUN_ID_A]

    # No call ever reads the secrets file content.
    for call in transport.run_calls():
        assert call.argv is not None
        assert not (call.argv[:1] == ["cat"] and REMOTE_SECRETS_ENV in call.argv)
    out = capsys.readouterr().out
    assert f"sf-resume-{RUN_ID_A}" in out or RUN_ID_A in out


def test_approve_no_resume_starts_nothing() -> None:
    transport = FakeTransport(
        _metadata_handler(
            _meta(),
            docker=lambda argv, input_text: Result(
                0, f"run_id: {RUN_ID_A}\nstatus: approved\ndecision: approved\n"
            ),
        )
    )
    runner = _runner(transport)
    rc = runner.approve(RUN_ID_A, by="alice", resume=False)
    assert rc == 0
    assert len(transport.docker_run_calls()) == 1
    assert "-d" not in transport.docker_run_calls()[0]


def test_approve_forwards_sanitized_container_stderr_on_success(
    capsys: pytest.CaptureFixture[str],
) -> None:
    transport = FakeTransport(
        _metadata_handler(
            _meta(),
            docker=lambda argv, input_text: Result(
                0,
                f"run_id: {RUN_ID_A}\nstatus: approved\ndecision: approved\n",
                "warning: metrics export failed: pushgateway_error\nbad\x07\x00line\n",
            ),
        )
    )
    runner = _runner(transport)
    rc = runner.approve(RUN_ID_A, by="alice", resume=False)
    assert rc == 0
    captured = capsys.readouterr()
    assert "warning: metrics export failed: pushgateway_error" in captured.err
    assert "badline" in captured.err
    assert "\x07" not in captured.err
    assert "\x00" not in captured.err
    assert "status: approved" in captured.out


def test_approve_refuses_missing_metadata(capsys: pytest.CaptureFixture[str]) -> None:
    transport = FakeTransport(_metadata_handler(None))
    runner = _runner(transport)
    rc = runner.approve(RUN_ID_A, by="alice")
    assert rc != 0
    assert transport.docker_run_calls() == []
    assert "metadata" in capsys.readouterr().err.lower()


def test_approve_refuses_invalid_approver_and_never_defaults() -> None:
    transport = FakeTransport()
    runner = _runner(transport)
    for bad in ("", " ", "-alice", "alice\nbob", "a" * 200):
        assert runner.approve(RUN_ID_A, by=bad) != 0
    assert runner.approve(RUN_ID_A, by="alice", note="bad\nnote") != 0
    assert runner.approve("../escape", by="alice") != 0
    assert transport.calls == []


def test_approve_failure_does_not_start_resume(capsys: pytest.CaptureFixture[str]) -> None:
    transport = FakeTransport(
        _metadata_handler(
            _meta(),
            docker=lambda argv, input_text: Result(1, "", "error: digest mismatch"),
        )
    )
    runner = _runner(transport)
    rc = runner.approve(RUN_ID_A, by="alice")
    assert rc != 0
    assert len(transport.docker_run_calls()) == 1
    assert "digest mismatch" in capsys.readouterr().err


def test_resume_starts_detached_container_from_metadata() -> None:
    transport = FakeTransport(_metadata_handler(_meta(), live_config=True))
    runner = _runner(transport)
    rc = runner.resume(RUN_ID_A)
    assert rc == 0
    docker_calls = transport.docker_run_calls()
    assert len(docker_calls) == 1
    argv = docker_calls[0]
    assert "-d" in argv
    assert _arg_after(argv, "--name") == f"sf-resume-{RUN_ID_A}"
    assert _env_value(argv, "FACTORY_LLM_MODEL") == "deepseek-v4.1-flash"
    assert _env_value(argv, "FACTORY_CONFIG") == REMOTE_LIVE_CONFIG_CONTAINER
    assert _command_after_image(argv) == ["factory", "run", "--resume", RUN_ID_A]


def test_resume_refuses_missing_metadata_and_bad_run_id() -> None:
    transport = FakeTransport(_metadata_handler(None))
    runner = _runner(transport)
    assert runner.resume(RUN_ID_A) != 0
    assert runner.resume("../escape") != 0
    assert transport.docker_run_calls() == []


def test_logs_builds_docker_logs_argv() -> None:
    transport = FakeTransport(lambda argv, input_text: Result(0, "line\n"))
    runner = _runner(transport)
    assert runner.logs(RUN_ID_A) == 0
    assert runner.logs(RUN_ID_A, follow=True) == 0
    calls = [call.argv for call in transport.run_calls()]
    assert calls == [
        ["docker", "logs", f"sf-resume-{RUN_ID_A}"],
        ["docker", "logs", "-f", f"sf-resume-{RUN_ID_A}"],
    ]


def test_logs_rejects_invalid_run_id() -> None:
    transport = FakeTransport()
    runner = _runner(transport)
    assert runner.logs("../escape") != 0
    assert transport.calls == []


def test_logs_fallback_does_not_truncate_long_output(
    capsys: pytest.CaptureFixture[str],
) -> None:
    long_output = "start\n" + ("x" * 6000) + "\nTAIL-MARKER\n"
    transport = FakeTransport(lambda argv, input_text: Result(0, long_output))
    runner = _runner(transport)
    for follow in (False, True):
        assert runner.logs(RUN_ID_A, follow=follow) == 0
        out = capsys.readouterr().out
        assert "TAIL-MARKER" in out
        assert "x" * 6000 in out
        assert len(out) > 6000


class StreamingTransport(FakeTransport):
    def __init__(self, handler: Any | None = None) -> None:
        super().__init__(handler)
        self.stream_calls: list[list[str]] = []

    def stream(self, argv: list[str]) -> Any:
        with self._lock:
            self.stream_calls.append(list(argv))
        if self.handler is not None:
            return self.handler(list(argv), None)
        return 0


def test_logs_prefers_streaming_transport(capsys: pytest.CaptureFixture[str]) -> None:
    transport = StreamingTransport(lambda argv, input_text: Result(0))
    runner = _runner(transport)
    assert runner.logs(RUN_ID_A) == 0
    assert runner.logs(RUN_ID_A, follow=True) == 0
    assert transport.stream_calls == [
        ["docker", "logs", f"sf-resume-{RUN_ID_A}"],
        ["docker", "logs", "-f", f"sf-resume-{RUN_ID_A}"],
    ]
    assert transport.run_calls() == []


def test_logs_streaming_failure_returns_nonzero(capsys: pytest.CaptureFixture[str]) -> None:
    transport = StreamingTransport(lambda argv, input_text: Result(2, "", "stream failed"))
    runner = _runner(transport)
    assert runner.logs(RUN_ID_A, follow=True) != 0
    err = capsys.readouterr().err
    assert "stream failed" in err
    assert "error: failed to read logs" in err


def test_status_reports_metadata_economics_and_container(
    capsys: pytest.CaptureFixture[str],
) -> None:
    economics = json.dumps({"status": "paused_for_approval"})

    def docker(argv: list[str], input_text: str | None) -> Result:
        return Result(0)

    def other(argv: list[str], input_text: str | None) -> Result | None:
        if argv[:2] == ["docker", "ps"]:
            return Result(0, "Up 2 minutes\n")
        return None

    transport = FakeTransport(
        _metadata_handler(_meta(), env=other, docker=docker, economics=economics)
    )
    runner = _runner(transport)
    rc = runner.status(RUN_ID_A)
    assert rc == 0
    out = capsys.readouterr().out
    assert RUN_ID_A in out
    assert "deepseek-v4.1-flash" in out
    assert "paused_for_approval" in out
    assert "Up 2 minutes" in out


def test_status_handles_missing_metadata_and_artifacts_cleanly(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def handler(argv: list[str], input_text: str | None) -> Result:
        if argv[:2] == ["test", "-f"]:
            return Result(0)
        if argv[:2] == ["docker", "ps"]:
            return Result(0, "")
        return Result(1)

    transport = FakeTransport(handler)
    runner = _runner(transport)
    rc = runner.status(RUN_ID_A)
    assert rc == 0
    out = capsys.readouterr().out
    assert "missing" in out
    assert "unknown" in out
    assert "none" in out


def test_status_without_run_id_lists_metadata_and_handles_missing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    economics = json.dumps({"status": "completed"})

    def handler(argv: list[str], input_text: str | None) -> Result:
        if argv[:3] == ["ls", "-1", REMOTE_META_DIR]:
            return Result(0, f"{RUN_ID_A}.json\nignored.txt\n")
        if argv[:2] == ["test", "-f"]:
            return Result(0)
        if argv[:1] == ["cat"] and argv[1] == META_PATH_A:
            return Result(0, _meta().to_json())
        if argv[:1] == ["cat"] and argv[1].endswith("economics.json"):
            return Result(0, economics)
        if argv[:2] == ["docker", "ps"]:
            return Result(0, "Exited (0) 1 minute ago\n")
        return Result(1)

    runner = _runner(FakeTransport(handler))
    assert runner.status() == 0
    out = capsys.readouterr().out
    assert RUN_ID_A in out
    assert "completed" in out

    runner = _runner(FakeTransport(lambda argv, input_text: Result(1)))
    assert runner.status() == 0
    assert "none" in capsys.readouterr().out


def test_deploy_rsyncs_builds_image_and_starts_monitoring() -> None:
    transport = FakeTransport()
    local_repo = Path("/home/al/projects/my/service-factory")
    runner = _runner(transport, local_repo=local_repo)
    rc = runner.deploy()
    assert rc == 0

    rsync_calls = [call for call in transport.calls if call.kind == "rsync"]
    assert len(rsync_calls) == 1
    rsync = rsync_calls[0]
    assert rsync.source == f"{local_repo}/"
    assert rsync.destination == f"factory-vm:{REMOTE_REPO_DIR}/"
    assert rsync.excludes is not None
    for expected in (
        ".git",
        ".venv",
        "runs",
        "docs/superpowers",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        ".ty_cache",
        ".env",
        ".env.*",
        ".env.local",
        "secrets",
        "secrets/",
        "**/secrets/",
        "secrets.local.md",
        "*.pem",
        "*.key",
        "*.log",
        ".superpowers",
        ".agents",
        "_bmad",
        "_bmad-output",
        ".vscode",
        ".idea",
        "skills-lock.json",
    ):
        assert expected in rsync.excludes
    assert rsync.includes is not None
    assert (
        "/packages/factory/src/service_factory/templates/golden_path/.env.example*"
        in rsync.includes
    )
    assert ".env.example" in rsync.includes
    assert ".env.example.*" in rsync.includes

    argvs = [call.argv for call in transport.run_calls()]
    assert ["mkdir", "-p", REMOTE_RUNS_DIR, REMOTE_CONFIG_DIR, REMOTE_META_DIR] in argvs
    assert [
        "docker",
        "build",
        "-t",
        IMAGE,
        "-f",
        f"{REMOTE_REPO_DIR}/deploy/docker-vm/Dockerfile",
        REMOTE_REPO_DIR,
    ] in argvs
    assert [
        "docker",
        "compose",
        "-f",
        f"{REMOTE_REPO_DIR}/deploy/docker-vm/monitoring.compose.yaml",
        "up",
        "-d",
    ] in argvs


def test_deploy_stops_on_rsync_or_build_failure() -> None:
    def fail_rsync(argv: list[str], input_text: str | None) -> Result:
        if argv[:2] == ["mkdir", "-p"]:
            return Result(0)
        return Result(1, "", "rsync failed")

    transport = FakeTransport(fail_rsync)
    runner = _runner(transport)
    assert runner.deploy() != 0
    argvs = [call.argv for call in transport.run_calls()]
    assert len(argvs) == 1
    assert argvs[0] is not None
    assert argvs[0][:2] == ["mkdir", "-p"]

    def fail_build(argv: list[str], input_text: str | None) -> Result:
        if argv[:2] == ["docker", "build"]:
            return Result(1, "", "build failed")
        return Result(0)

    transport = FakeTransport(fail_build)
    runner = _runner(transport)
    assert runner.deploy() != 0
    argvs = [call.argv for call in transport.run_calls()]
    assert not any(argv and argv[:3] == ["docker", "compose", "-f"] for argv in argvs)


def test_vm_runner_rejects_bad_host_and_pushgateway() -> None:
    for bad_host in ("", " ", "-oProxyCommand=x", "host name", "host\n"):
        with pytest.raises(ValueError):
            VmRunner(bad_host, Path("."), transport=FakeTransport())
    for bad_url in ("ftp://host:9091", "http://host:bad", "http://host:9091?x=1"):
        with pytest.raises(ValueError):
            VmRunner("factory-vm", Path("."), transport=FakeTransport(), pushgateway_url=bad_url)
    runner = VmRunner(
        "factory-vm",
        Path("."),
        transport=FakeTransport(),
        pushgateway_url="   ",
        remote_node_ip="10.0.0.5",
    )
    assert runner.pushgateway_url is None


def test_ssh_transport_puts_deploy_includes_before_secret_excludes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded: list[list[str]] = []

    def fake_run(argv: list[str], **kwargs: Any) -> Any:
        del kwargs
        recorded.append(argv)
        return Result(0)

    monkeypatch.setattr(vm_runner.subprocess, "run", fake_run)
    transport = SshTransport("factory-vm")
    transport.rsync(
        "/local/repo/",
        "factory-vm:/srv/factory/repo/",
        vm_runner._DEPLOY_EXCLUDES,
        includes=vm_runner._DEPLOY_INCLUDES,
    )
    argv = recorded[0]
    include_indexes = [index for index, item in enumerate(argv) if item == "--include"]
    exclude_indexes = [index for index, item in enumerate(argv) if item == "--exclude"]
    assert include_indexes
    assert exclude_indexes
    assert max(include_indexes) < min(exclude_indexes)
    template_include = "/packages/factory/src/service_factory/templates/golden_path/.env.example*"
    template_index = argv.index(template_include)
    env_exclude_index = argv.index(".env.*")
    assert template_index < env_exclude_index
    assert ".env" in argv
    assert "secrets.local.md" in argv
    assert ".superpowers" in argv


def test_ssh_transport_builds_ssh_and_rsync_commands(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded: list[tuple[list[str], dict[str, Any]]] = []

    def fake_run(argv: list[str], **kwargs: Any) -> Any:
        recorded.append((argv, kwargs))
        return Result(0, "out", "err")

    monkeypatch.setattr(vm_runner.subprocess, "run", fake_run)
    transport = SshTransport("factory-vm")
    result = transport.run(["docker", "run", "-e", "X=a b"], input_text="payload")
    assert result.returncode == 0
    ssh_argv, ssh_kwargs = recorded[0]
    assert ssh_argv == [
        "ssh",
        "-o",
        "BatchMode=yes",
        "factory-vm",
        "docker run -e 'X=a b'",
    ]
    assert ssh_kwargs["input"] == "payload"
    assert ssh_kwargs["text"] is True
    assert ssh_kwargs["capture_output"] is True
    assert ssh_kwargs["check"] is False

    transport.rsync("/local/repo/", "factory-vm:/srv/factory/repo/", [".git", "runs"])
    rsync_argv, _ = recorded[1]
    assert rsync_argv == [
        "rsync",
        "-az",
        "--delete",
        "--exclude",
        ".git",
        "--exclude",
        "runs",
        "/local/repo/",
        "factory-vm:/srv/factory/repo/",
    ]

    returncode = transport.stream(["docker", "logs", "-f", f"sf-resume-{RUN_ID_A}"])
    assert returncode == 0
    stream_argv, stream_kwargs = recorded[2]
    assert stream_argv == [
        "ssh",
        "-o",
        "BatchMode=yes",
        "factory-vm",
        f"docker logs -f sf-resume-{RUN_ID_A}",
    ]
    assert stream_kwargs == {"check": False}


class FakeRunner:
    def __init__(self, host: str, local_repo: Path, *, pushgateway_url: str | None = None):
        self.host = host
        self.local_repo = local_repo
        self.pushgateway_url = pushgateway_url
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def deploy(self) -> int:
        self.calls.append(("deploy", (), {}))
        return 0

    def run(self, spec_folder: str, models: list[str]) -> int:
        self.calls.append(("run", (spec_folder, models), {}))
        return 0

    def approve(self, run_id: str, *, by: str, note: str = "", resume: bool = True) -> int:
        self.calls.append(("approve", (run_id,), {"by": by, "note": note, "resume": resume}))
        return 0

    def resume(self, run_id: str) -> int:
        self.calls.append(("resume", (run_id,), {}))
        return 0

    def status(self, run_id: str | None = None) -> int:
        self.calls.append(("status", (run_id,), {}))
        return 0

    def logs(self, run_id: str, *, follow: bool = False) -> int:
        self.calls.append(("logs", (run_id,), {"follow": follow}))
        return 0


def _main_factory() -> tuple[Any, list[FakeRunner]]:
    created: list[FakeRunner] = []

    def factory(host: str, local_repo: Path, *, pushgateway_url: str | None = None) -> FakeRunner:
        runner = FakeRunner(host, local_repo, pushgateway_url=pushgateway_url)
        created.append(runner)
        return runner

    return factory, created


@pytest.mark.parametrize("environ", [{}, {ENV_VM_HOST: ""}, {ENV_VM_HOST: "   "}])
def test_main_requires_vm_host(environ: dict[str, str]) -> None:
    factory, created = _main_factory()
    assert main(["deploy"], runner_factory=factory, environ=environ) == 2
    assert created == []


def test_main_rejects_invalid_host() -> None:
    factory, created = _main_factory()
    rc = main(["deploy"], runner_factory=factory, environ={ENV_VM_HOST: "-bad"})
    assert rc == 2
    assert created == []


def test_main_parses_all_subcommands() -> None:
    factory, created = _main_factory()
    env = {ENV_VM_HOST: "factory-vm", ENV_PUSHGATEWAY_URL: "http://10.0.0.5:30991"}

    assert main(["deploy"], runner_factory=factory, environ=env) == 0
    assert (
        main(
            ["run", "specs/pingpong", "--model", "m1", "--model", "m2"],
            runner_factory=factory,
            environ=env,
        )
        == 0
    )
    assert (
        main(
            ["approve", RUN_ID_A, "--by", "alice", "--note", "ok", "--no-resume"],
            runner_factory=factory,
            environ=env,
        )
        == 0
    )
    assert main(["approve", RUN_ID_A, "--by", "alice"], runner_factory=factory, environ=env) == 0
    assert main(["resume", RUN_ID_A], runner_factory=factory, environ=env) == 0
    assert main(["status"], runner_factory=factory, environ=env) == 0
    assert main(["status", RUN_ID_A], runner_factory=factory, environ=env) == 0
    assert main(["logs", RUN_ID_A], runner_factory=factory, environ=env) == 0
    assert main(["logs", RUN_ID_A, "-f"], runner_factory=factory, environ=env) == 0

    calls = [runner.calls for runner in created]
    assert len(created) == 9
    assert all(runner.host == "factory-vm" for runner in created)
    assert all(runner.pushgateway_url == "http://10.0.0.5:30991" for runner in created)
    assert calls[0] == [("deploy", (), {})]
    assert calls[1] == [("run", ("specs/pingpong", ["m1", "m2"]), {})]
    assert calls[2] == [("approve", (RUN_ID_A,), {"by": "alice", "note": "ok", "resume": False})]
    assert calls[3] == [("approve", (RUN_ID_A,), {"by": "alice", "note": "", "resume": True})]
    assert calls[4] == [("resume", (RUN_ID_A,), {})]
    assert calls[5] == [("status", (None,), {})]
    assert calls[6] == [("status", (RUN_ID_A,), {})]
    assert calls[7] == [("logs", (RUN_ID_A,), {"follow": False})]
    assert calls[8] == [("logs", (RUN_ID_A,), {"follow": True})]


def test_main_pushgateway_unset_or_blank_is_none() -> None:
    factory, created = _main_factory()
    assert main(["status"], runner_factory=factory, environ={ENV_VM_HOST: "factory-vm"}) == 0
    assert (
        main(
            ["status"],
            runner_factory=factory,
            environ={ENV_VM_HOST: "factory-vm", ENV_PUSHGATEWAY_URL: "  "},
        )
        == 0
    )
    assert [runner.pushgateway_url for runner in created] == [None, None]


def test_main_requires_approve_by() -> None:
    factory, created = _main_factory()
    with pytest.raises(SystemExit) as excinfo:
        main(
            ["approve", RUN_ID_A],
            runner_factory=factory,
            environ={ENV_VM_HOST: "factory-vm"},
        )
    assert excinfo.value.code == 2
    assert created == []

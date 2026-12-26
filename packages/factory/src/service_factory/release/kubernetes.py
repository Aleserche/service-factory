"""KubernetesTarget: BuildKit -> registry -> GitOps values -> read-only Argo/port-forward."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import tempfile
import time
import uuid
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from typing import Any, Literal

import httpx
import yaml
from confluent_kafka import Consumer
from factory_harness.digests import sha256_bytes
from factory_harness.limits import LimitExceeded, LimitTracker
from factory_harness.redaction import Redactor, scan_sensitive_text
from factory_harness.tools.policy import FileDigest

from service_factory.config import FactoryConfig
from service_factory.release import argo as argo_module
from service_factory.release import checks
from service_factory.release import kubectl as kubectl_module
from service_factory.release.process import run_command, safe_environment
from service_factory.release.target import (
    BuildImageResult,
    DeployResult,
    ObservabilityResult,
    ReadyResult,
    ReleaseTargetUnavailable,
    SmokeCheckResult,
    SmokeResult,
)
from service_factory.spec.models import (
    HttpSmokeCheck,
    KafkaEventCheck,
    NormalizedSpec,
)

_SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_GIT_SHA_RE = re.compile(r"^[0-9a-f]{7,64}$")
_BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]+$")
_REMOTE_RE = re.compile(r"^[A-Za-z0-9._/-]+$")
_SERVICE_RE = re.compile(r"^[a-z0-9](?:[-a-z0-9]*[a-z0-9])?$")
_ENV_KEY_RE = re.compile(r"^[A-Z0-9][A-Z0-9_]*$")
_TAG_RE = re.compile(r"^sha-[0-9a-f]{64}$")
_SENSITIVE_KEY_RE = re.compile(
    r"(?i)(?:password|passwd|pwd|secret|token|api[_-]?key|apikey|credentials|authorization|private[_-]?key)"
)
_VOLATILE_PARTS = frozenset(
    {
        ".git",
        ".factory",
        ".venv",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        "dist",
        "build",
        "htmlcov",
        ".kube",
    }
)


class KubernetesTargetError(RuntimeError):
    """Base error for KubernetesTarget failures."""


def source_content_hash(workspace: str | Path) -> str:
    """Returns a deterministic content hash over canonical workspace source files."""

    root = Path(workspace).resolve()
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        relative = path.relative_to(root).as_posix()
        parts = relative.split("/")
        if any(part in _VOLATILE_PARTS or part.endswith(".egg-info") for part in parts[:-1]):
            continue
        if parts[-1] in {".coverage", "coverage.xml"} or parts[-1].endswith((".pyc", ".pyo")):
            continue
        digest.update(relative.encode())
        digest.update(b"\x00")
        digest.update(path.read_bytes())
        digest.update(b"\x00")
    return digest.hexdigest()


class KubernetesTarget:
    """ReleaseTarget implementing lab GitOps with BuildKit, Argo CD and port-forward."""

    target_kind: Literal["local", "kubernetes"] = "kubernetes"

    def __init__(
        self,
        *,
        config: FactoryConfig,
        workspace: str | Path,
        run_dir: str | Path,
        run_id: str,
        spec: NormalizedSpec,
        limits: LimitTracker,
        redactor: Redactor,
        kubectl_client: kubectl_module.KubectlClient | None = None,
        argo_client: argo_module.ArgoCdApiClient | None = None,
    ) -> None:
        missing = [
            name
            for name, value in (
                ("FACTORY_REGISTRY", config.registry),
                ("FACTORY_BUILDKIT_ADDR", config.buildkit_addr),
                ("FACTORY_GITOPS_REPO", config.gitops_repo),
                ("FACTORY_GITOPS_BRANCH", config.gitops_branch),
                ("FACTORY_ARGOCD_URL", config.argocd_url),
                ("FACTORY_KUBECONFIG", config.kubeconfig),
            )
            if not value
        ]
        if not _SERVICE_RE.fullmatch(spec.service_name):
            raise ReleaseTargetUnavailable("invalid service name for Kubernetes target")
        if missing:
            raise ReleaseTargetUnavailable(
                "missing KubernetesTarget configuration: " + ", ".join(missing)
            )
        if not _BRANCH_RE.fullmatch(str(config.gitops_branch)) or str(
            config.gitops_branch
        ).startswith("-"):
            raise ReleaseTargetUnavailable("invalid FACTORY_GITOPS_BRANCH value")
        if not _REMOTE_RE.fullmatch(config.gitops_remote) or config.gitops_remote.startswith("-"):
            raise ReleaseTargetUnavailable("invalid FACTORY_GITOPS_REMOTE value")
        self.config = config
        self.workspace = Path(workspace).resolve()
        self.run_dir = Path(run_dir).resolve()
        self.run_id = run_id
        self.spec = spec
        self.limits = limits
        self.redactor = redactor
        self.namespace = f"{spec.service_name}-test"
        self.argo_app = config.argocd_app or f"{spec.service_name}-test"
        self._evidence_dir = self.run_dir / "evidence" / "attempt-0"
        self._evidence_dir.mkdir(parents=True, exist_ok=True)
        target_secrets = [
            value
            for value in (
                config.registry,
                config.buildkit_addr,
                config.argocd_url,
                config.argocd_token,
                config.gitops_token,
                config.kafka_bootstrap_servers,
                config.kafka_sasl_password,
                config.kafka_sasl_username,
            )
            if value
        ]
        self._target_redactor = Redactor(secret_values=target_secrets)
        self._kubectl_client: kubectl_module.KubectlClient = (
            kubectl_client
            if kubectl_client is not None
            else kubectl_module.KubectlCliClient(
                kubeconfig=Path(config.kubeconfig or ""),
                kubectl_bin=config.kubectl_bin,
                redactor=self._target_redactor,
            )
        )
        self._argo_client: argo_module.ArgoCdApiClient = (
            argo_client
            if argo_client is not None
            else argo_module.ArgoCdApiClient(
                base_url=str(config.argocd_url),
                token=config.argocd_token,
                verify_tls=config.argocd_verify_tls,
            )
        )
        self._port_forward: kubectl_module.PortForwardHandle | None = None

    # -- redaction / files --------------------------------------------------
    def _redact(self, text: str) -> str:
        return self.redactor.redact_text(self._target_redactor.redact_text(text))

    def _redact_value(self, value: Any) -> Any:
        return self.redactor.redact_value(self._target_redactor.redact_value(value))

    def _write_log(self, filename: str, content: str) -> FileDigest:
        path = self._evidence_dir / filename
        path.write_text(self._redact(content), encoding="utf-8")
        return FileDigest(
            path=path.relative_to(self.run_dir).as_posix(),
            sha256=sha256_bytes(path.read_bytes()),
        )

    def _command_timeout(self, stage: str) -> float:
        self.limits.check_wall_clock(stage)
        remaining = self.limits.remaining_wall_clock(stage)
        if remaining <= 0:
            raise LimitExceeded("wall_clock", "release wall-clock limit reached")
        configured = float(self.limits.limits.tool_timeout_s)
        if configured <= 0:
            raise LimitExceeded("wall_clock", "tool timeout budget exhausted")
        return min(remaining, configured)

    # -- build --------------------------------------------------------------
    def build_image(self) -> BuildImageResult:
        """Builds and pushes the image with buildctl and records the image digest."""

        self.limits.check_wall_clock("release_verify")
        tag = f"sha-{source_content_hash(self.workspace)}"
        registry = str(self.config.registry).rstrip("/")
        image_ref = f"{registry}/{self.spec.service_name}:{tag}"
        display = (
            "buildctl --addr [BUILDKIT_ADDR] build --frontend dockerfile.v0 "
            f"--output type=image,name=[REGISTRY]/{self.spec.service_name}:{tag},push=true"
        )
        digest: str | None = None
        error: str | None = None
        timeout_s = self._command_timeout("release_verify")
        with tempfile.TemporaryDirectory(prefix="factory-buildkit-") as metadata_dir:
            metadata_path = Path(metadata_dir) / "metadata.json"
            argv = [
                self.config.buildctl_bin,
                "--addr",
                str(self.config.buildkit_addr),
                "build",
                "--frontend",
                "dockerfile.v0",
                "--local",
                f"context={self.workspace}",
                "--local",
                f"dockerfile={self.workspace}",
                "--opt",
                "filename=Dockerfile",
                "--output",
                f"type=image,name={image_ref},push=true",
                "--metadata-file",
                str(metadata_path),
            ]
            result = run_command(
                argv,
                cwd=self.workspace,
                env=safe_environment(),
                timeout_s=timeout_s,
                redactor=self._target_redactor,
                display=display,
            )
            if result.ok:
                try:
                    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                except OSError, UnicodeDecodeError, json.JSONDecodeError:
                    metadata = None
                if isinstance(metadata, dict):
                    raw_digest = metadata.get("containerimage.digest")
                    if isinstance(raw_digest, str) and _SHA256_RE.fullmatch(raw_digest):
                        digest = raw_digest
                if digest is None:
                    error = "buildctl metadata did not provide a sha256 image digest"
            else:
                error = f"buildctl build failed with exit code {result.exit_code}"
        log_artifact = self._write_log(
            "G6-container_build.log",
            f"$ {display}\n{result.output}",
        )
        ok = result.ok and digest is not None and _SHA256_RE.fullmatch(digest) is not None
        facts: dict[str, Any] = {
            "build_ok": ok,
            "image_tag": tag,
            "timed_out": result.timed_out,
        }
        if error is not None:
            facts["error"] = error
        return BuildImageResult(
            ok=ok,
            image_digest=digest if ok else None,
            image_tag=tag,
            command=display,
            exit_code=result.exit_code,
            facts=self._redact_value(facts),
            artifacts=[log_artifact],
        )

    # -- deploy -------------------------------------------------------------
    def _git_env(self) -> dict[str, str]:
        env = safe_environment(
            {
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_CONFIG_SYSTEM": os.devnull,
                "GIT_AUTHOR_NAME": "service-factory",
                "GIT_AUTHOR_EMAIL": "service-factory@localhost",
                "GIT_COMMITTER_NAME": "service-factory",
                "GIT_COMMITTER_EMAIL": "service-factory@localhost",
            }
        )
        token = self.config.gitops_token
        if token:
            user = self.config.gitops_user or "oauth2"
            encoded = base64.b64encode(f"{user}:{token}".encode()).decode("ascii")
            env["GIT_CONFIG_COUNT"] = "1"
            env["GIT_CONFIG_KEY_0"] = "http.extraheader"
            env["GIT_CONFIG_VALUE_0"] = f"Authorization: Basic {encoded}"
        return env

    def _git(self, args: list[str], *, display: str, cwd: Path | None = None) -> Any:
        repo = Path(str(self.config.gitops_repo)).resolve()
        return run_command(
            ["git", "-C", str(repo), *args],
            cwd=cwd if cwd is not None else repo.parent,
            env=self._git_env(),
            timeout_s=self._command_timeout("release_verify"),
            redactor=self._target_redactor,
            display=display,
        )

    def _iter_json_text(self, value: Any) -> Iterator[str]:
        if isinstance(value, str):
            yield value
        elif isinstance(value, dict):
            for key, item in value.items():
                if isinstance(key, str):
                    yield key
                yield from self._iter_json_text(item)
        elif isinstance(value, list):
            for item in value:
                yield from self._iter_json_text(item)

    def _release_values_text(self, build: BuildImageResult) -> str:
        service_name = self.spec.service_name
        configmap_path = self.workspace / "deploy" / "k8s" / "configmap.yaml"
        dashboard_path = self.workspace / "dashboards" / f"{service_name}.json"
        configmap = yaml.safe_load(configmap_path.read_text(encoding="utf-8"))
        if not isinstance(configmap, dict) or not isinstance(configmap.get("data"), dict):
            raise ValueError("generated configmap has no data mapping")
        raw_config = configmap["data"]
        config: dict[str, str] = {}
        for key, value in raw_config.items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise ValueError("generated configmap data must map strings to strings")
            if not _ENV_KEY_RE.fullmatch(key):
                raise ValueError("generated configmap key is not an environment name")
            if _SENSITIVE_KEY_RE.search(key):
                raise ValueError("release values contain sensitive config keys")
            config[key] = value
        dashboard = json.loads(dashboard_path.read_text(encoding="utf-8"))
        if not isinstance(dashboard, dict):
            raise ValueError("generated dashboard is not a JSON object")
        if not isinstance(build.image_tag, str) or not _TAG_RE.fullmatch(build.image_tag):
            raise ValueError("release values image tag is invalid")
        if not isinstance(build.image_digest, str) or not _SHA256_RE.fullmatch(build.image_digest):
            raise ValueError("release values image digest is invalid")
        if not _SERVICE_RE.fullmatch(service_name):
            raise ValueError("release values serviceName is invalid")
        values = {
            "serviceName": service_name,
            "image": {
                "tag": build.image_tag,
                "digest": build.image_digest,
            },
            "config": dict(sorted(config.items())),
            "dashboard": dashboard,
        }
        # JSON is valid YAML 1.2/1.1 and avoids YAML 1.1 parsers (Helm/go-yaml)
        # turning dashboard keys such as `y` into booleans when values are merged.
        text = json.dumps(values, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        findings = scan_sensitive_text(text)
        if not findings:
            # JSON escapes newlines/quotes, so also scan decoded keys and string
            # values to keep multiline sensitive/private content fail-closed.
            for item in self._iter_json_text(values):
                findings = scan_sensitive_text(item)
                if findings:
                    break
        if findings:
            raise ValueError("release values contain sensitive or private content")
        return text

    def _deploy_failure(
        self, message: str, lines: list[str], *, exit_code: int = 1
    ) -> DeployResult:
        artifact = self._write_log("G7-deploy.log", "\n".join([*lines, message]) + "\n")
        return DeployResult(
            ok=False,
            target_kind="kubernetes",
            command="deterministic:gitops_release",
            exit_code=exit_code,
            facts=self._redact_value({"deploy_ok": False, "error": message}),
            artifacts=[artifact],
        )

    def deploy(self, build: BuildImageResult) -> DeployResult:
        """Writes release values under apps/factory/<service>-test/ and pushes the branch."""

        self.limits.check_wall_clock("release_verify")
        if not build.ok or not build.image_digest:
            return self._deploy_failure("build failed; deploy not attempted", [])
        repo = Path(str(self.config.gitops_repo)).resolve()
        branch = str(self.config.gitops_branch)
        remote = self.config.gitops_remote
        release_rel = (
            PurePosixPath("apps") / "factory" / f"{self.spec.service_name}-test" / "values.yaml"
        )
        lines: list[str] = []

        if not repo.is_dir():
            return self._deploy_failure("gitops clone directory missing", lines)
        inside = self._git(
            ["rev-parse", "--is-inside-work-tree"],
            display="git -C [GITOPS_REPO] rev-parse --is-inside-work-tree",
        )
        if not inside.ok:
            return self._deploy_failure(
                "gitops clone is not a git worktree", lines, exit_code=inside.exit_code
            )
        branch_check = self._git(
            ["check-ref-format", "--branch", branch],
            display="git -C [GITOPS_REPO] check-ref-format --branch [BRANCH]",
        )
        if not branch_check.ok:
            return self._deploy_failure(
                "invalid configured gitops branch", lines, exit_code=branch_check.exit_code
            )
        status = self._git(
            ["status", "--porcelain", "--untracked-files=all"],
            display="git -C [GITOPS_REPO] status --porcelain",
        )
        if not status.ok:
            return self._deploy_failure(
                "gitops clone status check failed", lines, exit_code=status.exit_code
            )
        if status.stdout.strip():
            return self._deploy_failure("gitops clone has uncommitted changes", lines)
        original_head_cmd = self._git(
            ["rev-parse", "HEAD"],
            display="git -C [GITOPS_REPO] rev-parse HEAD",
        )
        original_head = original_head_cmd.stdout.strip()
        current_branch = self._git(
            ["rev-parse", "--abbrev-ref", "HEAD"],
            display="git -C [GITOPS_REPO] rev-parse --abbrev-ref HEAD",
        )
        if not original_head_cmd.ok or not current_branch.ok:
            return self._deploy_failure(
                "cannot read gitops clone branch", lines, exit_code=current_branch.exit_code
            )
        original_branch = current_branch.stdout.strip().splitlines()[-1].strip()
        if original_branch != branch:
            checkout = self._git(
                ["checkout", branch],
                display="git -C [GITOPS_REPO] checkout [BRANCH]",
            )
            if not checkout.ok:
                return self._deploy_failure(
                    "cannot checkout configured gitops branch",
                    lines,
                    exit_code=checkout.exit_code,
                )
        branch_head_cmd = self._git(
            ["rev-parse", "HEAD"],
            display="git -C [GITOPS_REPO] rev-parse HEAD",
        )
        branch_head = branch_head_cmd.stdout.strip()
        if not branch_head_cmd.ok or not _GIT_SHA_RE.fullmatch(branch_head):
            return self._deploy_failure(
                "cannot resolve branch head", lines, exit_code=branch_head_cmd.exit_code
            )
        try:
            release_text = self._release_values_text(build)
        except (OSError, ValueError, json.JSONDecodeError, yaml.YAMLError) as exc:
            detail = (
                str(exc)
                if isinstance(exc, ValueError) and str(exc).startswith("release values")
                else type(exc).__name__
            )
            if original_branch != branch:
                lines.extend(
                    self._restore_original_branch(original_branch, original_head, branch_head)
                )
            return self._deploy_failure(f"release values rendering failed: {detail}", lines)
        repo_root = repo.resolve()
        try:
            target_path = self._safe_release_path(repo_root, release_rel)
        except ValueError as exc:
            lines.extend(
                self._rollback_gitops(
                    branch_head,
                    release_rel,
                    repo_root / release_rel,
                    original_branch,
                    original_head,
                )
            )
            return self._deploy_failure(f"release path invalid: {exc}", lines)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target_path.with_name(f".{target_path.name}.tmp")
        tmp_path.write_text(release_text, encoding="utf-8")
        tmp_path.replace(target_path)
        lines.append(f"release_path: {release_rel.as_posix()}")

        def fail_with_rollback(message: str, exit_code: int = 1) -> DeployResult:
            lines.extend(
                self._rollback_gitops(
                    branch_head,
                    release_rel,
                    target_path,
                    original_branch,
                    original_head,
                )
            )
            return self._deploy_failure(message, lines, exit_code=exit_code)

        add = self._git(
            ["add", "--", release_rel.as_posix()],
            display="git -C [GITOPS_REPO] add -- [RELEASE_PATH]",
        )
        if not add.ok:
            return fail_with_rollback("git add failed", exit_code=add.exit_code)
        staged = self._git(
            ["diff", "--cached", "--quiet", "--", release_rel.as_posix()],
            display="git -C [GITOPS_REPO] diff --cached --quiet -- [RELEASE_PATH]",
        )
        if staged.exit_code not in {0, 1} or staged.timed_out:
            return fail_with_rollback("git staged diff check failed", exit_code=staged.exit_code)
        if staged.exit_code == 1:
            commit = self._git(
                [
                    "commit",
                    "-m",
                    f"factory: release {self.spec.service_name} {build.image_tag}",
                ],
                display="git -C [GITOPS_REPO] commit -m factory-release",
            )
            if not commit.ok:
                return fail_with_rollback("git commit failed", exit_code=commit.exit_code)
            lines.append("commit: created release commit")
        else:
            lines.append("commit: release values unchanged")
        head = self._git(
            ["rev-parse", "HEAD"],
            display="git -C [GITOPS_REPO] rev-parse HEAD",
        )
        release_commit = head.stdout.strip().splitlines()[-1].strip() if head.stdout.strip() else ""
        if not head.ok or not _GIT_SHA_RE.fullmatch(release_commit):
            return fail_with_rollback("cannot resolve release commit", exit_code=head.exit_code)
        lines.append(f"release_commit: {release_commit}")
        push = self._git(
            ["push", remote, f"HEAD:refs/heads/{branch}"],
            display="git -C [GITOPS_REPO] push [REMOTE] HEAD:[BRANCH]",
        )
        if not push.ok:
            return fail_with_rollback("git push failed", exit_code=push.exit_code)
        lines.append("push: ok")
        if original_branch != branch:
            lines.extend(
                self._restore_original_branch(original_branch, original_head, release_commit)
            )
        artifact = self._write_log("G7-deploy.log", "\n".join(lines) + "\n")
        facts: dict[str, Any] = {
            "deploy_ok": True,
            "target_kind": "kubernetes",
            "release_commit": release_commit,
            "release_path": release_rel.as_posix(),
            "release_values_sha256": "sha256:" + hashlib.sha256(release_text.encode()).hexdigest(),
        }
        return DeployResult(
            ok=True,
            target_kind="kubernetes",
            command="deterministic:gitops_release",
            exit_code=0,
            facts=self._redact_value(facts),
            artifacts=[artifact],
        )

    def _safe_release_path(self, repo_root: Path, release_rel: PurePosixPath) -> Path:
        current = repo_root
        for part in release_rel.parts:
            candidate = current / part
            if candidate.is_symlink():
                raise ValueError("release path contains a symlink")
            current = candidate
        resolved = current.resolve()
        if not resolved.is_relative_to(repo_root.resolve()):
            raise ValueError("release path escapes gitops clone")
        return resolved

    def _restore_original_branch(
        self, original_branch: str, original_head: str, release_head: str
    ) -> list[str]:
        del release_head
        if original_branch == "HEAD":
            result = self._git(
                ["checkout", "--detach", original_head],
                display="git -C [GITOPS_REPO] checkout --detach [HEAD]",
            )
        else:
            result = self._git(
                ["checkout", original_branch],
                display="git -C [GITOPS_REPO] checkout [BRANCH]",
            )
        return ["rollback: restored original branch"] if result.ok else []

    def _rollback_gitops(
        self,
        head: str,
        release_rel: PurePosixPath,
        raw_target_path: Path,
        original_branch: str,
        original_head: str,
    ) -> list[str]:
        lines: list[str] = []
        reset = self._git(
            ["reset", "--hard", head],
            display="git -C [GITOPS_REPO] reset --hard [RELEASE_HEAD]",
        )
        if reset.ok:
            lines.append("rollback: restored gitops clone")
        tracked = self._git(
            ["cat-file", "-e", f"{head}:{release_rel.as_posix()}"],
            display="git -C [GITOPS_REPO] cat-file -e [RELEASE_HEAD]:[RELEASE_PATH]",
        )
        if not tracked.ok:
            raw_target_path.unlink(missing_ok=True)
        tmp_path = raw_target_path.with_name(f".{raw_target_path.name}.tmp")
        tmp_path.unlink(missing_ok=True)
        current_branch = self._git(
            ["rev-parse", "--abbrev-ref", "HEAD"],
            display="git -C [GITOPS_REPO] rev-parse --abbrev-ref HEAD",
        )
        if current_branch.ok:
            current_name = current_branch.stdout.strip().splitlines()[-1].strip()
            if current_name != original_branch:
                lines.extend(self._restore_original_branch(original_branch, original_head, head))
        return lines

    # -- wait ready ---------------------------------------------------------
    def _ensure_port_forward(self) -> int:
        if self._port_forward is None:
            local_port = checks.free_port()
            self._port_forward = self._kubectl_client.open_port_forward(
                namespace=self.namespace,
                service=self.spec.service_name,
                local_port=local_port,
                timeout_s=min(30.0, self._command_timeout("release_verify")),
            )
        return int(self._port_forward.local_port)

    def _health_ready(self, port: int) -> bool:
        timeout = min(2.0, max(0.2, self.limits.remaining_wall_clock("release_verify")))
        try:
            with httpx.Client(timeout=timeout, trust_env=False) as client:
                response = client.get(f"http://127.0.0.1:{port}/health/ready")
            if response.status_code != 200:
                return False
            data = response.json()
            return isinstance(data, dict) and data.get("status") == "ok"
        except Exception:
            return False

    def wait_ready(self, build: BuildImageResult, deploy: DeployResult) -> ReadyResult:
        """Reads Argo sync/health and kubectl state read-only until digest and ready."""

        self.limits.check_wall_clock("release_verify")
        if not deploy.ok:
            artifact = self._write_log(
                "G7-ready.log",
                json.dumps(
                    {"healthy": False, "error": "deploy failed; readiness not checked"},
                    sort_keys=True,
                )
                + "\n",
            )
            return ReadyResult(
                ok=False,
                command="deterministic:wait_ready",
                exit_code=1,
                facts=self._redact_value(
                    {
                        "target_kind": "kubernetes",
                        "deploy_ok": False,
                        "ready_ok": False,
                        "healthy": False,
                        "error": "deploy failed; readiness not checked",
                    }
                ),
                artifacts=[artifact],
            )
        release_commit = str(deploy.facts.get("release_commit") or "")
        if not build.image_digest or not _GIT_SHA_RE.fullmatch(release_commit):
            return ReadyResult(
                ok=False,
                command="deterministic:wait_ready",
                exit_code=1,
                facts=self._redact_value(
                    {
                        "target_kind": "kubernetes",
                        "deploy_ok": True,
                        "ready_ok": False,
                        "healthy": False,
                        "error": "missing release commit or image digest",
                    }
                ),
            )
        timeout_s = min(
            self.limits.remaining_wall_clock("release_verify"),
            max(0.5, float(self.config.wait_ready_timeout_s)),
        )
        deadline = time.monotonic() + timeout_s
        healthy = False
        sync_status = ""
        health_status = ""
        sync_revision: str | None = None
        sync_revisions: list[str] = []
        sync_match = False
        argo_healthy = False
        running_image_digest: str | None = None
        digests: list[str] = []
        image_match = False
        ready_replicas = 0
        last_error = ""
        port_forward_ok = False
        while True:
            self.limits.check_wall_clock("release_verify")
            try:
                application = self._argo_client.get_application(
                    self.argo_app,
                    timeout_s=min(5.0, max(0.5, deadline - time.monotonic())),
                )
                status = application.get("status") if isinstance(application, dict) else None
                sync = status.get("sync") if isinstance(status, dict) else None
                health = status.get("health") if isinstance(status, dict) else None
                sync_status = str(sync.get("status") or "") if isinstance(sync, dict) else ""
                health_status = str(health.get("status") or "") if isinstance(health, dict) else ""
                raw_revision = sync.get("revision") if isinstance(sync, dict) else None
                raw_revisions = sync.get("revisions") if isinstance(sync, dict) else None
                sync_revisions = (
                    [item for item in raw_revisions if isinstance(item, str)]
                    if isinstance(raw_revisions, list)
                    else []
                )
                if sync_revisions:
                    # Multi-source Applications expose status.sync.revisions; the list is
                    # authoritative and the matched commit is exported for G7 evidence.
                    matched_revision = release_commit in sync_revisions
                    sync_match = bool(sync_status == "Synced" and matched_revision)
                    sync_revision = release_commit if matched_revision else sync_revisions[0]
                else:
                    legacy_revision = raw_revision if isinstance(raw_revision, str) else None
                    matched_revision = legacy_revision == release_commit
                    sync_match = bool(sync_status == "Synced" and matched_revision)
                    sync_revision = release_commit if matched_revision else legacy_revision
                argo_healthy = health_status == "Healthy"
            except argo_module.ArgoClientError as exc:
                last_error = f"argocd: {exc}"
                sync_match = False
                argo_healthy = False
            try:
                state = self._kubectl_client.read_deployment_state(
                    namespace=self.namespace,
                    service=self.spec.service_name,
                    timeout_s=min(5.0, max(0.5, deadline - time.monotonic())),
                )
                raw_ready = state.get("ready_replicas", 0)
                ready_replicas = (
                    raw_ready
                    if isinstance(raw_ready, int) and not isinstance(raw_ready, bool)
                    else 0
                )
                raw_digests = state.get("running_image_digests", [])
                digests = (
                    [str(item) for item in raw_digests] if isinstance(raw_digests, list) else []
                )
                running_image_digest = next(
                    (item for item in digests if item == build.image_digest),
                    digests[0] if digests else None,
                )
                image_match = build.image_digest in digests
            except kubectl_module.KubectlClientError as exc:
                last_error = f"kubectl: {exc}"
                image_match = False
                ready_replicas = 0
                digests = []
                running_image_digest = None
            if sync_match and argo_healthy and image_match and ready_replicas >= 1:
                try:
                    port = self._ensure_port_forward()
                    port_forward_ok = True
                    if self._health_ready(port):
                        healthy = True
                        break
                    last_error = "health endpoint not ready"
                except (kubectl_module.KubectlClientError, LimitExceeded) as exc:
                    if isinstance(exc, LimitExceeded):
                        raise
                    last_error = f"port-forward: {exc}"
            if time.monotonic() >= deadline:
                break
            time.sleep(0.25)
        facts: dict[str, Any] = {
            "target_kind": "kubernetes",
            "healthy": healthy,
            "deploy_ok": True,
            "ready_ok": healthy,
            "argo_sync_status": sync_status,
            "argo_health_status": health_status,
            "sync_revision": sync_revision,
            "release_commit": release_commit,
            "sync_revision_match": sync_match,
            "running_image_digest": running_image_digest,
            "g6_image_digest": build.image_digest,
            "image_digest_match": image_match,
            "ready_replicas": ready_replicas,
            "port_forward_healthy": port_forward_ok,
            "observed_image_digests": digests,
        }
        if not healthy:
            facts["error"] = last_error or "target did not become ready before timeout"
        redacted_facts = self._redact_value(facts)
        artifact = self._write_log(
            "G7-ready.log", json.dumps(redacted_facts, indent=2, sort_keys=True) + "\n"
        )
        return ReadyResult(
            ok=healthy,
            command="deterministic:wait_ready (argocd read + kubectl get + /health/ready)",
            exit_code=0 if healthy else 1,
            facts=redacted_facts,
            artifacts=[artifact],
        )

    # -- smoke --------------------------------------------------------------
    def _http_check(
        self,
        check: HttpSmokeCheck,
        *,
        base_url: str,
        run_marker: str,
        captures: dict[str, Any],
    ) -> tuple[SmokeCheckResult, dict[str, Any]]:
        body = checks.substitute_templates(check.request_body, run_marker, captures)
        facts: dict[str, Any] = {
            "method": check.method.upper(),
            "path": check.path,
            "expected_status": check.expect_status,
        }
        try:
            timeout = min(
                self.limits.limits.smoke_timeout_s,
                max(0.5, self.limits.remaining_wall_clock("release_verify")),
            )
            with httpx.Client(timeout=timeout, trust_env=False) as client:
                response = client.request(
                    check.method.upper(),
                    f"{base_url}{check.path}",
                    json=body,
                )
            facts["status_code"] = response.status_code
            if response.status_code != check.expect_status:
                facts["error"] = "unexpected HTTP status"
                return (
                    SmokeCheckResult(
                        check_id=check.id,
                        check_type="http_smoke",
                        passed=False,
                        facts=self._redact_value(facts),
                    ),
                    captures,
                )
            try:
                data = response.json()
            except ValueError:
                facts["error"] = "response is not JSON"
                return (
                    SmokeCheckResult(
                        check_id=check.id,
                        check_type="http_smoke",
                        passed=False,
                        facts=self._redact_value(facts),
                    ),
                    captures,
                )
            if not isinstance(data, dict):
                facts["error"] = "response JSON is not an object"
                return (
                    SmokeCheckResult(
                        check_id=check.id,
                        check_type="http_smoke",
                        passed=False,
                        facts=self._redact_value(facts),
                    ),
                    captures,
                )
            matched_fields: dict[str, Any] = {}
            for field_name, expected in check.expect_json_fields.items():
                actual = data.get(field_name)
                matched_fields[field_name] = actual
                if actual != expected:
                    facts["error"] = f"response field mismatch: {field_name}"
                    facts["fields"] = matched_fields
                    return (
                        SmokeCheckResult(
                            check_id=check.id,
                            check_type="http_smoke",
                            passed=False,
                            facts=self._redact_value(facts),
                        ),
                        captures,
                    )
            captured: dict[str, Any] = {}
            for name, path in check.capture.items():
                captured[name] = checks.json_path(data, path)
            merged = dict(captures)
            merged.update(captured)
            facts["fields"] = matched_fields
            facts["captures"] = captured
            return (
                SmokeCheckResult(
                    check_id=check.id,
                    check_type="http_smoke",
                    passed=True,
                    facts=self._redact_value(facts),
                ),
                merged,
            )
        except LimitExceeded:
            raise
        except Exception as exc:
            facts["error"] = f"http smoke failed: {type(exc).__name__}"
            return (
                SmokeCheckResult(
                    check_id=check.id,
                    check_type="http_smoke",
                    passed=False,
                    facts=self._redact_value(facts),
                ),
                captures,
            )

    def _kafka_consumer_config(self, group_id: str) -> dict[str, Any]:
        bootstrap = self.config.kafka_bootstrap_servers
        if not bootstrap:
            raise ValueError("missing KAFKA_BOOTSTRAP_SERVERS")
        config: dict[str, Any] = {
            "bootstrap.servers": bootstrap,
            "group.id": group_id,
            "enable.auto.commit": False,
            "auto.offset.reset": "earliest",
            "enable.partition.eof": False,
        }
        if self.config.kafka_security_protocol:
            config["security.protocol"] = self.config.kafka_security_protocol
        if self.config.kafka_sasl_mechanism:
            config["sasl.mechanism"] = self.config.kafka_sasl_mechanism
        if self.config.kafka_sasl_username:
            config["sasl.username"] = self.config.kafka_sasl_username
        if self.config.kafka_sasl_password:
            config["sasl.password"] = self.config.kafka_sasl_password
        return config

    def _kafka_check(
        self,
        check: KafkaEventCheck,
        *,
        run_marker: str,
        captures: dict[str, Any],
    ) -> SmokeCheckResult:
        event = next((item for item in self.spec.events if item.name == check.event), None)
        facts: dict[str, Any] = {
            "event": check.event,
            "topic": event.topic if event is not None else "",
        }
        if event is None:
            facts["error"] = "unknown event"
            return SmokeCheckResult(
                check_id=check.id,
                check_type="kafka_event",
                passed=False,
                facts=self._redact_value(facts),
            )
        resolved_key = (
            checks.substitute_templates(check.key, run_marker, captures) if check.key else None
        )
        facts["key"] = resolved_key
        timeout_s = min(
            float(check.timeout_s),
            max(0.1, self.limits.remaining_wall_clock("release_verify")),
        )
        try:
            consumer = Consumer(self._kafka_consumer_config(f"factory-smoke-{uuid.uuid4().hex}"))
        except ValueError as exc:
            facts["error"] = str(exc)
            return SmokeCheckResult(
                check_id=check.id,
                check_type="kafka_event",
                passed=False,
                facts=self._redact_value(facts),
            )
        deadline = time.monotonic() + timeout_s
        try:
            consumer.subscribe([event.topic])
            while time.monotonic() < deadline:
                self.limits.check_wall_clock("release_verify")
                message = consumer.poll(0.5)
                if message is None:
                    continue
                error = message.error()
                if error is not None:
                    continue
                raw_key = message.key()
                key_text = (
                    raw_key.decode("utf-8", errors="replace") if raw_key is not None else None
                )
                raw_value = message.value() or b""
                try:
                    envelope = json.loads(raw_value.decode("utf-8"))
                except UnicodeDecodeError, json.JSONDecodeError:
                    continue
                if not isinstance(envelope, dict):
                    continue
                if envelope.get("event_type") != check.event:
                    continue
                if resolved_key is not None and key_text != resolved_key:
                    continue
                matched: dict[str, Any] = {}
                matches = True
                for path, expected in check.match.items():
                    resolved_expected = checks.substitute_templates(expected, run_marker, captures)
                    try:
                        actual = checks.json_path(envelope, path)
                    except KeyError:
                        matches = False
                        matched[path] = None
                        break
                    matched[path] = actual
                    if actual != resolved_expected:
                        matches = False
                        break
                if not matches:
                    continue
                facts.update(
                    {
                        "topic": message.topic(),
                        "observed_key": key_text,
                        "observed_event_type": envelope.get("event_type"),
                        "envelope_sha256": sha256_bytes(raw_value),
                        "matched": matched,
                    }
                )
                return SmokeCheckResult(
                    check_id=check.id,
                    check_type="kafka_event",
                    passed=True,
                    facts=self._redact_value(facts),
                )
            facts["error"] = "matching Kafka event not observed before timeout"
            return SmokeCheckResult(
                check_id=check.id,
                check_type="kafka_event",
                passed=False,
                facts=self._redact_value(facts),
            )
        except LimitExceeded:
            raise
        except Exception as exc:
            facts["error"] = f"kafka smoke failed: {type(exc).__name__}"
            return SmokeCheckResult(
                check_id=check.id,
                check_type="kafka_event",
                passed=False,
                facts=self._redact_value(facts),
            )
        finally:
            consumer.close()

    def _smoke_result(
        self,
        *,
        run_marker: str,
        checks_list: list[SmokeCheckResult],
        ok: bool,
        facts: dict[str, Any] | None = None,
    ) -> SmokeResult:
        payload = {
            "run_marker": run_marker,
            "checks": [item.model_dump(mode="json") for item in checks_list],
        }
        artifact = self._write_log(
            "G8-smoke.log", json.dumps(payload, indent=2, sort_keys=True) + "\n"
        )
        smoke_facts = {
            "target_kind": "kubernetes",
            "run_marker": run_marker,
            "all_passed": ok,
            "checks": [item.model_dump(mode="json") for item in checks_list],
            **(facts or {}),
        }
        return SmokeResult(
            ok=ok,
            run_marker=run_marker,
            checks=checks_list,
            command="deterministic:smoke (port-forward HTTP + external Kafka)",
            exit_code=0 if ok else 1,
            facts=self._redact_value(smoke_facts),
            artifacts=[artifact],
        )

    def smoke(self, build: BuildImageResult, ready: ReadyResult) -> SmokeResult:
        """Runs DoD HTTP checks through port-forward and Kafka checks on external Kafka."""

        del build
        self.limits.check_wall_clock("release_verify")
        run_marker = f"sf-{self.run_id}"
        if not ready.ok:
            failed = [
                SmokeCheckResult(
                    check_id=check.id,
                    check_type=check.type,
                    passed=False,
                    facts=self._redact_value({"skipped": True, "reason": "target not ready"}),
                )
                for check in self.spec.dod
            ]
            return self._smoke_result(run_marker=run_marker, checks_list=failed, ok=False)
        try:
            port = self._ensure_port_forward()
        except (kubectl_module.KubectlClientError, LimitExceeded) as exc:
            if isinstance(exc, LimitExceeded):
                raise
            failed = [
                SmokeCheckResult(
                    check_id=check.id,
                    check_type=check.type,
                    passed=False,
                    facts=self._redact_value(
                        {"error": f"port-forward failed: {type(exc).__name__}"}
                    ),
                )
                for check in self.spec.dod
            ]
            return self._smoke_result(
                run_marker=run_marker,
                checks_list=failed,
                ok=False,
                facts={"error": "port-forward failed"},
            )
        base_url = f"http://127.0.0.1:{port}"
        results: list[SmokeCheckResult] = []
        captures: dict[str, Any] = {}
        prior_failed = False
        for check in self.spec.dod:
            if prior_failed:
                results.append(
                    SmokeCheckResult(
                        check_id=check.id,
                        check_type=check.type,
                        passed=False,
                        facts=self._redact_value(
                            {"skipped": True, "reason": "previous smoke check failed"}
                        ),
                    )
                )
                continue
            if isinstance(check, HttpSmokeCheck):
                result, captures = self._http_check(
                    check, base_url=base_url, run_marker=run_marker, captures=captures
                )
            elif isinstance(check, KafkaEventCheck):
                result = self._kafka_check(check, run_marker=run_marker, captures=captures)
            else:  # pragma: no cover - discriminated union exhaustiveness
                result = SmokeCheckResult(
                    check_id=check.id,
                    check_type="http_smoke",
                    passed=False,
                    facts=self._redact_value({"error": "unsupported DoD check"}),
                )
            results.append(result)
            if not result.passed:
                prior_failed = True
        all_passed = bool(results) and all(item.passed for item in results)
        return self._smoke_result(run_marker=run_marker, checks_list=results, ok=all_passed)

    # -- observability ------------------------------------------------------
    def _dashboard_configmap_valid(
        self, *, expected_dashboard: dict[str, Any]
    ) -> tuple[bool, str | None, str | None]:
        cm_name = f"{self.spec.service_name}-dashboard"
        key = f"{self.spec.service_name}-dashboard.json"
        try:
            document = self._kubectl_client.read_configmap(
                namespace=self.namespace,
                name=cm_name,
                timeout_s=min(10.0, self._command_timeout("release_verify")),
            )
        except (kubectl_module.KubectlClientError, LimitExceeded) as exc:
            if isinstance(exc, LimitExceeded):
                raise
            return False, cm_name, f"configmap read failed: {type(exc).__name__}"
        if not isinstance(document, dict):
            return False, cm_name, "dashboard ConfigMap is not applied"
        metadata = document.get("metadata")
        if not isinstance(metadata, dict) or metadata.get("name") != cm_name:
            return False, cm_name, "dashboard ConfigMap metadata mismatch"
        namespace = metadata.get("namespace")
        if namespace is not None and namespace != self.namespace:
            return False, cm_name, "dashboard ConfigMap namespace mismatch"
        labels = metadata.get("labels")
        if not isinstance(labels, dict) or labels.get("grafana_dashboard") != "1":
            return False, cm_name, "dashboard ConfigMap grafana_dashboard label missing"
        data = document.get("data")
        if not isinstance(data, dict) or not isinstance(data.get(key), str):
            return False, cm_name, "dashboard ConfigMap data key missing"
        try:
            embedded = json.loads(data[key])
        except json.JSONDecodeError:
            return False, cm_name, "dashboard ConfigMap JSON invalid"
        if embedded != expected_dashboard:
            return False, cm_name, "dashboard ConfigMap JSON mismatch"
        return True, cm_name, None

    def observability_check(
        self,
        build: BuildImageResult,
        ready: ReadyResult,
        smoke: SmokeResult,
    ) -> ObservabilityResult:
        """Checks /metrics via port-forward and the applied dashboard ConfigMap."""

        del build, ready
        self.limits.check_wall_clock("release_verify")
        required = checks.required_series_spec(self.spec)
        try:
            port = self._ensure_port_forward()
        except (kubectl_module.KubectlClientError, LimitExceeded) as exc:
            if isinstance(exc, LimitExceeded):
                raise
            facts = {
                "target_kind": "kubernetes",
                "required_series_present": False,
                "missing_series": [
                    {"name": item["name"], "labels": item["labels"]} for item in required
                ],
                "dashboard_valid": False,
                "dashboard_queries": [],
                "dashboard_missing_series": [],
                "dashboard_configmap_applied": False,
                "dashboard_configmap_name": f"{self.spec.service_name}-dashboard",
                "namespace": self.namespace,
                "error": f"port-forward failed: {type(exc).__name__}",
            }
            artifact = self._write_log(
                "G9-observability.log", json.dumps(facts, indent=2, sort_keys=True) + "\n"
            )
            return ObservabilityResult(
                ok=False,
                command="deterministic:observability_check",
                exit_code=1,
                facts=self._redact_value(facts),
                artifacts=[artifact],
            )
        url = f"http://127.0.0.1:{port}/metrics"
        samples: list[dict[str, Any]] = []
        observed_names: set[str] = set()
        missing: list[dict[str, Any]] = []
        endpoint_errors: list[str] = []
        deadline = time.monotonic() + min(
            10.0, max(0.5, self.limits.remaining_wall_clock("release_verify"))
        )
        client = httpx.Client(timeout=3.0, trust_env=False)
        try:
            while True:
                samples = []
                observed_names = set()
                endpoint_errors = []
                try:
                    response = client.get(url)
                    if response.status_code != 200:
                        endpoint_errors.append(f"api: HTTP {response.status_code}")
                    else:
                        text = response.text
                        observed_names.update(checks.metric_names_from_text(text))
                        samples = checks.parse_metric_samples(text)
                except Exception as exc:
                    endpoint_errors.append(f"api: {type(exc).__name__}")
                missing = [
                    {"name": item["name"], "labels": item["labels"]}
                    for item in required
                    if not checks.has_sample(
                        samples,
                        item["name"],
                        item["labels"],
                        minimum=float(item["minimum"]),
                    )
                ]
                if not missing or time.monotonic() >= deadline:
                    break
                time.sleep(0.25)
        finally:
            client.close()
        series_present = not missing and not endpoint_errors

        dashboard_path = self.workspace / "dashboards" / f"{self.spec.service_name}.json"
        dashboard_queries: list[str] = []
        dashboard_missing: list[str] = []
        invalid_selectors: list[dict[str, Any]] = []
        dashboard_json_valid = False
        dashboard_error: str | None = None
        expected_dashboard: dict[str, Any] = {}
        try:
            document = json.loads(dashboard_path.read_text(encoding="utf-8"))
            if not isinstance(document, dict):
                raise ValueError("dashboard root is not an object")
            expected_dashboard = document
            expressions = checks.dashboard_expressions(document)
            selectors = checks.dashboard_selectors(expressions)
            dashboard_queries = sorted(
                {metric for metric, _labels in selectors}
                or set(checks.dashboard_metric_names(expressions))
            )
            dashboard_missing = sorted(set(dashboard_queries) - observed_names)
            invalid_selectors = [
                {"metric": metric, "labels": labels}
                for metric, labels in selectors
                if metric not in observed_names
                or not checks.selector_matches(samples, metric, labels)
            ]
            dashboard_json_valid = (
                bool(dashboard_queries) and not dashboard_missing and not invalid_selectors
            )
            if not dashboard_queries:
                dashboard_error = "dashboard has no metric queries"
            elif dashboard_missing:
                dashboard_error = "dashboard queries reference missing series"
            elif invalid_selectors:
                dashboard_error = "dashboard queries reference missing label series"
        except Exception as exc:
            dashboard_error = f"dashboard invalid: {type(exc).__name__}"
        configmap_valid, cm_name, configmap_error = self._dashboard_configmap_valid(
            expected_dashboard=expected_dashboard
        )
        passed = bool(series_present and dashboard_json_valid and configmap_valid and smoke.ok)
        facts: dict[str, Any] = {
            "target_kind": "kubernetes",
            "required_series_present": series_present,
            "required_series": [
                {"name": item["name"], "labels": item["labels"]} for item in required
            ],
            "missing_series": missing,
            "observed_series": sorted(observed_names),
            "dashboard_valid": dashboard_json_valid,
            "dashboard_queries": dashboard_queries,
            "dashboard_missing_series": dashboard_missing,
            "dashboard_invalid_selectors": invalid_selectors,
            "dashboard_configmap_applied": configmap_valid,
            "dashboard_configmap_name": cm_name,
            "namespace": self.namespace,
        }
        if endpoint_errors:
            facts["errors"] = endpoint_errors
        if dashboard_error:
            facts["dashboard_error"] = dashboard_error
        if configmap_error:
            facts["dashboard_configmap_error"] = configmap_error
        redacted_facts = self._redact_value(facts)
        artifact = self._write_log(
            "G9-observability.log", json.dumps(redacted_facts, indent=2, sort_keys=True) + "\n"
        )
        return ObservabilityResult(
            ok=passed,
            command="deterministic:observability_check (port-forward /metrics + ConfigMap get)",
            exit_code=0 if passed else 1,
            facts=redacted_facts,
            artifacts=[artifact],
        )

    def cleanup(self) -> list[str]:
        """Closes local port-forward and HTTP clients; leaves GitOps/namespace untouched."""

        errors: list[str] = []
        if self._port_forward is not None:
            try:
                self._port_forward.close()
            except Exception as exc:
                errors.append(f"port-forward close failed: {type(exc).__name__}")
            self._port_forward = None
        try:
            self._argo_client.close()
        except Exception as exc:
            errors.append(f"argocd client close failed: {type(exc).__name__}")
        return errors


__all__ = ["KubernetesTarget", "KubernetesTargetError", "source_content_hash"]

"""Command-line interface for the service factory."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from factory_harness.metrics.export import merge_metrics_files
from factory_harness.metrics.registry import HarnessMetrics
from factory_harness.redaction import Redactor
from factory_harness.state.store import RunStore, UnsupportedSchemaVersion
from factory_harness.trace import write_trace_jsonl

from service_factory.approvals import (
    ApprovalDigestMismatchError,
    ApprovalError,
    approve_run,
    import_recorded_approval,
    reject_run,
    verify_recorded_approval,
)
from service_factory.config import FactoryConfig, load_config, make_config_redactor
from service_factory.economics import write_run_economics
from service_factory.pipeline.resume import resume_run
from service_factory.pipeline.stages import run_pipeline, run_validate
from service_factory.release.scope import target_scope_digest, target_scope_redaction_values


def build_parser() -> argparse.ArgumentParser:
    """Builds the factory CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="factory",
        description="Golden-path spec-to-service factory.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    validate = subparsers.add_parser(
        "validate",
        help="validate a spec folder before generation",
    )
    validate.add_argument("spec_folder", help="path to the spec folder")
    run = subparsers.add_parser(
        "run",
        help="run the validate and planner stages for a spec folder, or resume an approved run",
    )
    run.add_argument("spec_folder", nargs="?", help="path to the spec folder")
    run.add_argument(
        "--resume",
        dest="resume_run_id",
        metavar="RUN_ID",
        help="resume an approved_pending_builder run under the configured runs dir",
    )

    approve = subparsers.add_parser(
        "approve",
        help="record a digest-bound human approval or import a replay approval",
    )
    approve.add_argument("run_id", help="run identifier under the configured runs dir")
    approve_source = approve.add_mutually_exclusive_group(required=True)
    approve_source.add_argument("--by", dest="approver", metavar="NAME")
    approve_source.add_argument("--from-artifact", dest="from_artifact", metavar="PATH")
    approve.add_argument("--note", default="", help="optional redacted human note")

    reject = subparsers.add_parser(
        "reject",
        help="record a digest-bound human rejection and end the run",
    )
    reject.add_argument("run_id", help="run identifier under the configured runs dir")
    reject.add_argument("--by", dest="approver", required=True, metavar="NAME")
    reject.add_argument("--note", default="", help="optional redacted human note")

    verify = subparsers.add_parser(
        "verify-approval",
        help="verify the latest approval record against current artifacts without mutation",
    )
    verify.add_argument("run_id", help="run identifier under the configured runs dir")
    return parser


def _redactor_for(config: FactoryConfig) -> Redactor:
    return make_config_redactor(config)


def _metadata_redactor_for(config: FactoryConfig) -> Redactor:
    values = [*config.secret_values(), *target_scope_redaction_values(config)]
    return Redactor(secret_values=list(dict.fromkeys(values)))


def _run_approval_command(args: argparse.Namespace, *, config: FactoryConfig) -> int:
    """Handles approve/reject/verify-approval without constructing a model adapter."""
    redactor = _redactor_for(config)
    metadata_redactor = _metadata_redactor_for(config)
    target_digest = target_scope_digest(config)
    run_id = str(args.run_id)
    if args.command == "approve" and args.from_artifact and args.note:
        print(
            redactor.redact_text("error: --note cannot be combined with --from-artifact"),
            file=sys.stderr,
        )
        return 2
    run_dir = Path(config.runs_dir) / run_id
    if not run_dir.is_dir() or not (run_dir / "state.sqlite3").is_file():
        print(redactor.redact_text(f"error: run not found: {run_id}"), file=sys.stderr)
        return 2

    store: RunStore | None = None
    try:
        try:
            store = RunStore(run_dir / "state.sqlite3")
            store.get_run(run_id)
        except UnsupportedSchemaVersion:
            raise
        except KeyError:
            print(redactor.redact_text(f"error: run not found: {run_id}"), file=sys.stderr)
            return 2
        try:
            if args.command == "verify-approval":
                verify_recorded_approval(
                    store,
                    run_dir,
                    run_id,
                    target_scope_digest=target_digest,
                )
                print(redactor.redact_text(f"run_id: {run_id}"), file=sys.stdout)
                print(redactor.redact_text("status: verified"), file=sys.stdout)
                return 0

            if args.command == "approve":
                if args.from_artifact:
                    outcome = import_recorded_approval(
                        store,
                        run_dir,
                        run_id,
                        args.from_artifact,
                        target_scope_digest=target_digest,
                        redactor=redactor,
                        metadata_redactor=metadata_redactor,
                    )
                else:
                    outcome = approve_run(
                        store,
                        run_dir,
                        run_id,
                        approver=args.approver,
                        target_scope_digest=target_digest,
                        note=args.note,
                        redactor=redactor,
                        metadata_redactor=metadata_redactor,
                    )
            elif args.command == "reject":
                outcome = reject_run(
                    store,
                    run_dir,
                    run_id,
                    approver=args.approver,
                    note=args.note,
                    redactor=redactor,
                    metadata_redactor=metadata_redactor,
                )
            else:
                return 2

            metrics = HarnessMetrics()
            metrics.set_human_gate_pause_duration(outcome.pause_duration_s)
            metrics.record_human_gate_decision(outcome.decision)
            metrics.record_checkpoint("human_gate")
            metrics.record_run(outcome.mode, outcome.status, outcome.active_wall_s)
            merge_metrics_files(
                run_dir,
                new_metrics=metrics,
                status=outcome.status,
                wall_clock_s=outcome.active_wall_s,
                redactor=redactor,
            )
            write_trace_jsonl(run_dir, store, run_id, redactor=redactor)
            write_run_economics(run_dir, store, run_id, redactor)
            print(redactor.redact_text(f"run_id: {outcome.run_id}"), file=sys.stdout)
            print(redactor.redact_text(f"status: {outcome.status}"), file=sys.stdout)
            print(redactor.redact_text(f"decision: {outcome.decision}"), file=sys.stdout)
            return 0
        except ApprovalDigestMismatchError as exc:
            print(
                redactor.redact_text(f"error: approval_digest_mismatch: {exc}"),
                file=sys.stderr,
            )
            return 1
        except ApprovalError as exc:
            print(
                redactor.redact_text(f"error: {exc.error_code}: {exc}"),
                file=sys.stderr,
            )
            return 1
        except Exception as exc:
            print(redactor.redact_text(f"error: {exc}"), file=sys.stderr)
            return 1
    except Exception as exc:
        print(redactor.redact_text(f"error: {exc}"), file=sys.stderr)
        return 1
    finally:
        if store is not None:
            store.close()


def main(argv: list[str] | None = None) -> int:
    """Runs the factory CLI and returns a process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        config = load_config()
    except Exception as exc:
        redactor = Redactor()
        print(redactor.redact_text(f"error: {exc}"), file=sys.stderr)
        return 2

    if args.command in {"approve", "reject", "verify-approval"}:
        try:
            return _run_approval_command(args, config=config)
        except Exception as exc:
            redactor = _redactor_for(config)
            print(redactor.redact_text(f"error: {exc}"), file=sys.stderr)
            return 1

    if args.command == "run":
        redactor = _redactor_for(config)
        if args.resume_run_id is not None:
            if args.spec_folder:
                print(
                    redactor.redact_text("error: --resume cannot be combined with spec_folder"),
                    file=sys.stderr,
                )
                return 2
            try:
                return resume_run(str(args.resume_run_id), config=config)
            except Exception as exc:
                print(redactor.redact_text(f"error: {exc}"), file=sys.stderr)
                return 1
        if not args.spec_folder:
            print(
                redactor.redact_text("error: spec_folder is required unless --resume is used"),
                file=sys.stderr,
            )
            return 2
        handler = run_pipeline
    elif args.command == "validate":
        handler = run_validate
    else:
        return 2

    try:
        return handler(args.spec_folder, config=config)
    except Exception as exc:
        redactor = _redactor_for(config)
        print(redactor.redact_text(f"error: {exc}"), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

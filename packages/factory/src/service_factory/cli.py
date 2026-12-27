"""Command-line interface for the service factory."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from factory_harness.economics.aggregation import load_acceptance_file
from factory_harness.economics.cohort import (
    aggregate_run_dirs,
    load_model_attribution,
    render_cohort_markdown,
)
from factory_harness.economics.pricing import load_pricing_catalog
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
from service_factory.economics import (
    load_configured_acceptance,
    load_configured_pricing,
    write_run_economics,
)
from service_factory.metrics_export import export_run_metrics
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

    economics = subparsers.add_parser(
        "economics",
        help="aggregate deterministic economic reports for one or more runs",
    )
    economics.add_argument("run_ids", nargs="*", help="run identifiers (default: all runs)")
    economics.add_argument("--pricing", metavar="PATH", help="versioned pricing catalog JSON")
    economics.add_argument("--acceptance", metavar="PATH", help="independent acceptance JSON")
    economics.add_argument(
        "--attribution", metavar="PATH", help="documented model attribution JSON"
    )
    economics.add_argument(
        "--quality-threshold",
        type=float,
        default=None,
        help="explicit independent quality score threshold",
    )
    economics.add_argument("--json", dest="json_out", metavar="PATH", help="write cohort JSON")
    economics.add_argument("--md", dest="md_out", metavar="PATH", help="write cohort Markdown")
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
            try:
                write_run_economics(run_dir, store, run_id, redactor)
            except Exception as exc:
                print(
                    redactor.redact_text(f"warning: economics report failed: {exc}"),
                    file=sys.stderr,
                )
            else:
                if args.command in {"approve", "reject"}:
                    warning = export_run_metrics(run_dir, redactor=redactor)
                    if warning is not None:
                        print(redactor.redact_text(f"warning: {warning}"), file=sys.stderr)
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


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"{path.name}.tmp")
    tmp_path.write_text(text, encoding="utf-8")
    tmp_path.replace(path)


def _run_economics_command(args: argparse.Namespace, *, config: FactoryConfig) -> int:
    redactor = _redactor_for(config)
    runs_dir = Path(config.runs_dir)
    run_ids = [str(item) for item in args.run_ids]
    if run_ids:
        for run_id in run_ids:
            if (
                not run_id
                or run_id != run_id.strip()
                or run_id in {".", ".."}
                or any(character in run_id for character in ("/", "\\", "\x00"))
            ):
                print(redactor.redact_text("error: invalid run id"), file=sys.stderr)
                return 2
            run_dir = runs_dir / run_id
            if not run_dir.is_dir() or not (run_dir / "state.sqlite3").is_file():
                print(redactor.redact_text(f"error: run not found: {run_id}"), file=sys.stderr)
                return 2
        run_dirs = [runs_dir / run_id for run_id in run_ids]
    else:
        run_dirs = (
            sorted(
                path
                for path in runs_dir.iterdir()
                if path.is_dir() and (path / "state.sqlite3").is_file()
            )
            if runs_dir.is_dir()
            else []
        )
        if not run_dirs:
            print(redactor.redact_text("error: no runs found"), file=sys.stderr)
            return 2

    pricing = (
        load_pricing_catalog(args.pricing)
        if args.pricing is not None
        else load_configured_pricing()
    )
    acceptance = (
        load_acceptance_file(args.acceptance)
        if args.acceptance is not None
        else load_configured_acceptance()
    )
    attribution = load_model_attribution(args.attribution) if args.attribution is not None else None
    document = aggregate_run_dirs(
        run_dirs,
        pricing=pricing,
        acceptance=acceptance,
        quality_threshold=args.quality_threshold,
        model_attribution=attribution,
    )
    redacted = redactor.redact_value(document)
    markdown = redactor.redact_text(render_cohort_markdown(redacted))
    if args.json_out is not None:
        _write_text_atomic(
            Path(args.json_out),
            json.dumps(redacted, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
        )
    if args.md_out is not None:
        _write_text_atomic(Path(args.md_out), markdown)
    for run in redacted.get("runs", []):
        if isinstance(run, dict):
            print(redactor.redact_text(f"run_id: {run.get('run_id')}"), file=sys.stdout)
    print(f"runs: {redacted['cohort']['total_attempts']}", file=sys.stdout)
    print(f"successful_attempts: {redacted['cohort']['successful_attempts']}", file=sys.stdout)
    return 0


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

    if args.command == "economics":
        try:
            return _run_economics_command(args, config=config)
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

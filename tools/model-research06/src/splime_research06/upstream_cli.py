"""Explicit staged research CLI. validate/preview have no Host or network actions."""

from __future__ import annotations
import argparse
import os
from pathlib import Path
from .core import Refusal, load_json, encoded, require
from .upstream_contract import (
    CONTRACT,
    checked_plan,
    envelope,
    human_view,
    plan_hash,
    target_summary,
    verify_implementation,
    AUTHORIZATION_RECORD_LIMIT,
    CONTINUATION_RECORD_LIMIT,
)


def publish_receipt(path, receipt):
    """Canonical v4 stores an unacknowledged record; only the caller can ACK.

    An ACK cannot acknowledge its own future fsync/readback. Even if cleanup is
    impossible, current-owned bytes never assert successful publication/exit.
    """
    inode = None
    created = False
    errors = []
    stage = "open"
    try:
        f = path.open("xb")  # No replacement, including a previous failed command.
        created = True
        try:
            s = os.fstat(f.fileno())
            inode = (s.st_dev, s.st_ino)
            payload = encoded(
                dict(
                    format_version="splime-staged-cli-receipt/4",
                    status="UNACKNOWLEDGED",
                    exit_code=None,
                    receipt_saved=False,
                    command_status=receipt["status"],
                    operation_exit_code=receipt["exit_code"],
                    action=receipt["action"],
                    result=receipt["result"],
                    errors=list(receipt["errors"]),
                )
            )
            stage = "write"
            require(f.write(payload) == len(payload), "RECEIPT_SHORT_WRITE")
            stage = "flush"
            f.flush()
            stage = "fsync"
            os.fsync(f.fileno())
        finally:
            try:
                f.close()
            except Exception as error:
                errors.append(dict(phase="receipt_close", type=type(error).__name__))
        require(not errors, "RECEIPT_CLOSE_UNKNOWN")
        stage = "readback"
        require(path.read_bytes() == payload, "RECEIPT_ACK")
        s = path.lstat()
        require((s.st_dev, s.st_ino) == inode, "RECEIPT_IDENTITY")
        return dict(
            acknowledged=True,
            canonical_status="UNACKNOWLEDGED",
            sha256=__import__("hashlib").sha256(payload).hexdigest(),
        ), []
    except Exception as error:
        errors.insert(
            0,
            dict(
                phase="receipt",
                stage=stage,
                type=type(error).__name__,
                code=str(getattr(error, "code", type(error).__name__)),
            ),
        )
        cleanup = "OWNERSHIP_UNKNOWN" if created else "NOT_OWNED"
        if inode is not None:
            try:
                s = path.lstat()
                require((s.st_dev, s.st_ino) == inode, "RECEIPT_CLEANUP_IDENTITY")
                path.unlink()
                cleanup = "UNLINK_RETURNED"  # No crash-durability claim for deletion.
            except Exception as secondary:
                cleanup = "UNKNOWN"
                errors.append(dict(phase="receipt_cleanup", type=type(secondary).__name__))
        return dict(acknowledged=False, canonical_status="UNACKNOWLEDGED_OR_PARTIAL", cleanup=cleanup), errors


def preview(plan):
    plan = checked_plan(plan)
    origins = verify_implementation(plan)
    return dict(
        status="NOT_AUTHORIZED",
        external="EXTERNAL_NOT_RUN",
        plan_digest=plan_hash(plan),
        contract=CONTRACT,
        application_cap=plan["budget"],
        envelope=envelope(plan["resources"]),
        body_one_set=sum(r["bytes"] for r in plan["resources"]),
        methods=["HEAD", "GET"],
        targets=[dict(resource=r["id"], target=target_summary(r["url"])) for r in plan["resources"]],
        automatic_follow=0,
        automatic_retries=0,
        runtime_qualified=False,
        origins=origins,
        unknown=[
            "actual CDN exact targets",
            "HEAD support/response headers/ETag",
            "prefix SHA/metadata fit",
            "archive members/platform/dependencies",
            "qwen05 retained fetch receipt/time",
            "global physical disk cap",
        ],
        rule="Each exact header target and body observation requires separate append-only authorization.",
    )


def digest_file(path):
    from .core import read_regular, digest

    return digest(read_regular(path, 65536))


def draft_artifact(path, value):
    require(path is not None and path.is_absolute(), "DRAFT_OUTPUT_REQUIRED")
    payload = encoded(value)
    with path.open("xb") as stream:
        require(stream.write(payload) == len(payload), "DRAFT_SHORT_WRITE")
        stream.flush()
        os.fsync(stream.fileno())
    require(path.read_bytes() == payload, "DRAFT_READBACK")
    from .core import digest

    return dict(
        status=value["status"],
        artifact=str(path),
        sha256=digest(payload),
        network_authority=0,
        grants_created=0,
    )


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "action",
        choices=[
            "validate",
            "preview",
            "init",
            "authorize",
            "headers",
            "body",
            "replay",
            "readback",
            "settle",
            "prepare-continuation",
            "preview-continuation",
            "activate",
            "refresh",
            "proposal",
        ],
    )
    p.add_argument("--plan", type=Path, required=True)
    p.add_argument("--root", type=Path)
    p.add_argument("--host", type=Path)
    p.add_argument("--home", type=Path)
    p.add_argument("--resource")
    p.add_argument("--grant")
    p.add_argument("--record", type=Path)
    p.add_argument("--confirm-plan-digest")
    p.add_argument("--receipt", type=Path)
    p.add_argument("--continuation", type=Path)
    p.add_argument("--binding", type=Path)
    p.add_argument("--historical-carry", type=int)
    p.add_argument("--output", type=Path)
    p.add_argument("--proposal-phase", choices=["headers", "body"])
    p.add_argument("--confirm-continuation-digest")
    args = p.parse_args(argv)
    host = runner = None
    result = None
    errors = []
    exit_code = 0
    try:
        legacy = args.continuation is not None or args.action == "prepare-continuation"
        plan = checked_plan(load_json(args.plan, 65536), legacy=legacy)
        cont = load_json(args.continuation, CONTINUATION_RECORD_LIMIT) if args.continuation else None
        if cont is not None:
            from .continuation import validate

            continuation_hash = validate(plan, cont)
            require(digest_file(args.plan) == cont["base_plan_file_sha256"], "CONTINUATION_BASE_FILE")
        if args.action == "prepare-continuation":
            from .continuation import prepare

            require(
                args.binding is not None and args.host is not None and args.home is not None,
                "CONTINUATION_ARGUMENTS",
            )
            value = prepare(
                plan,
                load_json(args.binding, 65536),
                args.host,
                args.home,
                historical_carry=args.historical_carry,
                base_file_sha256=digest_file(args.plan),
            )
            result = draft_artifact(args.output, value)
        elif args.action == "preview-continuation":
            require(cont is not None, "CONTINUATION_REQUIRED")
            result = dict(
                status="NOT_AUTHORIZED",
                continuation=continuation_hash,
                network_authority=0,
                contract=CONTRACT,
                freshness_policy=cont["freshness_policy"],
                historical_carry=cont["historical_carry"],
                base_application_debit=cont["snapshot"]["policy"][2],
                active_check="NOT_RUN_READ_ONLY_PREVIEW",
            )
        elif args.action == "proposal":
            from .upstream_approval import grouped

            require(args.record is not None, "PROPOSAL_ARGUMENTS")
            value = grouped(
                plan,
                load_json(args.record, 1 << 20)["observations"],
                args.proposal_phase,
                continuation=continuation_hash if cont is not None else None,
            )
            result = draft_artifact(args.output, value)
        elif args.action in ("validate", "preview"):
            result = preview(plan)
        else:
            record_input = (
                load_json(args.record, AUTHORIZATION_RECORD_LIMIT)
                if args.action in ("authorize", "activate") and args.record is not None
                else None
            )
            require(
                all(v is not None and v.is_absolute() for v in (args.root, args.host, args.home)),
                "OWN_ROOTS_REQUIRED",
            )
            require(plan["scope"] == "future-real", "PRODUCTION_CLI_SCOPE")
            if args.action == "authorize":
                require(
                    args.confirm_plan_digest == plan_hash(plan) and args.record is not None,
                    "EXPLICIT_AUTHORIZATION_REQUIRED",
                    blocked=True,
                )
            if args.action == "activate":
                require(
                    cont is not None
                    and args.record is not None
                    and args.confirm_continuation_digest == continuation_hash,
                    "EXPLICIT_CONTINUATION_APPROVAL",
                    blocked=True,
                )
            if cont is not None:
                require(
                    str(args.root) == plan["store"]
                    and str(args.host) == cont["identity"]["host_root"]
                    and str(args.home) == cont["identity"]["home"],
                    "CONTINUATION_IDENTITY",
                )
            if args.action == "activate":
                from .continuation import activation_permission

                require(
                    encoded(record_input)
                    == encoded(activation_permission(cont, record_input.get("approval"))),
                    "EXPLICIT_CONTINUATION_APPROVAL",
                    blocked=True,
                )
            elif cont is not None:
                from .continuation import active

                active(plan, cont)  # No Host construction/write for an unactivated draft.
            if args.action == "authorize":
                from .upstream_contract import authorization, REVALIDATION_HEADERS

                resource = next((r for r in plan["resources"] if r["id"] == args.resource), None)
                require(resource is not None and record_input is not None, "AUTHORIZATION_ARGUMENTS")
                expected = authorization(
                    plan,
                    resource,
                    record_input.get("phase"),
                    record_input.get("target"),
                    observation=record_input.get("observation"),
                    approval=record_input.get("approval"),
                    continuation=continuation_hash if cont is not None else None,
                    prior_attempt=record_input.get("prior_attempt"),
                    revalidation=record_input.get("request_headers") == REVALIDATION_HEADERS,
                )
                require(encoded(expected) == encoded(record_input), "AUTHORIZATION_DRIFT")
            from spl.daemon.host_resources import HostAuthority
            from .upstream import ResearchRunner

            host = HostAuthority(args.host, args.home)
            if args.action == "activate":
                from .continuation import activate

                result = activate(plan, cont, record_input, host)
            else:
                runner = ResearchRunner(
                    args.root, host, plan, reopen=args.action != "init", continuation=cont
                )
            if args.action == "activate":
                pass
            elif args.action == "authorize":
                from .core import digest

                existed = (
                    runner.db.execute(
                        "SELECT 1 FROM authorizations WHERE hash=?", (digest(encoded(record_input)),)
                    ).fetchone()
                    is not None
                )
                result = dict(
                    status="AUTHORIZATION_ALREADY_PRESENT" if existed else "AUTHORIZATION_APPENDED",
                    grant=runner.authorize(args.resource, record_input),
                )
            elif args.action in ("headers", "body", "refresh"):
                result = runner.perform(args.action, args.resource, args.grant)
            elif args.action == "replay":
                result = runner.perform("replay")
            elif args.action == "settle":
                result = runner.settle()
            else:
                result = runner.readback()
    except Exception as e:
        exit_code = 2
        error = dict(phase="primary", type=type(e).__name__, code=str(getattr(e, "code", type(e).__name__)))
        if not isinstance(e, Refusal) or getattr(e, "cleanup_failures", None):
            from .workspace import failure_dict

            error["diagnostic"] = failure_dict(e)
        errors.append(error)
        if runner is not None:
            try:
                result = runner.readback()
            except Exception as secondary:
                errors.append(dict(phase="readback", type=type(secondary).__name__))
    finally:
        for name, value in (("runner", runner), ("host", host)):
            if value is not None:
                try:
                    value.close()
                except Exception as e:
                    exit_code = 2
                    errors.append(
                        dict(
                            phase=name + "_close",
                            type=type(e).__name__,
                            code=str(getattr(e, "code", type(e).__name__)),
                        )
                    )
    receipt = dict(
        status="ERROR" if errors else "RECORDED",
        exit_code=exit_code,
        receipt_saved=False,
        action=args.action,
        result=result,
        errors=errors,
    )
    if args.receipt is not None:
        artifact, receipt_errors = publish_receipt(args.receipt, receipt)
        receipt["receipt_artifact"] = artifact
        if receipt_errors:
            exit_code = 2
            receipt.update(status="ERROR", exit_code=2)
            receipt["errors"].extend(receipt_errors)
        else:
            receipt["receipt_saved"] = True
    print(encoded(human_view(receipt)).decode())
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())

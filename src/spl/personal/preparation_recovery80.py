"""Current-session cut for an immutable, permanently frozen preparation.

Distinct from historical creator-session recovery79: never reconstructs a past
UUID, never authorizes GO, and never proves storage absence or Task success.
"""

import hashlib
import json
import os
import re
import shlex
import stat
from pathlib import Path
from uuid import UUID
from .os_session import session_witness
from .validation import digest
from .sandbox_adapter12 import BackendError
from . import preparation_recovery79 as prior

PURPOSE = "preparation80_current_session_cut_end_only"


def fail(code):
    raise BackendError("preparation80_" + code, unknown=True)


def changed(old, current):
    try:
        keys = {"provider", "session_uuid", "legacy_boot_sha256"}
        return (
            set(old) == set(current) == keys
            and old["provider"] == current["provider"]
            and old["provider"] in {"darwin-kern.bootsessionuuid-v1", "linux-proc-boot-id-v1"}
            and all(
                str(UUID(w["session_uuid"])) == w["session_uuid"]
                and UUID(w["session_uuid"]).int
                and re.fullmatch("[a-f0-9]{64}", w["legacy_boot_sha256"])
                for w in (old, current)
            )
            and old["session_uuid"] != current["session_uuid"]
        )
    except (TypeError, KeyError, ValueError, AttributeError):
        return False


def reference(ref):
    if (
        type(ref) is not dict
        or set(ref) != {"path", "bytes", "sha256"}
        or type(ref["bytes"]) is not int
        or not 0 < ref["bytes"] <= 16 << 20
    ):
        fail("evidence_reference")
    p = Path(ref["path"])
    if not p.is_absolute():
        fail("evidence_reference")
    parent = p.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.getuid() or stat.S_IMODE(parent.st_mode) != 0o700:
        fail("evidence_directory")
    from .preparation_storage80 import owned_fd

    with owned_fd(os.open(p, os.O_RDONLY | os.O_NOFOLLOW)) as fd:
        st = os.fstat(fd)
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_uid != os.getuid()
            or st.st_nlink != 1
            or stat.S_IMODE(st.st_mode) != 0o600
            or st.st_size != ref["bytes"]
        ):
            fail("evidence_file")
        raw = b""
        while len(raw) <= ref["bytes"]:
            b = os.read(fd, min(65536, ref["bytes"] + 1 - len(raw)))
            if not b:
                break
            raw += b
        if len(raw) != ref["bytes"] or hashlib.sha256(raw).hexdigest() != ref["sha256"]:
            fail("evidence_digest")
        return json.loads(raw)


def operators(d, c, refs):
    if not isinstance(refs, list) or not 1 <= len(refs) <= 16:
        fail("operator_evidence")
    proofs = []
    for ref in refs:
        if set(ref) != {"wait", "closed"}:
            fail("operator_evidence")
        wait = reference(ref["wait"])
        closed = reference(ref["closed"])
        a = closed.get("authority", {})
        owner = json.loads(a["owner"]) if isinstance(a.get("owner"), str) else a.get("owner", {})
        argv = shlex.split(owner.get("command", ""))
        if (
            a.get("authority_id") != d.host.authority_id
            or a.get("active") != 0
            or a.get("home") != str(d.backend.rights.store.home)
            or wait.get("positive_wait") is not True
            or type(wait.get("exit")) is not int
            or wait.get("pid") != owner.get("pid")
            or not argv
            or len(argv) != len(wait.get("command", []))
            or argv[1:] != wait["command"][1:]
        ):
            fail("operator_wait_foreign")
        proofs.append(dict(controller=owner, references=ref))
    controllers = []
    keys = set(d.binding["keys"].values())
    prefix = "prep73:" + d.plan["generation"] + ":"
    for table in ("allocations", "file_io"):
        for row in c.execute("SELECT key,controller FROM " + table):
            if row["key"] in keys or row["key"].startswith(prefix):
                owner = json.loads(row["controller"])
                current = json.loads(c.execute("SELECT owner FROM authority WHERE id=1").fetchone()[0])
                # Current metadata-only operator is fenced by the held Host gate.
                if all(owner.get(k) == current.get(k) for k in ("pid", "start", "boot")):
                    continue
                match = [
                    p for p in proofs if all(owner.get(k) == p["controller"].get(k) for k in ("pid", "start", "boot"))
                ]
                if len(match) != 1:
                    fail("operator_end_unproven")
                if "argv" in owner:
                    if owner["argv"] != shlex.split(match[0]["controller"]["command"]):
                        fail("operator_argv_foreign")
                elif owner.get("command") != match[0]["controller"]["command"]:
                    fail("operator_argv_foreign")
                controllers.append(dict(table=table, key=row["key"], controller=owner, proof_digest=digest(match[0])))
    return dict(
        proofs=proofs,
        controllers=controllers,
        gate="Host.start_fence holds through permission-GO; prior epochs cannot reenter",
        current_epoch=d.host.epoch,
    )


def locality(d, c, rows):
    from .preparation_bridge73 import checked_file
    from .preparation_staging73 import lima_template
    import yaml

    p = Path(d.identity["prefix"])
    pins = {}
    for name in ("lima.yaml", "recipe.json", "guest_prepare73.py", "guest_control73.py"):
        pin = d.plan["inputs"][name]
        checked_file(p, "inputs/" + name, pin, deadline=getattr(d, "_recovery80_deadline", None))
        pins[name] = pin
    template = yaml.safe_load((p / "inputs/lima.yaml").read_text())
    if template != lima_template(d.plan):
        fail("locality_Lima_config")
    recipe = json.loads((p / "inputs/recipe.json").read_text())
    if not (
        recipe.get("no_online_resolver") is True
        and recipe.get("maintainer_scripts") is False
        and recipe.get("service_autostart") is False
    ):
        fail("locality_recipe")
    stage = rows.get("stage_inputs", {}).get("receipt", {})
    config = stage.get("config")
    if not config:
        fail("locality_rendered_config_missing")
    checked_file(p, "lima-rendered.yaml", config, deadline=getattr(d, "_recovery80_deadline", None))
    rendered = dict(template)
    rendered["images"] = [dict(template["images"][0], location=str(p / "artifacts/ubuntu.img"))]
    if yaml.safe_load((p / "lima-rendered.yaml").read_text()) != rendered:
        fail("locality_rendered_config")
    d.backend.verify_lima(d, rows=rows, deadline=getattr(d, "_recovery80_deadline", None))
    # Match the full closed historical compiler output, including all SSH
    # options and remote code. A localhost token alone is not a locality proof.
    from .preparation_bridge73 import control_root
    from .preparation_staging73 import BOOTSTRAP
    import shlex

    cp = control_root(d)
    g = d.plan["generation"]
    pd = d.identity["plan_digest"]
    vm = rows.get("start_vm", {}).get("receipt", {}).get("vm", {})
    port = vm.get("sshLocalPort")
    if type(port) is not int or not 1 <= port <= 65535:
        fail("locality_VM_port")

    def ssh(remote, forward, strict):
        a = [
            "/usr/bin/ssh",
            "-F",
            "/dev/null",
            "-i",
            str(cp / "lima/_config/user"),
            "-p",
            str(port),
            "-o",
            "IdentitiesOnly=yes",
            "-o",
            "ForwardAgent=no",
            "-o",
            "GlobalKnownHostsFile=/dev/null",
            "-o",
            "UserKnownHostsFile=" + str(cp / "known_hosts"),
            "-o",
            "StrictHostKeyChecking=" + strict,
            "-o",
            "ProxyCommand=none",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=5",
            "-o",
            "ServerAliveInterval=5",
            "-o",
            "ServerAliveCountMax=2",
        ]
        if forward:
            a += [
                "-M",
                "-S",
                str(cp / "engine-control.sock"),
                "-o",
                "StreamLocalBindMask=0177",
                "-o",
                "ExitOnForwardFailure=yes",
                "-fN",
                "-L",
                str(cp / "docker.sock") + ":/run/splime73/engine.sock",
            ]
        else:
            a += ["-o", "ClearAllForwardings=yes"]
        a += ["splime73@127.0.0.1"]
        if remote:
            a += [shlex.join(remote)]
        return a

    intents = []
    for r in d._rows(c):
        if r["step"].startswith("command:") and r["state"] == "intent" and r["receipt"].get("step") in prior.CREATORS:
            a = r["receipt"]["argv"]
            s = r["receipt"]["step"]
            if s == "create_vm":
                expected = [[d.backend.ctl(d), "create", "--tty=false", "--name", g, str(p / "lima-rendered.yaml")]]
            elif s == "start_vm":
                expected = [[d.backend.ctl(d), "start", "--tty=false", g]]
            else:
                if s == "stage_guest":
                    bundle = stage["bundle"]
                    remote = [
                        "sudo",
                        "-n",
                        "/usr/bin/python3",
                        "-c",
                        BOOTSTRAP,
                        g,
                        pd,
                        bundle["sha256"],
                        str(bundle["bytes"]),
                    ]
                elif s == "forward_engine":
                    remote = []
                else:
                    remote = [
                        "sudo",
                        "-n",
                        "/usr/bin/python3",
                        "/opt/splime-inputs/"
                        + g
                        + "/inputs/guest_"
                        + ("prepare73.py" if s == "prepare_guest" else "control73.py"),
                        s,
                        g,
                        pd,
                    ]
                expected = [ssh(remote, s == "forward_engine", strict) for strict in ("yes", "accept-new")]
            if a not in expected:
                fail("locality_command")
            intents.append(dict(step=s, argv_digest=digest(a)))
    return dict(
        inputs=pins,
        rendered_config=config,
        closed_Lima_template=template,
        recipe=recipe,
        commands=intents,
        external_execution=False,
        host_autostart=False,
        scope="explicit local VZ child and transient guest services; no host service registration compiler",
    )


def checkpoint(d, c, evidence, *, resolve_only=False):
    rows, lineage = prior._context(d, c)
    key = d.binding["keys"]["process"]
    stored = c.execute("SELECT * FROM os_session_checkpoints WHERE allocation=?", (key,)).fetchone()
    if stored:
        body = json.loads(stored["body"])
        if (
            body.get("purpose") != PURPOSE
            or body.get("lineage") != lineage
            or body.get("evidence") != evidence
            or digest(body) != stored["digest"]
        ):
            fail("checkpoint_foreign")
        return dict(checkpoint_id=stored["digest"], **body)
    if resolve_only:
        fail("checkpoint_resolution_unknown")
    if type(evidence) is not dict or set(evidence) != {"STOP", "operators"}:
        fail("checkpoint_evidence")
    stop = reference(evidence["STOP"])  # JSON STOP binds unchanged historical refusal.
    creators, _ = prior._creators(d, c, rows)
    if any(b.get("result") is None and "no_GO" not in b for b in creators):
        fail("creator_result_unknown")
    controllers = operators(d, c, evidence["operators"])
    local = locality(d, c, rows)
    if "cleanup" not in rows:
        prior._event(d, c, "cleanup", "intent", dict(plan=d.plan))
    witness = session_witness()
    if not changed(witness, dict(witness, session_uuid=str(UUID(int=(UUID(witness["session_uuid"]).int ^ 1) or 2)))):
        fail("current_witness_invalid")
    body = dict(
        schema_version=1,
        purpose=PURPOSE,
        lineage=lineage,
        evidence=evidence,
        historical_STOP_digest=digest(stop),
        creators=creators,
        operators=controllers,
        locality=local,
        os_session=witness,
        task_success=False,
        no_start_proven=False,
        replay_permitted=False,
    )
    cp = digest(body)
    c.execute("INSERT INTO os_session_checkpoints VALUES(?,?,?)", (key, cp, json.dumps(body)))
    prior._event(
        d,
        c,
        "cut80_launch_frozen",
        "observed",
        dict(checkpoint_id=cp, creator_digest=digest(creators), lineage=lineage),
    )
    return dict(checkpoint_id=cp, **body)


def _stored(d, c, checkpoint_id):
    rows, lineage = prior._context(d, c)
    key = d.binding["keys"]["process"]
    r = c.execute(
        "SELECT * FROM os_session_checkpoints WHERE allocation=? AND digest=?", (key, checkpoint_id)
    ).fetchone()
    if not r:
        fail("checkpoint_missing")
    cp = json.loads(r["body"])
    creators, _ = prior._creators(d, c, rows)
    if (
        cp.get("purpose") != PURPOSE
        or cp.get("lineage") != lineage
        or cp.get("creators") != creators
        or digest(cp) != checkpoint_id
        or rows.get("cut80_launch_frozen", {}).get("receipt", {}).get("checkpoint_id") != checkpoint_id
    ):
        fail("checkpoint_changed")
    return rows, lineage, key, cp


def recover(d, c, checkpoint_id, *, resolve_only=False):
    rows, lineage, key, cp = _stored(d, c, checkpoint_id)
    old = verified_end(d, c)
    if old:
        if old["checkpoint_id"] != checkpoint_id:
            fail("end_foreign")
        return old
    if resolve_only:
        fail("end_resolution_unknown")
    current = session_witness()
    if not changed(cp["os_session"], current):
        fail("current_session_not_ended")
    proof = dict(
        kind=PURPOSE,
        checkpoint_id=checkpoint_id,
        lineage=lineage,
        creator_digest=digest(cp["creators"]),
        previous_os_session=cp["os_session"],
        current_os_session=current,
        task_success=False,
        no_start_proven=False,
        replay_permitted=False,
        helper_end=True,
    )
    c.execute("INSERT INTO physical_reconciliations VALUES(?,?)", (key, json.dumps(proof)))
    prior._event(d, c, "process_end79", "observed", proof)
    c.execute(
        "UPDATE allocations SET state='released',uncertainty=NULL,reason='preparation80_current_session_ended' WHERE key=?",
        (key,),
    )
    return proof


def verified_end(d, c):
    rows, lineage = prior._context(d, c)
    key = d.binding["keys"]["process"]
    r = c.execute("SELECT body FROM physical_reconciliations WHERE allocation=?", (key,)).fetchone()
    if not r:
        return None
    proof = json.loads(r[0])
    if proof.get("kind") != PURPOSE:
        return None
    _, _, _, cp = _stored(d, c, proof.get("checkpoint_id"))
    if (
        proof.get("lineage") != lineage
        or proof.get("creator_digest") != digest(cp["creators"])
        or proof.get("previous_os_session") != cp["os_session"]
        or not changed(proof.get("previous_os_session"), proof.get("current_os_session"))
        or rows.get("process_end79", {}).get("receipt") != proof
        or c.execute("SELECT state FROM allocations WHERE key=?", (key,)).fetchone()[0] != "released"
    ):
        fail("end_foreign")
    return proof


def verify_change(d, checkpoint_id):
    with d.host.transaction() as c:
        if verified_end(d, c):
            return
        _, _, _, cp = _stored(d, c, checkpoint_id)
        if not changed(cp["os_session"], session_witness()):
            fail("current_session_not_ended")

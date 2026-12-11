"""Borrowed controlled preparation fixture only; no old tests rerun, no VM/model/Core. Source provenance is saved in run/TEST_FIXTURE_ORIGINS95.json."""

import base64
import copy
import hashlib
import json
import time


from pathlib import Path


import pytest


from tests.personal.test_qualification_attempts12 import setup


from spl.personal import new_id, digest


from spl.personal.validation import canonical


from spl.personal.preparation_bridge73 import PreparationRuntime, NativeCommands


from spl.personal.preparation_service73 import PreparationSession


from spl.personal.preparation_contract73 import STEPS, PLATFORM74


from spl.personal.solution_bundle85 import package


from spl.personal.solution_runtime85 import SolutionEnvironment, SolutionRuntime, SolutionAdapter


from spl.personal.qualification_profile82 import profile as engine_profile, COUNTERS


from spl.personal.sandbox_adapter12 import BackendError


def pin(raw):
    return dict(bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())


def hierarchy(name, cap, ino, memory):
    root = "/sys/fs/cgroup"
    base = root + "/system.slice"

    def row(path, cap, ino, memory):
        return dict(
            path=path,
            identity=dict(dev=31, ino=ino),
            counters={
                "pids.max": str(cap),
                "pids.current": "0",
                "pids.events": "max 0",
                "memory.max": str(memory),
                "memory.current": "0",
                "memory.events": "max 0",
                "memory.swap.max": "0",
                "cpu.max": "200000 100000",
                "cpu.stat": "usage_usec 0",
            },
        )

    return [
        row(base + "/" + name, cap, ino, memory),
        row(base, "max", 2, "max"),
        dict(
            path=root,
            identity=dict(dev=31, ino=1),
            counters={k: dict(scope="CGROUP_V2_ROOT_NO_CONTROLLER_KNOB") for k in COUNTERS},
        ),
    ]


@pytest.fixture
def prepared_session85(setup, tmp_path, monkeypatch):
    s, wire, doc, suite, req, p, old = setup
    yield from build_session85(s, wire, doc, suite, p, old, tmp_path, monkeypatch)


def build_session85(s, wire, doc, suite, p, old, tmp_path, monkeypatch, *, registered=None, home_pins=None):
    if s.engine:
        s.engine.close()
        s.engine = None
    s.qualification_attempts.close()
    if old:
        old.infrastructure_end(s.host, process_end=True, storage_removed=True)
    policy = s.host.policy()
    s.host.mutate(
        "policy",
        dict(
            schema_version=1,
            operation_id=new_id(),
            expected_revision=policy["revision"],
            limits=dict(policy["limits"], memory_cap_bytes=3 << 30, cpu_millicores=2200, processes=36),
        ),
    )
    g = "prep85a"
    ref = dict(id=doc["solution"]["id"], revision=doc["solution"]["revision"], digest=doc["digest"])
    registrations, blobs = registered or package([(s, ref)])
    inputs = {
        name: pin(b"OWN_OFFLINE_INPUT")
        for name in [
            "lima.yaml",
            "guest_prepare73.py",
            "guest_control73.py",
            "recipe.json",
            "daemon.json",
            "GUEST_LOCK.json",
            "requirements-linux-aarch64.lock",
            "qualification_profile82.py",
            "guest_bootstrap81.py",
            "runc.arm64.asc",
            "runc.keyring",
            "apparmor.profile",
            "seccomp.json",
            "bootstrap81.json",
        ]
    }
    inputs.update({name: pin(raw) for name, raw in blobs.items()})
    inputs["engine_profile82.json"] = pin(canonical(engine_profile(g)))
    artifacts = {
        n: pin(b"OWN_TINY_ARTIFACT")
        for n in [
            "lima.tar.gz",
            "ubuntu.img",
            "python.tar.gz",
            "docker-ce.deb",
            "docker-ce-cli.deb",
            "sdk.whl",
            "containerd.tar.gz",
            "runc.arm64",
        ]
    }
    limits = dict(
        memory_bytes=2560 << 20, cpu_millicores=2000, processes=32, disk_bytes=24 << 30, control_bytes=256 << 20
    )
    prepprofile = dict(
        generation=g,
        platform=PLATFORM74,
        limits=dict(
            overhead_bytes=limits["memory_bytes"],
            overhead_cpu_millicores=2000,
            overhead_processes=32,
            overhead_disk_bytes=24 << 30,
        ),
    )
    plan = dict(
        schema_version=3,
        id="own-review85",
        owner_id=s.store.owner_id,
        installation_id=s.store.installation_id,
        authority_id=s.host.authority_id,
        prefix="task-owned/environment73",
        generation=g,
        profile_digest=digest(prepprofile),
        inputs=inputs,
        steps=list(STEPS),
        limits=limits,
        platform=PLATFORM74,
        artifacts=artifacts,
        predecessor_plan=None,
        command_cap_ms=60000,
        max_actions=32,
    )
    pd = digest(plan)
    from spl.daemon import solution_scope85 as scope

    grant = dict(
        id=new_id(),
        authority_id=s.host.authority_id,
        grant_digest="1" * 64,
        implementation_digest="2" * 64,
        source="OWN_FACTORY_PHYSICAL_FIXTURE_NOT_ACTUAL",
        homes=home_pins
        or {
            str(s.store.home): dict(
                installation_id=s.store.installation_id,
                owner_id=s.store.owner_id,
                project_id=s.store.project_id,
                baseline_tasks=[],
            )
        },
        preparation_plans=[pd],
        limits=copy.deepcopy(scope.LIMITS),
        expires_at=time.time() + 600,
    )
    scope.enrol(s.host, grant)
    scope.bind_store(s.host, s.store)
    core = next(x["id"] for x in s.registry.plans() if x["label"] == "personal08_data")
    did = new_id()
    key = new_id()
    payload = dict(kind="freeform", text="Trusted environment preparation73:" + pd, input_refs=[])
    context = dict(
        revision=1,
        route="deterministic_core",
        object_version_ids=[core],
        solution_ref=None,
        model_pin=None,
        tool_digests=[],
        validator_digests=[],
    )
    snap = dict(
        draft_id=did,
        draft_revision=1,
        payload=payload,
        context=context,
        budget_limits=dict(max_actions=32, max_tokens=1, max_active_ms=1920000, wall_seconds=3600),
        scope=dict(input_refs=[], tool_digests=[], effects="read_selected_write_task", output_policy="new_task_owned"),
        authorization_template_ref=None,
    )
    snap["summary_digest"] = digest(snap)
    s.store.save_draft(
        dict(
            id=did,
            installation_id=s.store.installation_id,
            project_id=s.store.project_id,
            owner_id=s.store.owner_id,
            revision=1,
            payload=payload,
            lineage=None,
            launch_summary_digest=snap["summary_digest"],
        ),
        expected_revision=0,
    )
    s.store.record_intent(s.store.owner_id, "admit", key, digest(snap), draft_id=did, draft_revision=1)
    s.store.register_operation(s.store.owner_id, "admit", key, snap)
    out = s.admit(key, digest(snap))
    tid = out["task"]["id"]
    with s.store.transaction() as c:
        gid = c.execute("SELECT id FROM grants WHERE task_id=?", (tid,)).fetchone()[0]
    prefix = s.store.home / "tasks" / tid / "environment73"
    prefix.mkdir(mode=0o700, parents=True)
    (prefix / "plan.json").write_bytes(canonical(plan))
    (prefix / "plan.json").chmod(0o600)
    PreparationRuntime(plan).bind(s.host)
    control = tmp_path / "own-control"
    (control / "lima/_config").mkdir(mode=0o700, parents=True)
    (control / "lima/_config/user").write_text("OWN_TEST_KEY_NOT_REAL")
    (control / "lima/_config/user").chmod(0o600)
    from spl.personal import preparation_bridge73 as bridge

    monkeypatch.setattr(bridge, "control_root", lambda d: control)
    session = PreparationSession(s, tid, gid, plan, pd, operation="observe")
    assert type(session.commands) is NativeCommands and session.commands.controlled is False
    d = session.driver
    from spl.personal import preparation_accounting74 as accounting

    accounting.begin(d, "OWN_SYNTHETIC_SETUP", "materialize_image")
    accounting.settle(d, "OWN_SYNTHETIC_SETUP", classification="no_go")

    def append(step, state, receipt):
        with s.host.transaction() as c:
            d._append(c, d._rows(c), step, state, receipt)

    append("start_vm", "observed", dict(physical=True, vm=dict(sshLocalPort=60222)))
    append("materialize_image", "observed", dict(OWN_PHYSICAL_PRODUCER="SYNTHETIC_NO_VM"))
    p = copy.deepcopy(p)
    p.update(preparation_digest=pd, dependency_digests=[], manifest_digest=doc["digest"], generation=new_id())
    p["image"] = "sha256:" + "a" * 64
    p["image_labels"] = {"splime.preparation74": pd, "splime.generation": g, "splime.rootfs_manifest": "b" * 64}
    p["limits"].update(
        memory_bytes=256 << 20,
        cpu_millicores=500,
        pids=16,
        tmp_bytes=16 << 20,
        deadline_ms=30000,
        overhead_bytes=2560 << 20,
        overhead_disk_bytes=24 << 30,
        overhead_cpu_millicores=2000,
        overhead_processes=32,
    )
    imagecfg = dict(
        Env=[],
        Labels=p["image_labels"],
        Entrypoint=["python3", "-I", "-B", "-m", "spl.personal.qualification_guest12"],
        Volumes=None,
        Healthcheck=None,
    )
    p["local_image"] = dict(
        kind="local_image_id",
        image_id=p["image"],
        daemon_id=p["daemon_id"],
        generation=p["generation"],
        preparation_generation=g,
        preparation_digest=pd,
        rootfs_manifest_sha256="b" * 64,
        config_digest=digest(imagecfg),
    )
    eh = hierarchy("splime73-" + g + ".service", 64, 3, 1536 << 20)
    ch = hierarchy("splime-qualification12.slice", 16, 4, 256 << 20)
    wh = hierarchy("splime-watchdog81-" + g + ".service", 8, 5, 64 << 20)
    gc = dict(
        generation=g,
        scope="SOLUTION_RUNTIME85",
        plan_digest=pd,
        image=p["image"],
        daemon_id=p["daemon_id"],
        profile_generation=p["generation"],
        source_sha256=inputs["guest_bootstrap81.py"]["sha256"],
        boot_id="OWN_SYNTHETIC_GUEST_BOOT",
        solutions85=registrations,
        solutions85_digest=digest(registrations),
        engine_profile82=engine_profile(g),
        runtime_hierarchy82=dict(Engine=eh, candidate=ch, watchdog=wh),
        engine_cgroup_identity=eh[0]["identity"],
        cgroup_identity=ch[0]["identity"],
        watchdog_cgroup_identity82=wh[0]["identity"],
    )
    guest = dict(config=gc, scope="SOLUTION_RUNTIME85", ready=False)
    argv = d.backend.ssh(
        d,
        ["sudo", "-n", "/usr/bin/python3", "/opt/splime-inputs/" + g + "/inputs/guest_bootstrap81.py", "setup", g, pd],
    )
    raw = canonical(guest)
    result = dict(
        step="bootstrap85_setup",
        primary=None,
        exit_code=0,
        process_waited=True,
        pipes_closed=True,
        argv=argv,
        identity=copy.deepcopy(d.identity),
        task_id=tid,
        grant_id=gid,
        output=dict(
            capture_complete=True,
            truncated=False,
            stdout=dict(
                text=raw.decode(),
                base64=base64.b64encode(raw).decode(),
                retained_bytes=len(raw),
                retained_sha256=hashlib.sha256(raw).hexdigest(),
            ),
        ),
    )
    try:
        yield dict(
            s=s,
            wire=wire,
            session=session,
            profile=p,
            guest=guest,
            result=result,
            append=append,
            ref=ref,
            scope=grant,
            suite=suite,
        )
    finally:
        session.close()


def physical_wire85(x, runtime):
    """Replace ONLY Engine/WD transports; all guard/policy/Host methods stay real."""
    wire = x["wire"]
    wire.profile = runtime.profile
    gc = x["guest"]["config"]
    old_request = wire.request

    def request(method, path, body, limit):
        if "/images/" in path:
            cfg = dict(
                Env=[],
                Labels=runtime.profile["image_labels"],
                Entrypoint=["python3", "-I", "-B", "-m", "spl.personal.qualification_guest12"],
                Volumes=None,
                Healthcheck=None,
            )
            return 200, canonical(dict(Id=runtime.profile["image"], Config=cfg))
        status, raw = old_request(method, path, body, limit)
        if path.endswith("/json") and "/containers/" in path and status == 200:
            value = json.loads(raw)
            value["Config"]["Labels"] = {**runtime.profile["image_labels"], **value["Config"]["Labels"]}
            raw = canonical(value)
        return status, raw

    wire.request = request

    class Watch:
        def __init__(self):
            self.calls = []

        def call(self, op, bind, cid):
            self.calls.append(op)
            if op == "go":
                wire.status = "running"
            if op == "stop":
                wire.status = "exited"
            out = dict(
                armed=True,
                start_count=0 if op == "arm" else 1,
                launch_closed=False,
                go_returned=True,
                scope="SOLUTION_RUNTIME85",
                ready=False,
                binding=bind,
                container_id=cid,
                watchdog_identity=dict(
                    config_digest=digest(gc),
                    source_sha256=gc["source_sha256"],
                    daemon_id=gc["daemon_id"],
                    boot_id=gc["boot_id"],
                    cgroup_identity=gc["cgroup_identity"],
                ),
            )
            if wire.status == "exited":
                out["end_proof"] = dict(
                    kind="guest_cgroup_namespace_authority81",
                    boot_id=gc["boot_id"],
                    watchdog_source=gc["source_sha256"],
                    binding=bind,
                    container_id=cid,
                    daemon_id=runtime.profile["daemon_id"],
                    cgroup_identity=gc["cgroup_identity"],
                    populated=0,
                    procs=[],
                    start_count=1,
                    engine_profile82=gc["engine_profile82"],
                )
            return out

    wd = Watch()
    runtime.adapter.transport = wire
    runtime.adapter.watchdog = wd
    return wire, wd

"""Isolated tests only: SYNTHETIC catalog/capacity and controlled HTTP process, NO model."""

from pathlib import Path
import hashlib
import json
import sys
import time
from spl.personal import new_id
from spl.personal.local_service import LocalService
from spl.personal.inference_adapter import BUILD, COMMIT
from spl.personal.model_catalog import bundle_digest
from spl.personal.model_transport import FixtureTransport
from spl.personal.validation import canonical, digest, utc_now
from .capacity40 import synthetic_only

R = Path(__file__).resolve().parent


class Driver:
    def __init__(self, mode):
        self.mode = mode
        mode.write_text("normal")

    def command(self, port, nonce, directory):
        return [sys.executable, str(R / "task08_server.py"), str(port), nonce, str(self.mode)]


def service(home, ids, *, monkeypatch):
    synthetic_only(monkeypatch)
    data = json.loads((R / "catalog06.json").read_text())
    t = data["entries"][0]["technical"]
    t["runtime"].update(build=BUILD, source_revision=COMMIT)
    t["resource_estimate"] = {
        "resident_bytes": 64 << 20,
        "scratch_bytes": 16 << 20,
        "loading_bytes": 16 << 20,
        "kv_bytes_per_context_token": 32,
        "method": "SYNTHETIC controlled process only",
        "evidence_refs": ["fixture08.py"],
        "checked_at": "2026-11-01T00:00:00Z",
    }
    payloads = {
        k: (k + "-synthetic-declarative").encode() for k in ["weights", "tokenizer", "template", "runtime_binary"]
    }
    for f in t["files"]:
        raw = payloads[f["roles"][0]]
        f.update(
            sha256=hashlib.sha256(raw).hexdigest(), bytes=len(raw), sources=["http://127.0.0.1:18888/" + f["roles"][0]]
        )
    t["bundle_sha256"] = bundle_digest(t["files"])
    t["identity"].update(
        artifact_sha256=t["bundle_sha256"],
        runtime_digest=hashlib.sha256(payloads["runtime_binary"]).hexdigest(),
        tokenizer_digest=hashlib.sha256(payloads["tokenizer"]).hexdigest(),
        template_digest=hashlib.sha256(payloads["template"]).hexdigest(),
    )
    t["runtime"]["binary_sha256"] = t["identity"]["runtime_digest"]
    data["digest"] = digest({k: v for k, v in data.items() if k != "digest"})
    s = LocalService(
        home,
        ids,
        reserve_bytes=0,
        model_fixture={
            "snapshot": canonical(data),
            "transport": FixtureTransport("http://127.0.0.1:18888"),
            "budget_bytes": 4 << 20,
        },
        inference_test_driver=Driver(home.parent / "controlled-mode"),
    )
    if not s.native_selected():
        s.select_execution_profile(
            dict(
                schema_version=1,
                operation_id=new_id(),
                expected_revision=s.host.execution_profile()["revision"],
                mode="native_admission_monitoring",
                decision_ref="Synthetic controlled runtime integration",
            )
        )
    for f in t["files"]:
        (s.models.files.root / "bytes" / f["sha256"]).write_bytes(payloads[f["roles"][0]])
    s.models.files.publish_bundle(t, lambda _: None)
    with s.store.transaction() as c:
        if c.execute("SELECT 1 FROM model_installations WHERE bundle=?", (t["bundle_sha256"],)).fetchone() is None:
            c.execute(
                "INSERT INTO model_installations VALUES(?,?,?,?,?,?,?,?)",
                (
                    new_id(),
                    t["bundle_sha256"],
                    data["entries"][0]["id"],
                    1,
                    json.dumps(data["entries"][0]),
                    json.dumps(t),
                    "verified",
                    utc_now(),
                ),
            )
    # Only the evidence boundary is controlled. The real router still checks the
    # installed bundle, exact tuple, policy, caps, capabilities and manual choice.
    # The production predicate continues to reject this explicitly synthetic row.
    # Frozen fixture bytes belong only to the router's evidence provider. They do
    # not enter runtime07_evidence or suppress the real child-process self-test.
    evidence_raw = canonical(
        dict(
            tuple=s.inference._tuple(data["entries"][0]),
            self_test="CONTROLLED_PROCESS_PASS",
            physical_end="owned_tree_ended",
            synthetic=True,
        )
    )

    def evidence():
        return json.loads(evidence_raw)

    s.inference.applicable_qualifications = lambda: [evidence()]
    s.context.router._runtime_evidence = lambda conn: [evidence()]

    def controlled_qualification(exact, rows):
        return exact == evidence()["tuple"] and any(row == evidence() for row in rows)

    assert not s.context.router._runtime_qualified(evidence()["tuple"], [evidence()])
    s.context.router._runtime_qualified = controlled_qualification
    # Explicit manual selection needs no quality claim from the synthetic model.
    for role in ("assistant", "tool"):
        policies = s.context.policies
        prior = policies.active(role=role)
        settings = prior["context09"]
        saved = policies.save(
            dict(
                operation_id=new_id(),
                scope="installation",
                expected_revision=prior["revision"],
                template=prior["template"],
                variables=settings["variables"],
                methods=settings["methods"],
                model_selection=dict(choice="manual", reference=dict(id=data["entries"][0]["id"], revision=1)),
                sources=settings["sources"],
                preset=settings["preset"],
                role=role,
            )
        )["policy"]
        reference = dict(id=saved["id"], revision=saved["revision"])
        preview = policies.preview(dict(reference=reference, expected_active_revision=prior["revision"]))
        policies.activate(
            dict(
                operation_id=new_id(),
                reference=reference,
                expected_active_revision=prior["revision"],
                preview_digest=preview["preview_digest"],
            )
        )
    return s

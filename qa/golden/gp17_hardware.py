#!/usr/bin/env python3
"""Real host readings and public SDK/CLI agree with the Personal profile."""

import json
import subprocess
import sys
import gzip
import os
from pathlib import Path
import psutil
from support import Personal, main


def validate_fit(m):
    """Assert resource facts, then their presentation; a budget is not hardware."""
    fit = m["fit"]
    capacity = fit["capacity"]["status"]
    available = fit["availability"]["status"]
    required = fit["terms"]["resident_bytes"]
    memory = fit.get("memory_assessment")
    constraints = []
    assert type(required) is int and required >= 0, m["id"]
    assert type(fit["capacity"]["bytes"]) is int and fit["capacity"]["bytes"] >= 0, m["id"]
    docker = fit["estimate_placement"] == "docker"
    if docker and capacity == "Not assessed: Docker is unavailable":
        assert fit["status"] == "Unknown" and fit["capacity"]["bytes"] == 0, m["id"]
        assert available == "Waiting for Docker" and fit["availability"]["hint"], m["id"]
        return {"blocking_constraints": ["runtime_unavailable"]}
    if docker and capacity == "Won't fit in this Docker VM":
        assert required > fit["capacity"]["bytes"] and fit["capacity"]["bytes"] <= fit["memory_class_bytes"], m["id"]
        assert fit["status"] == "Won't fit" and available.startswith("Needs ") and fit["availability"]["hint"], m["id"]
        return {"blocking_constraints": ["docker_allocation"]}
    if memory:
        demand = memory["memory_bytes"]
        limits = memory["limits"]
        hard = memory["hard_exceeded"]
        assert type(demand) is int and demand >= 0 and isinstance(hard, list), m["id"]
        assert all(type(v) is int and v >= 0 for v in limits.values()), m["id"]
        # The public assessment exposes each actual constraint separately.
        # Confirm both directions; accepting a new label alone is insufficient.
        expected = {key for key, value in limits.items() if key != "sustainably available memory" and demand > value}
        assert set(hard) == expected and len(hard) == len(expected), m["id"]
        assert memory["physical_memory_bytes"] > 0, m["id"]
        if "Personal memory limit" in hard:
            constraints.append("configured_budget")
        if "physical memory after the OS reserve" in hard:
            constraints.append("hardware_capacity")
        if "Docker VM memory" in hard:
            constraints.append("docker_allocation")
        if memory["blocked"]:
            assert fit["status"] == "Won't fit" and available == memory["message"] and memory["actions"], m["id"]
            assert fit["capacity"]["bytes"] == min(limits.values()), m["id"]
            if "Personal memory limit" in hard:
                assert capacity == "Exceeds configured memory budget" and demand > limits["Personal memory limit"], m[
                    "id"
                ]
            elif hard:
                assert capacity == "Won't fit on this computer", m["id"]
            else:
                assert memory["risk_required"] and not memory["risk_accepted"], m["id"]
                assert demand > limits["sustainably available memory"] and capacity == "Needs memory pressure review", (
                    m["id"]
                )
                constraints.append("temporary_pressure")
            return {"blocking_constraints": constraints}
        assert not hard and (demand <= limits["sustainably available memory"] or memory["risk_accepted"]), m["id"]
    if docker:
        assert (
            capacity == "Fits in this Docker VM" and required <= fit["capacity"]["bytes"] <= fit["memory_class_bytes"]
        ), m["id"]
        assert available == ("Enough Docker memory now" if fit["status"] == "Fits" else "Waiting for Docker memory"), m[
            "id"
        ]
        assert fit["status"] in {"Fits", "Tight"}, m["id"]
    else:
        assert fit["estimate_placement"] == "host" and fit["status"] in {"Fits", "Tight", "Won't fit"}, m["id"]
        assert capacity in {"Won't fit on this computer", "Fits on this computer"}, m["id"]
        assert available in {"Not enough free memory now", "Enough free memory now"}, m["id"]
    return {"blocking_constraints": constraints}


def check():
    from spl import SPLClient

    with Personal() as app:
        h = app.request("/local-ai/hardware")
        assert h["memory"]["total_bytes"] == psutil.virtual_memory().total
        assert 0 < h["memory"]["available_bytes"] <= h["memory"]["total_bytes"]
        assert h["cpu"]["logical"] == psutil.cpu_count()
        if h["cpu"]["tiers_known"]:
            assert h["cpu"]["performance"] > 0 and h["cpu"]["efficiency"] >= 0
        else:
            assert h["cpu"]["performance"] is None and h["cpu"]["efficiency"] is None
            assert h["cpu"]["recommended_model_threads"] > 0
        assert h["disk"]["free_bytes"] > 0
        cli = json.loads(subprocess.check_output([sys.executable, "-m", "spl.cli", "hardware"], text=True))
        assert cli["memory"]["total_bytes"] == h["memory"]["total_bytes"]
        assert SPLClient.hardware()["cpu"]["logical"] == h["cpu"]["logical"]
        models = app.request("/local-ai/catalog")
        assert len(models["profiles"]) >= 20
        output = Path(
            os.environ.get("SPL_GOLDEN_EVIDENCE", Path(__file__).resolve().parents[3] / "qa/evidence/runtime-r1")
        )
        output.mkdir(parents=True, exist_ok=True)
        # Write the complete typed wire response before any profile assertion;
        # terminal summaries never substitute for this diagnostic evidence.
        with gzip.open(output / "gp17-fit.json.gz", "wt") as stream:
            json.dump(
                {
                    "schema": "spl.gp17.fit_evidence.v1",
                    "profiles": [
                        {"profile_id": m["id"], "bytes": m["bytes"], "fit": m["fit"]} for m in models["profiles"]
                    ],
                },
                stream,
                allow_nan=False,
            )
        for m in models["profiles"]:
            validate_fit(m)
            assert m["fit"]["reason"] and m["fit"]["terms"]["weights_bytes"] == m["bytes"]
            qualification = m.get("qualification")
            if qualification and not qualification["stale"]:
                assert (
                    qualification["shared_on_computer"]
                    and qualification["state"] == "succeeded"
                    and qualification["end_confirmed"]
                ), qualification
                assert qualification["status"] in {"Runs well", "Runs slowly"}, qualification
                assert m["fit"]["speed"] == qualification["status"] + " on this computer", m
            else:
                assert m["fit"]["speed"] == "Not measured on this computer", m

    from cluster_support import Services, http

    with Services() as cluster:
        cluster.central()
        identity = http(cluster.server + "/version")
        assert (
            identity["declared"]["schema_target"]
            == identity["database_schema"]["target"]
            == identity["database_schema"]["current"]
        ), identity
        cluster.connected("hardware-worker")
        machine = http(cluster.server + "/machines/hardware-worker", cluster.token)
        assert machine["capabilities"]["spl.hardware.v1"]["memory"]["total_bytes"] == psutil.virtual_memory().total


if __name__ == "__main__":
    main(17, check)

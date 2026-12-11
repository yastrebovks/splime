"""Frozen reference evaluation: real product API, no response fixtures or retuning."""

import json
import sys
import time
import hashlib
import os
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import Personal, operation, wait
from model_support import prepare
from agent_support import tool, finish, run

ROOT = Path(__file__).resolve().parent / "fixtures/agents"
OUTPUT = Path(os.environ.get("SPL_GOLDEN_EVIDENCE", Path(__file__).resolve().parents[3] / "qa/evidence/round-c"))
OUTPUT.mkdir(parents=True, exist_ok=True)
TASKS = json.loads((ROOT / "reference-tasks.json").read_text())["cases"]
INSTRUCTIONS = {
    "analyst": "You are an analyst. Always use table_totals for calculations on the supplied rows. Explain its exact per-region result. Never invent numbers.",
    "calculator": "You are a calculator. Always use add then multiply for each task, using the actual intermediate result as the next input. Make at least two Function calls. Answer with the final number.",
    "document_lookup": "You answer from the approved corpus only. Always use lookup_documents. Report the relevant fact and cite the returned source filename. Copy currency as EUR. Never invent a source.",
    "failing_tool_recovery": "Use read_sample_data exactly once. If it fails, say the sample data is unavailable and stop. Do not retry the effect or invent a result.",
    "delegated_analyst": "You MUST call analyst_delegate to do the calculation. Report the child result accurately. Do not calculate yourself.",
}


def publish(app, name, profile, tools, delegates=[]):
    d = {
        "name": name,
        "instructions": INSTRUCTIONS[name],
        "model_profile": profile,
        "tools": tools,
        "delegates": delegates,
        "repair_attempts": 1,
        "budgets": {"steps": 12, "tokens": 24576, "seconds": 180, "tool_calls": 8, "depth": 2, "fanout": 2},
    }
    a = app.request("/agents", {"operation_id": operation(), "agent_id": None, "definition": d})
    return app.request(
        "/agents/" + a["id"] + "/approve", {"operation_id": operation(), "definition_digest": a["definition_digest"]}
    )


def evaluate(profiles):
    results = []
    with Personal() as app:
        app.setup()
        # Prepare the approved embedding through the same consent/hash flow.
        prepare(app, "qwen3-embedding-0.6b")
        corpus = []
        for f in sorted(ROOT.glob("*.md")):
            corpus.append({"source": f.name, "text": f.read_text()})
        vectors = app.request(
            "/local-ai/embeddings", {"profile_id": "qwen3-embedding-0.6b", "texts": [x["text"] for x in corpus]}
        )
        print("EMBEDDING", list(vectors), flush=True)
        embeds = vectors["vectors"]
        for x, v in zip(corpus, embeds):
            x["vector"] = v
        index = app.root / "approved-corpus.json"
        index.write_text(json.dumps(corpus))
        index_hash = hashlib.sha256(index.read_bytes()).hexdigest()
        embed_helper = (
            "from spl.personal.local_python.mcp import PersonalClient;import json,sys;c=PersonalClient("
            + repr(str(app.home))
            + ');print(json.dumps(c.call("/local-ai/embeddings",{"profile_id":"qwen3-embedding-0.6b","texts":[json.load(sys.stdin)["query"]]})["vectors"][0]))'
        )
        lookup = (
            """def lookup_documents(query: str) -> list[dict]:
    import json, subprocess, hashlib
    from pathlib import Path
    raw=Path(INDEX).read_bytes()
    if hashlib.sha256(raw).hexdigest()!=INDEX_HASH:
        raise ValueError('Approved corpus changed')
    records=json.loads(raw)
    response=subprocess.run([PYTHON, '-I', '-c', HELPER],input=json.dumps({'query':query}),text=True,capture_output=True,timeout=30,check=True)
    vector=json.loads(response.stdout)
    def score(row):
        values=row['vector']
        return sum(a*b for a,b in zip(values,vector))/(sum(a*a for a in values)**.5*sum(b*b for b in vector)**.5)
    selected=sorted(records,key=score,reverse=True)[:2]
    return [{'source':x['source'],'text':x['text'],'score':score(x)} for x in selected]
""".replace("INDEX_HASH", repr(index_hash))
            .replace("INDEX", repr(str(index)))
            .replace("PYTHON", repr(sys.executable))
            .replace("HELPER", repr(embed_helper))
        )
        sources = {
            "table_totals": (
                'def table_totals(rows: list[dict]) -> dict:\n    import pandas as pd\n    frame=pd.DataFrame(rows)\n    return frame.groupby("region")["sales"].sum().to_dict()\n',
                ["pandas==2.2.3"],
            ),
            "add": ("def add(a: float, b: float) -> float:\n    return a+b\n", []),
            "multiply": ("def multiply(a: float, b: float) -> float:\n    return a*b\n", []),
            "read_sample_data": (
                'def read_sample_data() -> dict:\n    raise RuntimeError("Sample data is unavailable")\n',
                [],
            ),
            "lookup_documents": (lookup, []),
        }
        fns = {n: app.approve(app.solution(src, dependencies=deps)) for n, (src, deps) in sources.items()}
        for profile in profiles:
            app.request("/local-ai/runtime/unload", {})
            prepare(app, profile)
            resources = app.request("/resources")
            # Explicit owner policy change after selecting chat + embedding profiles.
            # Configuration repair only: frozen prompts and answer checks are unchanged.
            app.request(
                "/resource-policy",
                {
                    "schema_version": 1,
                    "operation_id": operation(),
                    "expected_revision": resources["policy"]["revision"],
                    "limits": resources["resource_presets"]["balanced"],
                },
                method="PATCH",
            )
            agents = {}
            for n, aliases in [
                ("analyst", ["table_totals"]),
                ("calculator", ["add", "multiply"]),
                ("document_lookup", ["lookup_documents"]),
                ("failing_tool_recovery", ["read_sample_data"]),
            ]:
                tools = [
                    {"name": alias, "engine": "native", "function_ref": fns[alias]["function_ref"], "approval": "auto"}
                    for alias in aliases
                ]
                agents[n] = publish(app, n, profile, tools)
            agents["delegated_analyst"] = publish(
                app,
                "delegated_analyst",
                profile,
                [],
                [{"name": "analyst_delegate", "agent_ref": agents["analyst"]["agent_ref"]}],
            )
            selected = TASKS if profile != "qwen3.5-4b" else [next(t for t in TASKS if t["agent"] == n) for n in agents]
            for i, case in enumerate(selected):
                started = time.monotonic()
                task = run(app, agents[case["agent"]], case["prompt"])
                done = wait(
                    lambda: app.request("/agents/runs/" + task["id"]),
                    lambda r: (
                        r["state"]
                        in {"succeeded", "failed", "denied", "revoked", "unknown", "interrupted", "cancelled"}
                        or r["state"].startswith("budget_")
                    ),
                    seconds=200,
                )
                descendants = [done]
                for child in done["children"]:
                    descendants.append(app.request("/agents/runs/" + child))
                calls = [e for r in descendants for e in r["trace"] if e["type"] == "tool_result"]
                answer = done["answer"]
                ok = done["state"] == "succeeded"
                if "expected_number" in case:
                    import re

                    ok = ok and bool(re.search(r"(?<![0-9])" + str(case["expected_number"]) + r"(?![0-9])", answer))
                if "answer_contains" in case:
                    ok = ok and all(str(x).lower() in answer.lower() for x in case["answer_contains"])
                if "expected" in case:
                    for k, v in case["expected"].items():
                        import re

                        ok = ok and bool(re.search(re.escape(k) + r"[^0-9]{0,40}" + str(v) + r"\b", answer, re.I))
                ok = (
                    ok
                    and len(calls) >= case.get("minimum_function_calls", 0)
                    and len(done["children"]) >= case.get("minimum_child_runs", 0)
                )
                if "exact_function_calls" in case:
                    ok = ok and len(calls) == case["exact_function_calls"]
                if "function_state" in case:
                    ok = ok and all(
                        app.request("/function-tasks/" + e["task_id"])["state"] == case["function_state"] for e in calls
                    )
                peak = max(
                    [e.get("memory_bytes") or 0 for r in descendants for e in r["trace"] if e["type"] == "model"] or [0]
                )
                result = {
                    "profile": profile,
                    "case": i,
                    "agent": case["agent"],
                    "success": bool(ok),
                    "state": done["state"],
                    "answer": answer,
                    "usage": done["usage"],
                    "elapsed_seconds": time.monotonic() - started,
                    "peak_model_rss_bytes": peak,
                    "function_calls": len(calls),
                    "children": len(done["children"]),
                    "trace": done["trace"],
                }
                results.append(result)
                (OUTPUT / "agent-measurements.json").write_text(
                    json.dumps(
                        {
                            "fixture_sha256": hashlib.sha256((ROOT / "reference-tasks.json").read_bytes()).hexdigest(),
                            "results": results,
                        },
                        indent=2,
                    )
                )
                print(json.dumps({k: v for k, v in result.items() if k != "trace"}), flush=True)
        app.request("/local-ai/runtime/unload", {})


if __name__ == "__main__":
    evaluate(sys.argv[1:] or ["qwen3.5-4b", "qwen3.6-35b-a3b", "gpt-oss-20b"])

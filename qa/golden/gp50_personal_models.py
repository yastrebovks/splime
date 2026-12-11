#!/usr/bin/env python3
"""Persistent Models controls through the Personal API (browser assertions supplement)."""

from support import Personal, main
import json
import os
import subprocess
import shutil
from pathlib import Path
from spl.personal.local_ai import estimate


def check():
    with Personal() as app:
        prefs = app.request("/experience/preferences")
        assert prefs["model_sort"] == "size_asc" and not prefs["hide_unfit"]
        baseline = dict(prefs)
        app.request("/experience/preferences", {"model_sort": "size_desc", "hide_unfit": True})
        app.stop()
        app.start()
        prefs = app.request("/experience/preferences")
        assert prefs == {**baseline, "model_sort": "size_desc", "hide_unfit": True}
        app.request("/experience/preferences", {"model_sort": "size_asc", "hide_unfit": False})
        app.stop()
        app.start()
        assert app.request("/experience/preferences") == baseline
    fixture_models()


def fixture_models():
    profile = dict(bytes=7 << 30, kv_bytes_per_token=4096, recurrent_bytes=0, quantization="Q4_K_M", layers=32)
    host = {"memory": {"total_bytes": 8 << 30, "available_bytes": 1 << 30}, "gpus": []}
    too_large = estimate(profile, host)
    host["gpus"] = [
        {
            "id": "fixture-gpu",
            "available": True,
            "backend": "Vulkan",
            "discrete": True,
            "unified_memory": False,
            "memory_bytes": 4 << 30,
            "available_memory_bytes": 64 << 20,
        }
    ]
    fits_total = estimate(profile, host)
    assert too_large["capacity"]["status"] == "Won't fit on this computer"
    assert (
        fits_total["capacity"]["status"] == "Fits on this computer"
        and fits_total["availability"]["status"] == "Not enough free memory now"
    )
    base = dict(
        profile,
        id="large",
        title="Large",
        state="not_downloaded",
        downloadable=True,
        fit=too_large,
        languages=["English"],
        license="Apache-2.0",
    )
    rows = [
        base,
        {**base, "id": "pressure", "title": "Free memory pressure", "fit": fits_total},
        {**base, "id": "import", "title": "Imported", "origin": "imported"},
        {**base, "id": "downloaded", "title": "Downloaded", "state": "ready"},
        {**base, "id": "legacy", "title": "Legacy reference", "legacy": True},
        {**base, "id": "reference", "title": "Unavailable reference", "downloadable": False},
    ]
    module = (Path(__file__).resolve().parents[2] / "src/spl/personal/console/local/native-models.js").as_uri()
    code = """const {NativeModelScreen}=await import(MODULE);
const client={call:async(p,o)=>o.body,isSessionLoss:()=>false};
const screen=new NativeModelScreen(client,{owner:()=>({}),owns:()=>true,render:()=>{}});
screen.entries=ROWS;screen.preferences={model_sort:'size_asc',hide_unfit:true};
let html=screen.page();
for(const text of ['3 models hidden','Show all','Free memory pressure','Not enough free memory now'])if(!html.includes(text))throw Error('Missing '+text);
for(const text of ['Legacy reference','Unavailable reference','>Large<','>Imported<','>Downloaded<'])if(html.includes(text))throw Error('Unexpected '+text);
await screen.action('show-all');html=screen.page();if(!html.includes('>Large<')||html.includes('3 models hidden'))throw Error('Show all failed');screen.retire();
""".replace("MODULE", json.dumps(module)).replace("ROWS", json.dumps(rows))
    node = os.environ.get("SPL_NODE") or shutil.which("node")
    if not node or not shutil.which(node):
        print("SKIP: JavaScript model-list checks need Node (SPL_NODE or PATH).")
        return
    subprocess.run([node, "--input-type=module", "-e", code], check=True, capture_output=True, text=True)


if __name__ == "__main__":
    main(50, check)

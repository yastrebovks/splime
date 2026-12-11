"""Refresh the SDK-owned Personal Console graph and authenticated integrity manifest.

Node parses ESM without linking or executing it. No frontend checkout is required.
"""

from pathlib import Path
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1] / "src/spl/personal/console"
PARSER = "import vm from 'node:vm';import fs from 'node:fs';process.stdout.write(JSON.stringify(new vm.SourceTextModule(fs.readFileSync(0,'utf8')).dependencySpecifiers));"


def collect(root, seeds, node):
    root = root.resolve()
    found = set()
    total = 0

    def visit(relative):
        nonlocal total
        path = (root / relative).resolve()
        relative = path.relative_to(root).as_posix()
        if relative in found:
            return
        raw = path.read_bytes()
        total += len(raw)
        if len(raw) > 1 << 20 or total > 8 << 20 or len(found) >= 256:
            raise ValueError("Personal Console graph exceeds finite bounds")
        found.add(relative)
        if path.suffix == ".js":
            parsed = subprocess.run(
                [node, "--no-warnings", "--experimental-vm-modules", "--input-type=module", "--eval", PARSER],
                input=raw,
                capture_output=True,
                timeout=5,
            )
            if parsed.returncode:
                raise ValueError("Invalid Personal ESM: " + relative)
            refs = json.loads(parsed.stdout)
        elif path.suffix == ".css":
            refs = re.findall(r'@import\s+(?:url\(\s*)?["\']([^"\']+)["\']', raw.decode(), re.I)
            refs += re.findall(r'url\(\s*["\']?(https?://[^)\s"\']+)', raw.decode(), re.I)
        else:
            refs = []
        for ref in refs:
            if not isinstance(ref, str) or not ref.startswith("."):
                raise ValueError("Non-relative Personal dependency")
            visit((path.parent / ref).relative_to(root))

    for seed in seeds:
        visit(seed)
    return sorted(found)


def build(root, node):
    manifest_path = root / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    graph = collect(root, manifest["files"], node)
    files = {name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in graph}
    manifest.update(
        files=files,
        build_sha256=hashlib.sha256(json.dumps(files, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
        source="SDK-owned finite Personal Console ESM graph; parser only at build time",
    )
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
    return {"public_files": len(files), "build_sha256": manifest["build_sha256"]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--node", default=os.environ.get("SPL_BUILD_NODE") or shutil.which("node"))
    args = parser.parse_args()
    if not args.node:
        parser.error("An existing Node parser is required")
    print(json.dumps(build(ROOT, args.node)))

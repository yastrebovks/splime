"""Refresh the required closed MCP component manifest without changing versions."""

from pathlib import Path
import hashlib
import json
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from spl.personal.mcp_wrapper14 import COMPONENT_FILES

root = ROOT / "src/spl"
path = root / "personal/mcp14-component.json"
manifest = json.loads(path.read_text())
manifest["files"] = {name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in sorted(COMPONENT_FILES)}
path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
print(json.dumps({"component_files": len(manifest["files"]), "sdk_version": manifest["sdk_version"]}))

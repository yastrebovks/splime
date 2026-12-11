"""Publish the stdlib bootstrap from the SDK wheel shipped in the same bundle.

No inherited bootstrap, installed SDK import, package loader or network access.
The wheel member is byte-identical to the current Manager source, including
its supported __main__ CLI. Release builders must inventory the output after
this step and before hashing manifest.json.
"""

from pathlib import Path
import argparse
import ast
import hashlib
import zipfile


def publish(wheel, source, output):
    with zipfile.ZipFile(wheel) as archive:
        body = archive.read("spl/personal/deployment15.py")
    if body != Path(source).read_bytes():
        raise ValueError("bootstrap_source_wheel_mismatch")
    tree = ast.parse(body)
    if any(isinstance(n, ast.ImportFrom) and n.level for n in ast.walk(tree)):
        raise ValueError("bootstrap_relative_import")
    if not any(isinstance(n, ast.FunctionDef) and n.name == "main" for n in tree.body):
        raise ValueError("bootstrap_main_missing")
    Path(output).write_bytes(body)
    Path(output).chmod(0o600)
    return hashlib.sha256(body).hexdigest()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--wheel", type=Path, required=True)
    p.add_argument("--source", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    print(publish(a.wheel, a.source, a.output))

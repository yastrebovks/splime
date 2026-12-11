#!/usr/bin/env python3
"""Owner delivery contract: merged locally, explicit permission, fresh login code."""

from pathlib import Path
import subprocess
import json
import sys
import tempfile
from support import ROOT, main


def check():
    errors = []
    for name, branch in [("spl", "main"), ("spl-server", "main"), ("spl-frontend", "developing")]:
        repo = ROOT / name
        current = subprocess.check_output(["git", "branch", "--show-current"], cwd=repo, text=True).strip()
        if current not in {branch, "local-ai-v2", "local-ai-v2.1", "gpu-support"}:
            errors.append(f"{name}: expected delivery branch {branch} or an authorized working branch, got {current}")
        if subprocess.run(["git", "merge-base", "--is-ancestor", "local-ai-v1", branch], cwd=repo).returncode:
            errors.append(name + ": the accepted v1 is absent from the delivery branch")
        if subprocess.run(["git", "merge-base", "--is-ancestor", "local-ai-v1", "HEAD"], cwd=repo).returncode:
            errors.append(name + ": local-ai-v1 is not merged")
    rules = (ROOT / "AGENTS.md").read_text()
    if "Неотвеченный вопрос владельцу — не согласие" not in rules or "до ответа" not in rules:
        errors.append("Owner permission rule absent")
    ux = (ROOT / "ux-check/ux-stack.sh").read_text()
    if '"console_bootstrap_token"' in ux or "TOKEN_CONSOLE=" in ux:
        errors.append("UX stack persists or preissues an expiring token")
    if '"console_code_command"' not in ux or "Console sign-in:" not in ux:
        errors.append("Fresh console-code.sh command not prominent")
    # Execute the actual session serializer with disposable stand values.
    program = ux.split("<<PYOUT\n", 1)[1].split("\nPYOUT", 1)[0]
    for variable in ["CONSOLE", "SERVER", "PP", "JP", "JTOKEN", "P_LAPTOP", "P_GPU", "OUT"]:
        program = program.replace("$" + variable, "/stand" if variable == "OUT" else "fixture")
    with tempfile.TemporaryDirectory(prefix="splime-session-contract-") as folder:
        session = Path(folder) / "session.json"
        subprocess.run([sys.executable, "-", str(session)], input=program, text=True, check=True)
        data = json.loads(session.read_text())
        if "console_bootstrap_token" in data or data["console_code_command"] != "/stand/console-code.sh":
            errors.append("Generated session is not a fresh-code command contract")
    assert not errors, "; ".join(errors)


if __name__ == "__main__":
    main(31, check)

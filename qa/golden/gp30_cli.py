#!/usr/bin/env python3
import subprocess
import sys
import tempfile
import json
from pathlib import Path
from support import main


def check():
    command = [sys.executable, "-m", "spl.personal.registry_mcp"]
    help = subprocess.run(command + ["--help"], capture_output=True, text=True)
    assert help.returncode == 0 and "config" in help.stdout and "install" in help.stdout
    with tempfile.TemporaryDirectory() as folder:
        config = Path(folder) / "mcp.json"
        config.write_text("{bad json")
        done = subprocess.run(
            command + ["install", "--client", "cursor", "--home", folder, "--config-path", str(config)],
            capture_output=True,
            text=True,
        )
        assert done.returncode != 0 and "Invalid JSON" in done.stderr and "Traceback" not in done.stderr
        assert config.read_text() == "{bad json"
    temporary = [
        sys.executable,
        "-c",
        "import sys; from spl.personal.registry_mcp_config import main; sys.executable='/tmp/uv/archive-v0/disposable/bin/python'; main(sys.argv[1:])",
    ]
    refused = subprocess.run(
        temporary + ["config", "--client", "cursor", "--home", "/tmp/personal"], capture_output=True, text=True
    )
    assert (
        refused.returncode != 0
        and "Temporary uv/uvx interpreter" in refused.stderr
        and "--python" in refused.stderr
        and "Traceback" not in refused.stderr
    )
    stable = subprocess.run(
        temporary + ["config", "--client", "cursor", "--home", "/tmp/personal", "--python", sys.executable],
        capture_output=True,
        text=True,
    )
    assert (
        stable.returncode == 0
        and json.loads(stable.stdout)["mcpServers"]["splime-functions"]["command"] == sys.executable
    )
    root = Path(__file__).resolve().parents[3]
    assert not (root / "AGENTS_GUIDE.md").exists() and (root / "spl/AGENTS_GUIDE.md").is_file()


if __name__ == "__main__":
    main(30, check)

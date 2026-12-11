"""Official CUDA review never grants consent; Rescan has a persistent receipt."""

import json
import os
import subprocess
import sys
from pathlib import Path
from support import Personal, APIError, main
from spl.model_client import ModelClient


def check():
    with Personal() as app:
        client = ModelClient(app.home)
        offer = client.cuda_runtime()
        host = app.request("/local-ai/hardware")
        assert host["chosen_backend"] and host["backend_reason"]
        assert all(v["reason"] for v in offer["offer"]["variants"])
        if host["os"] != "Linux":
            assert offer["offer"]["runtime"] is None
        for body in ({}, {"consent": False, "runtime_digest": "x"}, {"consent": True}):
            try:
                app.request("/local-ai/cuda-runtime", body)
            except APIError as error:
                assert error.status == 403 and error.value["error"]["code"] == "consent_required", error.value
            else:
                raise AssertionError("Review or incomplete consent authorized a transfer")
        assert client.cuda_runtime()["end_confirmed"] and not client.cuda_runtime().get("consent")
        cli = subprocess.run(
            [sys.executable, "-m", "spl.cli", "models", "cuda-runtime", "--home", str(app.home)],
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert cli.returncode == 0 and json.loads(cli.stdout)["offer"] == offer["offer"], cli.stderr
        selected = client.select_backend("CPU")
        assert selected["chosen_backend"] == "CPU"
        client.select_backend("auto")
        result = app.request("/local-ai/hardware/rescan", {})
        assert result["message"].startswith("Hardware refreshed.") and result["refreshed_at"]
        assert app.request("/local-ai/hardware")["refreshed_at"] == result["refreshed_at"]
        out = Path(os.environ["SPL_GOLDEN_EVIDENCE"])
        out.mkdir(parents=True, exist_ok=True)
        (out / "gp48-cuda-consent.json").write_text(
            json.dumps({"offer": offer, "rescan": result, "no_transfer": True}, indent=2)
        )


if __name__ == "__main__":
    main(48, check)

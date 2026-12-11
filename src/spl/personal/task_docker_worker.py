"""One owned host bridge. Carries relay JSON; never decodes owner media."""

import http.client
import json
from pathlib import Path
import signal
import sys
import time
import uuid

# Also works when invoked as an isolated script from the source checkout.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from spl.daemon.docker_source import DockerSourceError, Engine
from spl.personal.local_python.environment import write_json
from spl.personal.task_docker import Attach, cleanup


def main():
    spec = json.loads(Path(sys.argv[1]).read_text())
    journal, receipt = Path(spec["journal"]), Path(spec["receipt"])
    engine = Engine(spec["endpoint"], spec["engine_id"])
    token = uuid.uuid4().hex
    record = {
        "endpoint": spec["endpoint"],
        "engine_id": spec["engine_id"],
        "name": "spl-task-" + token,
        "cid": None,
        "labels": {"splime.kind": "task-model", "splime.invocation": token, "splime.task": spec["task_id"]},
        "create_attempted": False,
        "end_confirmed": False,
    }
    write_json(journal, record)
    stopped = False

    def stop(_signal, _frame):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    connection = None
    result = {"returncode": None, "end_confirmed": False, "error_code": "docker_unavailable"}
    try:
        engine.verify()
        if stopped:
            return
        config = spec["config"]
        config["Labels"] = record["labels"]
        record["create_attempted"] = True
        write_json(journal, record)
        record["cid"] = engine.call("POST", "/containers/create?name=" + record["name"], config)["Id"]
        write_json(journal, record)
        connection = Attach(engine.endpoint, record["cid"])
        if not stopped:
            engine.call("POST", "/containers/" + record["cid"] + "/start")
            connection.send(
                {
                    "id": spec["task_id"],
                    "method": "run",
                    "command": [
                        "/opt/splime/media/bin/python",
                        "-I",
                        "-B",
                        "/opt/splime/worker/task_container_worker.py",
                        "/opt/splime/job.json",
                    ],
                }
            )
        deadline = time.monotonic() + spec.get("timeout_seconds", 7200)
        while not stopped and time.monotonic() < deadline:
            for value in connection.receive():
                if value.get("id") != spec["task_id"]:
                    raise DockerSourceError("Relay identity changed.")
                if value.get("type") in {"end", "error"}:
                    result.update(
                        returncode=value.get("returncode"),
                        error_code=None if value.get("returncode") == 0 else "runtime_unavailable",
                    )
                    return
        result["error_code"] = "task_cancelled" if stopped else "task_timeout"
    except (DockerSourceError, OSError, ValueError, KeyError, http.client.HTTPException):
        result["error_code"] = "docker_unavailable"
    finally:
        if connection:
            connection.close()
        try:
            result["end_confirmed"] = cleanup(journal)
        except (DockerSourceError, OSError, ValueError, KeyError, http.client.HTTPException):
            result["end_confirmed"] = json.loads(journal.read_text()).get("end_confirmed", False)
        write_json(receipt, result)


if __name__ == "__main__":
    main()

"""Owner-run non-mutating production smoke; never print credentials or payloads."""

import json
import os
import urllib.request
from importlib.metadata import version
from spl.server_client import SPLServerClient

url = os.environ["SPL_SMOKE_URL"].rstrip("/")
token = os.environ["SPL_SMOKE_TOKEN"]


def get(path):
    request = urllib.request.Request(
        url + path, headers={"Authorization": "Bearer " + token, "Accept": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.load(response)


assert get("/whoami")
libraries = get("/libraries")
client = SPLServerClient(token, base_url=url)
objects = client.objects()
runs = client.runs()
print(
    json.dumps(
        {
            "passed": True,
            "sdk": version("splime"),
            "authenticated": True,
            "libraries": len(libraries),
            "objects": len(objects),
            "runs": len(runs),
        }
    )
)

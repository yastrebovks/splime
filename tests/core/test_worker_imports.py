"""The worker import closure must remain independent of Personal storage."""

import subprocess
import sys


def test_sdk_and_worker_import_without_personal_dependencies():
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import importlib.abc
import sys

class NoPersonal(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'packaging' or fullname == 'spl.personal' or fullname.startswith('spl.personal.'):
            raise ImportError('Personal is outside the worker import closure')

sys.meta_path.insert(0, NoPersonal())
from spl import SPLClient
from spl.daemon.worker import PUBLIC_EMBEDDED_HOST_CONTRACT
assert PUBLIC_EMBEDDED_HOST_CONTRACT == 'spl.public_embedded_host.v1'
""",
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr

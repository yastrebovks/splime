"""Portable regeneration retains the original immutable historical provenance."""

from pathlib import Path
import hashlib
import json
import os
import subprocess
import sys
import pytest

FIXTURES = Path(__file__).parent / "fixtures"
ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("stem", ["historical-host10", "historical-schedule10", "historical-schema12"])
def test_portable_producer_and_original_historical_source_are_bound(stem, tmp_path):
    record = json.loads((FIXTURES / (stem + "-provenance.json")).read_text())
    for filename, digest in [
        ("producer_file", "producer_sha256"),
        ("portable_producer_file", "portable_producer_sha256"),
    ]:
        source = (FIXTURES / record[filename]).resolve()
        assert source.is_relative_to(ROOT)
        assert hashlib.sha256(source.read_bytes()).hexdigest() == record[digest]
    output = tmp_path / stem
    # These byte-bound archived SDKs predate localized ps support. Reproduce
    # their original C-locale producer environment without patching the archive
    # or changing the parent's locale and current-SDK regression coverage.
    result = subprocess.run(
        [sys.executable, str(FIXTURES / record["portable_producer_file"]), str(output)],
        capture_output=True,
        text=True,
        env={**os.environ, "LC_ALL": "C"},
    )
    assert result.returncode == 0, result.stderr
    assert list(output.glob("*.sql"))

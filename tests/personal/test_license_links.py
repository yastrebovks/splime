"""Reading license text must never request a model archive."""

import json
from pathlib import Path
from urllib.parse import urlsplit
import spl.personal


def test_catalog_license_links_are_documents_rather_than_model_downloads():
    catalog = json.loads((Path(spl.personal.__file__).parent / "local-ai-catalog.json").read_text())
    for profile in catalog["profiles"]:
        license = profile.get("license")
        url = license.get("url") if isinstance(license, dict) else profile.get("license_url")
        if url:
            path = urlsplit(url).path.lower()
            assert not path.endswith((".tar.bz2", ".tar.gz", ".zip", ".gguf", ".onnx", ".bin", ".safetensors")), (
                profile["id"]
            )

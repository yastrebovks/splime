"""Recipe negotiation cannot turn an older Hub's Objects into a failed catalog."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Thread

import pytest

from spl.personal.hub_recipes import HubRecipes
from spl.personal.local_python.service import PythonFailure
from .test_local_python import python_service as python_service


@contextmanager
def older_hub(capabilities, *, status=200, content_type="application/json"):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            requests.append(path)
            if path == "/public/v1/catalog/search":
                payload = json.dumps(
                    {
                        "items": [
                            {
                                "identity": {"entry_type": "object", "name": "Existing Function"},
                                "page_url": "/@owner/tools/existing",
                            }
                        ]
                    }
                ).encode()
                code, media_type = 200, "application/json"
            elif path == "/public/v2/recipes/capabilities":
                payload = (capabilities if isinstance(capabilities, str) else json.dumps(capabilities)).encode()
                code, media_type = status, content_type
            else:
                payload, code, media_type = b"{}", 500, "application/json"
            self.send_response(code)
            self.send_header("Content-Type", media_type)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield "http://127.0.0.1:" + str(server.server_port), requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        assert not thread.is_alive()


@pytest.mark.parametrize(
    "payload,status,media_type",
    [
        ("<!doctype html><html>Console SPA</html>", 200, "text/html"),
        ("{}", 404, "application/json"),
        ("{}", 405, "application/json"),
        (
            {"schema": "spl.public_recipe_capabilities.v99", "capabilities": ["spl.public.recipes.v1"]},
            200,
            "application/json",
        ),
        (
            {"schema": "spl.public_recipe_capabilities.v1", "capabilities": "spl.public.recipes.v1"},
            200,
            "application/json",
        ),
        (
            {"schema": "spl.public_recipe_capabilities.v1", "capabilities": ["spl.public.recipes.v99"]},
            200,
            "application/json",
        ),
    ],
)
def test_unsupported_recipes_preserve_legacy_catalog_and_do_not_send_new_requests(
    python_service, payload, status, media_type
):
    hub = HubRecipes(python_service.service)
    with older_hub(payload, status=status, content_type=media_type) as (origin, requests):
        catalog = hub.catalog(origin)
        assert catalog["source"]["status"] == "unsupported"
        assert catalog["source"]["legacy_status"] == "available"
        assert catalog["legacy_items"][0]["title"] == "Existing Function"
        assert "recipe" in catalog["source"]["reason"].lower()
        assert requests == ["/public/v1/catalog/search", "/public/v2/recipes/capabilities"]
        with pytest.raises(PythonFailure) as error:
            hub.release(origin, "exact-release")
        assert error.value.code == "recipe_capability_unsupported"
        assert error.value.status == 422
        assert requests[-1] == "/public/v2/recipes/capabilities"
        assert len(requests) == 3
        assert not python_service.list("tasks")

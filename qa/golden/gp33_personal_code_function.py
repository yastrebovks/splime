#!/usr/bin/env python3
"""A4/A7: actual Function revisions and independently valid owner launcher tickets."""

from spl.personal.desktop_control import rpc
from support import Personal, main, operation, APIError


def check():
    with Personal() as app:
        first = app.approve(app.solution('def get_note() -> str:\n    return "Meeting at 10"\n'))
        assert first["side_effects"] is True
        changed = app.request(
            "/functions/" + first["id"] + "/versions",
            {
                "operation_id": operation(),
                "source": first["source"],
                "filename": first["filename"],
                "entrypoint": first["entrypoint"],
                "name": first["name"],
                "dependencies": [],
                "provenance": "owner",
                "side_effects": False,
            },
        )
        assert (
            changed["state"] == "draft"
            and changed["version"] == first["version"] + 1
            and changed["side_effects"] is False
        )
        try:
            app.request(
                "/python/solutions/" + changed["id"] + "/approve",
                {"operation_id": operation(), "source_digest": first["source_digest"]},
            )
        except APIError as exc:
            assert exc.status == 409
        else:
            raise AssertionError("An old approval authorized changed side effects")
        assert app.approve(changed)["state"] == "approved"

        def grant():
            value = rpc(app.home, "open")
            assert value["origin"] == app.origin, "Launcher grant selected another instance"
            return {key: value[key] for key in ("ticket", "installation_id", "generation")}

        older, newer = grant(), grant()
        assert older["ticket"] != newer["ticket"]
        # Issuing a second owner ticket must not revoke the first; each is
        # consumed by the actual HTTP bootstrap endpoint exactly once.
        app.request("/bootstrap/launcher", older)
        app.request("/bootstrap/launcher", newer)
        try:
            app.request("/bootstrap/launcher", older)
        except APIError as exc:
            assert exc.status == 401 and exc.value["error"]["code"] == "bootstrap_invalid"
        else:
            raise AssertionError("A used owner launcher ticket was accepted twice")


if __name__ == "__main__":
    main(33, check)

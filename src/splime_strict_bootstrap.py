"""Strict bootstrap refusal before importing SDK/Console/runtime modules.

No qualified Mac host-total enforcer is shipped. Metadata-only Console remains
accessible through the ordinary launcher; it cannot authorize strict execution.
"""


def main() -> None:
    import json
    import sys

    print(
        json.dumps(
            {
                "schema_version": 1,
                "code": "enforcement_unavailable",
                "reason": "host_boundary_unproven",
                "strict_host_total_ready": False,
                "effects_started": False,
                "sdk_imported": "spl" in sys.modules,
            }
        ),
        file=sys.stderr,
    )
    raise SystemExit(78)


if __name__ == "__main__":
    main()

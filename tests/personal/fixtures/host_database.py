"""Restore historical physical schema in disposable Host migration fixtures."""


def historical_host_schema(conn, version):
    additions = {
        6: ("file_io_requests",),
        7: ("preparation_events", "os_session_checkpoints", "physical_reconciliations"),
        8: ("admission_refusals",),
        9: (
            "resource_state",
            "resource_operations",
            "resource_previews",
            "resource_steps",
            "resource_capabilities",
            "resource_observations",
            "resource_events",
            "resource_policy_revisions",
        ),
        10: ("execution_modes",),
        12: ("qualification11_trials",),
        13: ("completion_intents11",),
        14: (
            "parallel11_facts",
            "parallel11_selection",
            "parallel11_operations",
            "parallel11_previews",
            "parallel11_revocations",
            "campaign11_events",
        ),
    }
    for introduced, tables in reversed(additions.items()):
        if introduced > version:
            for table in tables:
                conn.execute(f'DROP TABLE "{table}"')
    if version < 11:
        conn.execute("ALTER TABLE allocations DROP COLUMN admission11")
    conn.execute(f"PRAGMA user_version={version}")

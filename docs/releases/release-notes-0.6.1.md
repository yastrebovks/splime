# SPLime 0.6.1

A Console Worker-detail read could leave a SQLite writer transaction open and block worker connect or heartbeat in another server process. The read now commits its liveness updates and rolls back denied or missing reads, preserving outer transaction rollback.

Connection API failures now log the operation, exception class and server stack locations without exception text, credentials, payloads or source lines.

SDK and Console use the coordinated 0.6.1 release identity. SDK runtime behavior and server schema 54 are unchanged. Server distributions remain private. GP49 covers two real HTTP server processes sharing the same database; server regressions cover access failures, nested rollback and safe error diagnostics.

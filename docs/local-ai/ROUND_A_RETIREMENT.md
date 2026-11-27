# Round A retirement — approved; conditional A.1 implementation

The owner approved this exact list in PROMPT_A1_B_C_1.md. A.1 implements conditional per-home table retirement and removes the named unused helper/imports; no arbitrary home directories are searched. Moving both launchers' protocol/framing code into the shared modules is a refactor; their public launch modules and configurations remain supported.

## Exact proposed removal set

| Item | Proposed change after owner approval | Preconditions and retained data |
| --- | --- | --- |
| `<personal-home>/personal.sqlite3` table **`python_solutions`** | Drop only the frozen R1 source projection in a future schema migration; remove its CREATE and fallback reads once that home passes the checks. | A complete, readable private migration backup; no blocked IDs; every original ID maps to a verified Core Function version with matching original source/dependencies and approval binding. Keep `function_versions`, Core Objects, task history and the backup. A home that fails a check keeps this table and reports the reason. |
| The same database table **`python_operations`** | Drop only the frozen R1 operation projection; remove its CREATE/import query after migration. | Every original `(id,digest,entity)` exactly matches `function_operations`; old accepted operations resolve to the same historical task without replay. Keep `function_operations` and **all `python_tasks`**. |
| `spl/src/spl/personal/local_python/mcp.py`: unused helper **`invalid_constant`** and imports **`version`, `time`, `uuid4`, `uuid5`** | Remove these now-unreferenced remnants of the extracted stdio implementation. | Shared JSON framing already performs finite-number validation. No module/file removal and no client-config change. |

The first two entries are conditional **per-home migrations**, not an instruction to search and edit arbitrary homes. Product code must keep a safe upgrade route for untouched R1 homes. Restoring an R1 snapshot requires an R1-compatible separate home; schema-22 binaries cannot write the upgraded home. No backup expiry or deletion is proposed here.

## Explicitly retained

- `local_python/mcp.py`, `mcp_stdio14.py`, `mcp_wrapper14.py` and the grants/connections/bridge/client/resource modules: the old configs and Advanced consumers still require them. There is no safe whole-file “old MCP” deletion in this round. Both now use **one protocol/framing implementation**.
- The `tools`/`invoke` HTTP adapters in `local_python/mcp.py`: the existing `/python/mcp/tools` and `/python/mcp/call` endpoints still use their response and original idempotency shapes. These are compatibility adapters, not another MCP protocol or executor. Removing them now would require another compatibility refactor, so they are excluded from the deletion request.
- `solutions12` and its Advanced/VM manifests, scheduler/inbox/history, and `python_tasks`: active consumers remain. No destructive retirement is proposed.
- `spl-daemon`, model/inference stacks, XERJ rc.100, model files/caches and public release manifests: outside this removal set.

A.1 GP13 verifies successful retirement and preservation with a visible reason for damaged data. Original tasks, operation identities, Core definitions and migration backups remain. No new removal candidate is approved by this decision.

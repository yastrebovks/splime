# Process result presentations (version 1)

Presentations project actual accepted process outputs. They do not execute a Function, parse numbers out of model prose, create an alternative result store, or change the saved graph. Personal uses the same Studio run, public output bindings, confirmed child END, scoped MediaStore artifacts and immutable snapshots as the SDK/API.

## Owner API

All routes below use the existing authenticated `/personal/v1` owner boundary. They are not automatically exposed to MCP connections.

- `GET /process-runs/<run>/presentation?offset=0&limit=12`: versioned, paginated preview manifest. `ProcessService.presentation(run, offset=0, limit=12)` is the same service path. A page contains at most 12 public outputs; names and bindings come from the accepted run, not the current draft.
- `GET /process-runs/<run>/workspace`: read-only lightweight run projection for visible UI polling, also `ProcessService.workspace(run)`. Exact step IDs/edges, process version, accepted operation names, child IDs, state/END, queue/timing/budgets and stale steps are retained. Actual inputs/results/errors are bounded previews with `*_truncated` flags. `workspace_projection:true` and graph `preview_only:true` mean this data must never be submitted as an editable graph or execution snapshot. Original run/results SDK routes remain unchanged.
- `GET /process-runs/<run>/outputs/<name>`: explicit complete original JSON attachment for one exact public output, with `nosniff`. Artifact downloads use the existing streaming `/media/<owner-ref>` route; file bytes are not inserted into a preview manifest or model prompt.

Manifest:

```json
{"version":1,"run_id":"…","process_id":"…","process_version":2,
 "state":"succeeded","end_confirmed":true,"total":1,"offset":0,"has_more":false,
 "entries":[{"id":"report","name":"report","version":1,"type":"table",
   "preview":{"columns":[{"name":"count"}],"rows":[[3]]},
   "truncated":false,"availability":"ready","stale":false,
   "artifacts":[],"original_url":"/personal/v1/process-runs/…/outputs/report",
   "provenance":{"run_id":"…","process_id":"…","process_version":2,
     "step_id":"check","child_id":"…","operation":{"kind":"function","entity":"…","version":1}}}]}
```

`provenance` includes actual child/source revisions, code/execution identity and observed model profile/revision/placement where present. It does not fetch current renamed models to rewrite history. `data_origin` distinguishes `function_result`, `model_result` and `input`. A structured model result must pass its declared schema; free prose stays text and cannot become metrics/chart coordinates.

`stale`/workspace `stale_steps` are computed against the full accepted graph and current draft. Historical values remain intact. While a new run is unfinished or fails, the workspace may retain the earlier presentation under its original run/version and mark it as an earlier result. Asking about a card carries exact process/version/run/output IDs, without reuploading files or silently sending a question.

## Declare a view from an ordinary Function

A new subject-specific Function can return the exact two-key envelope below using a normal `-> dict` result. No special Function name, UI page or model prompt branch is needed:

```python
return {
    "$splime_view": {"version": 1, "type": "metrics", "title": "Validation"},
    "data": [
        {"label": "Checked records", "value": 12, "unit": "records"},
        {"label": "Rejected records", "value": 1, "unit": "records"},
    ],
}
```

Alternatively, a process public output schema can contain `"x-splime-view": {"version":1,"type":"table"}`; the actual output value stays unchanged and must match the declared schema. The envelope takes precedence when present. An ordinary object with additional keys beside `$splime_view`/`data` is ordinary JSON.

Allowed view metadata keys are `version`, `type`, `title`, `unit`, `x_label`, `y_label`, `x_unit`, `y_unit`, `options`. Text metadata is limited to 200 characters. `options` uses the existing bounded source preview options (CSV separator/encoding/date/decimal, XLSX sheet, selected columns, etc.). No URL, renderer source, HTML, shell, import path or permission can be declared. Unknown versions/types/options preserve a safe JSON/original-download fallback.

Supported types and data:

| Type | Actual data |
| --- | --- |
| `text`, `markdown` | String. Markdown reuses the existing escaped viewer; arbitrary HTML is never trusted. |
| `json` | JSON-compatible value, with bounded structural preview. |
| `file`, `image`, `audio` | Authorized artifact media reference. `file` dispatches by actual sniffed media type and exact published filename, not the Function name. |
| `files` | Artifact references/structured output containing permitted references. Downloads retain the actual artifacts; bounded small images can be previewed. |
| `table` | Array of row objects, or `{columns:[{name,unit?}],rows:[[...]]}`. Rows must match declared columns. |
| `metrics` | `{label:number,...}` or `[{label,value,unit?}]`; finite numeric values only. Metadata `unit` is a display default, not a conversion. |
| `chart` | The checkable data below. No number extraction or hidden statistical calculation occurs in the renderer. |

Chart example:

```python
return {
    "$splime_view": {"version": 1, "type": "chart", "title": "Measured series"},
    "data": {
        "kind": "line",  # line, bar, scatter
        "x": [0, 2, 7],
        "series": [{"name": "Observed", "values": [2.5, None, 4.0]}],
        "x_label": "Time index", "y_label": "Amount", "y_unit": "kg",
    },
}
```

Every series has the same length as `x`; y values are finite numbers or explicit missing values. Numeric x values use numeric spacing. String labels use ordinal spacing; timestamp strings are not silently parsed or treated as uniform elapsed time. Return numeric timestamps/indices with explicit axes when spacing matters. `None` leaves a gap. Bar charts include zero. Charts expose a keyboard-accessible table alternative; display rounding does not alter originals. The renderer does not infer IQR/ADF/STL or any other subject-specific analysis from text.

## Bounds, availability and originals

- Inline preview uses a 24 KiB data budget, nesting/visit bounds, at most 50 table rows, 24 columns, 24 artifact links, and up to 200 chart points/eight series (the byte budget may select fewer points). Preview is a prefix, not an invented aggregation. Table alternatives also state when their first 50 rows are a sample.
- Existing CSV/XLSX/text/JSON preview adapters are reused. CSV reads at most 128 KiB for preview; XLSX uses its bounded ZIP/XML inspection, selected sheet and cached formula values only. Ambiguity, cached-formula and other preview conditions stay visible. No formula, macro or external entity is executed.
- Image inline preview requires a verified PNG/JPEG/WebP/GIF, known positive dimensions, at most 8 MiB and 20 million pixels. A file-set preview shows at most four small images (at most 2 MiB/two million pixels each). Larger/unknown-dimension/unsupported images retain download access. Audio uses the existing range transport and `preload="none"`.
- Missing bytes, a foreign ref or unsupported data produce a truthful unavailable/fallback state. Existing grants are verified before projecting artifacts. Reopening a result reuses the existing owner grant rather than minting new refs on every UI poll. Exact Function-published filenames are read from that accepted child Task metadata, not guessed from an unrelated upload.
- The original JSON and artifact remain accessible by explicit download. Large artifacts are never automatically fetched into browser/model memory. Existing Function inline-return transport is limited to 256 KiB; larger complete data belongs in ordinary published artifacts. This presentation layer does not change that execution contract.

## Extension point

`result_presentation.py` owns the version/type declaration validator, bounded projectors and actual artifact/provenance resolution. `console/local/result-renderer.js` exports `renderResults(manifest, {mediaUrl?})`, a pure HTML projection used by the process workspace. It emits existing delegated controls and does not install listeners/pollers. The `ask-result` control carries encoded `{run,output}` IDs; pagination uses `presentation-next`/`presentation-prev`.

When the workspace retains an earlier presentation beside the current run, it supplies an internal `idPrefix` containing that earlier run ID. Current cards retain their ordinary IDs; historical cards receive distinct DOM IDs. The output data, original downloads and `ask-result` run/output references remain exact and unchanged. This option is application-owned and is not a result declaration or an execution permission.

New Functions should first use the existing data contracts above; adding an unfamiliar field/name does not require a core or UI change. A genuinely new representation needs trusted application code: add a validated versioned type/projector in `result_presentation.py`, a safe rendering branch in `result-renderer.js`, localization through `studio-messages.js`, and boundary/unknown-version tests. New execution/file formats still require compatible existing or explicitly implemented adapters. Result data cannot register or load a renderer, execute custom HTML/JS, or change owner authority. Unsupported peers keep the original-data fallback until both sides understand the new representation.

## Artifact identity in reuse signatures

Reuse signature version 2 treats a media handle as a scoped capability, not the content identity. It canonicalizes validated current-run artifact references by existing blob identity (SHA metadata, bytes, media type), while retaining Source id/revision, instance/upstream, exact code/environment/model and grant snapshots. Every value kind is tagged, preventing an ordinary JSON object from impersonating the artifact identity encoding. No file contents are scanned or hashed for this comparison; existence/size are checked through MediaStore.

The same Source revision can therefore receive fresh per-run transport refs while unchanged pure steps remain reusable. A new Source revision invalidates its consumers even when bytes are the same. Changed input/code/environment/model/scope still invalidates. Current Function approval, parent Agent management scope, input scopes/availability and prior output artifact availability are checked before reuse; foreign/tampered handles are not accepted. Reused output artifacts receive fresh grants in the new run scope. Old signature keys safely miss once after this cache-key upgrade; old results/history are not rewritten, and new work still requires an explicit accepted run.

"""Versioned owner Studio definitions. Execution stays in the native controllers.

Presentation, drafts, immutable configurations and launch receipts have separate
records. There is no executable template language and saving grants no authority.
"""

from copy import deepcopy
import math
import re
import time
from threading import RLock

from spl.recipe_contract import compatible_types, schema_objects
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from referencing import Registry
from referencing.exceptions import Unresolvable
from .database import encode, decode
from .validation import new_id, digest, validate
from .local_python.service import PythonFailure
from .task_contracts import contracts, contract

VARIABLE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
KINDS = {"native", "text", "function", "agent", "workflow"}
FIELD_TYPES = {"text", "multiline", "file", "files", "number", "choice", "boolean"}


def fail(message, field=None, code="preset_invalid", status=422):
    error = PythonFailure(code, status, message)
    if field:
        error.details = {"field": field}
    raise error


def render_template(template, values, fields):
    """Only named replacement; inserted braces are never parsed a second time."""
    if not isinstance(template, str):
        fail("Enter a text template.", "prompt")
    allowed = {f["id"]: f for f in fields}

    def replace(match):
        key = match[1]
        if key not in allowed:
            fail("Unknown field {{" + key + "}}. Insert an existing field or add it below.", "prompt")
        if allowed[key]["type"] in {"file", "files"}:
            fail("File fields cannot be inserted as prompt text. Use a media step or extracted text.", "prompt")
        value = values.get(key, allowed[key].get("default", ""))
        return str(value) if not isinstance(value, bool) else ("true" if value else "false")

    return VARIABLE.sub(replace, template)


def field_schema(field):
    if "value_schema" in field:
        return deepcopy(field["value_schema"])
    kind = field["type"]
    spec = {
        "type": "number"
        if kind == "number"
        else "boolean"
        if kind == "boolean"
        else "array"
        if kind == "files"
        else "string"
    }
    if kind == "files":
        spec["items"] = {"type": "string"}
    if kind == "choice":
        spec["enum"] = field["choices"]
    return spec


def valid_value(schema, value):
    try:
        return Draft202012Validator(schema, registry=Registry()).is_valid(value)
    except (Unresolvable, RecursionError):
        return False


def checked_field_schema(schema):
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError:
        fail("This input field schema is invalid.", "fields")
    for value in schema_objects(schema):
        if any(k in value and not value[k].startswith("#") for k in ("$ref", "$dynamicRef")):
            fail("Field schemas may reference only local definitions. No network request was made.", "fields")


def input_values(fields, values):
    if not isinstance(values, dict):
        fail("Provide named inputs.", "inputs")
    unknown = set(values) - {f["id"] for f in fields}
    if unknown:
        fail("An input field was removed. Review your saved inputs.", "inputs")
    result = {}
    for field in fields:
        key = field["id"]
        supplied = key in values or "default" in field
        if not supplied:
            if field.get("required"):
                fail("Enter " + field["label"] + ".", "inputs." + key)
            continue
        value = values.get(key, deepcopy(field.get("default")))
        spec = field_schema(field)
        if value is None and valid_value(spec, value):
            result[key] = None
            continue
        if "value_schema" not in field and (value is None or value == "" or value == []):
            if field.get("required"):
                fail("Enter " + field["label"] + ".", "inputs." + key)
            if value is None:
                continue
        if field.get("presentation") == "document-list" and isinstance(value, str):
            value = [v for v in re.split(r"\n\s*\n", value) if v]
        if isinstance(value, str) and not valid_value(spec, value) and "value_schema" in field:
            import json

            try:
                value = json.loads(value)
            except (ValueError, TypeError):
                pass
        if not valid_value(spec, value):
            fail("Choose a valid " + field["type"] + " value for " + field["label"] + ".", "inputs." + key)
        if isinstance(value, float) and not math.isfinite(value):
            fail("Enter a finite number.", "inputs." + key)
        result[key] = value
    return result


def native_config(task):
    schema = contract(task)["properties"]["input"]
    fields = []
    bindings = {}
    alternatives = schema.get("oneOf", schema.get("anyOf", []))
    required = list(
        dict.fromkeys(schema.get("required", []) + next((s["required"] for s in alternatives if s.get("required")), []))
    )
    alternate_keys = {k for branch in schema.get("oneOf", []) for k in branch.get("required", [])}
    for key, spec in schema.get("properties", {}).items():
        if key in alternate_keys and key not in required:
            continue
        media = "media:" in str(spec) or spec.get("format") == "media-ref"
        kind = (
            ("files" if spec.get("type") == "array" else "file")
            if media
            else "multiline"
            if spec.get("type") == "string"
            else "text"
        )
        fields.append(
            {
                "id": key,
                "label": key.replace("_", " ").capitalize(),
                "type": kind,
                "required": key in required,
                "value_schema": spec,
                **(
                    {"presentation": "document-list"}
                    if spec.get("type") == "array" and spec.get("items", {}).get("type") == "string" and not media
                    else {}
                ),
            }
        )
        bindings[key] = {"field": key}
    return {
        "kind": "native",
        "task": task,
        "fields": fields,
        "bindings": bindings,
        "profile": "auto",
        "options": {},
        "budgets": {"seconds": 900, "tokens": 65536, "calls": 32},
    }


class StudioPresets:
    def __init__(self, service):
        self.service = service
        self.store = service.store
        self.lock = RLock()
        # Only the small set of unfinished metadata plans is resident.
        self.active = set()
        self.seeded = False
        with self.store.transaction() as c:
            self.active.update(
                r[0]
                for r in c.execute(
                    "SELECT json_extract(body,'$.id') FROM experience WHERE id LIKE 'studio-run/%' AND json_extract(body,'$.end_confirmed')=0"
                )
            )

    def ensure_builtins(self):
        if self.seeded:
            return
        with self.lock, self.store.transaction() as c:
            for task, schema in contracts().items():
                if task in {"chat", "text.embed"}:
                    continue
                key = "studio-builtin/" + task
                prior = self.read(key, c)
                if prior:
                    config = native_config(task)
                    if prior["config"] != config:
                        version = prior.get("sample_version", 1)
                        self.write(key + "/" + str(version), prior, c)
                        self.write(key, {**prior, "config": config, "sample_version": version + 1}, c)
                    continue
                entity = new_id()
                config = native_config(task)
                item = {
                    "id": entity,
                    "revision": 1,
                    "config_version": 1,
                    "name": schema["title"],
                    "description": "Run " + schema["title"].lower() + " locally.",
                    "schema_version": 1,
                    "builtin": task,
                    "tags": [],
                    "position": len(contracts()),
                    "pinned": False,
                    "archived": False,
                    "created_at": time.time(),
                    "updated_at": time.time(),
                }
                self.write("studio-preset/" + entity, item, c)
                self.write("studio-version/" + entity + "/1", config, c)
                self.write(
                    key,
                    {
                        "id": entity,
                        "config": config,
                        "name": item["name"],
                        "description": item["description"],
                        "sample_version": 1,
                    },
                    c,
                )

        self.seeded = True

    def read(self, key, c=None):
        if c is None:
            with self.store.transaction() as conn:
                return self.read(key, conn)
        row = c.execute("SELECT body FROM experience WHERE id=?", (key,)).fetchone()
        return decode(row[0]) if row else None

    def write(self, key, value, c=None):
        if c is None:
            with self.store.transaction() as conn:
                return self.write(key, value, conn)
        c.execute(
            "INSERT INTO experience VALUES(?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body", (key, encode(value))
        )

    def get(self, entity, version=None, c=None):
        validate("personal_id", entity)
        if c is None:
            with self.store.transaction() as conn:
                return self.get(entity, version, conn)
        item = self.read("studio-preset/" + entity, c)
        if not item:
            fail("This preset is unavailable. Saved runs remain in history.", code="preset_missing", status=404)
        config = self.read("studio-version/" + entity + "/" + str(version or item["config_version"]), c)
        if config is None:
            fail("This configuration version is unavailable.", code="preset_version_missing", status=404)
        factory = self.read("studio-builtin/" + item["builtin"], c) if item.get("builtin") else None
        original = (
            (self.read("studio-builtin/" + item["builtin"] + "/" + str(item.get("sample_version", 1)), c) or factory)
            if factory
            else None
        )
        from .hub_recipes import origin_for

        return {
            **item,
            "hub_origin": origin_for(self.service, "preset", entity, config, connection=c),
            "schema_version": item.get("schema_version", 1),
            "config": config,
            "selected_version": version or item["config_version"],
            "customized": bool(original and (config != original["config"] or item["name"] != original["name"])),
            "sample_update_available": bool(factory and factory["sample_version"] > item.get("sample_version", 1)),
        }

    def list(self, query="", scope="all", archived=False, offset=0, limit=24):
        self.ensure_builtins()
        # SQL pagination avoids loading every prompt for a large collection.
        with self.store.transaction() as c:
            rows = c.execute(
                "SELECT body FROM experience WHERE id LIKE 'studio-preset/%' AND coalesce(json_extract(body,'$.archived'),0)=? AND (?='all' OR (?='builtin' AND json_extract(body,'$.builtin') IS NOT NULL) OR (?='my' AND json_extract(body,'$.builtin') IS NULL)) AND (instr(lower(json_extract(body,'$.name')),lower(?))>0 OR instr(lower(json_extract(body,'$.description')),lower(?))>0 OR instr(lower(json_extract(body,'$.tags')),lower(?))>0) ORDER BY json_extract(body,'$.pinned') DESC,json_extract(body,'$.position'),json_extract(body,'$.created_at') LIMIT ? OFFSET ?",
                (int(archived), scope, scope, scope, query, query, query, limit + 1, offset),
            ).fetchall()
            items = [self.get(decode(r[0])["id"], c=c) for r in rows[:limit]]
        return {"items": items, "offset": offset, "has_more": len(rows) > limit}

    def checked(self, value):
        from .workload_limits import current

        if not isinstance(value, dict) or value.get("kind") not in KINDS:
            fail("Choose a supported execution type.", "kind")
        allowed = {
            "kind",
            "fields",
            "budgets",
            "task",
            "profile",
            "options",
            "bindings",
            "prompt",
            "system_prompt",
            "settings",
            "output_format",
            "entity",
            "steps",
            "id",
            "name",
        }
        if set(value) - allowed:
            fail("Unsupported preset configuration setting.", "config")
        config = deepcopy(value)
        fields = config.get("fields", [])
        if not isinstance(fields, list):
            fail("Add named input fields.", "fields")
        seen = set()
        for field in fields:
            if (
                not isinstance(field, dict)
                or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", field.get("id", ""))
                or field.get("id") in seen
            ):
                fail("Field IDs must be unique names using letters, numbers and underscores.", "fields")
            if (
                field.get("type") not in FIELD_TYPES
                or not isinstance(field.get("label"), str)
                or not field["label"].strip()
            ):
                fail("Choose a field type and label.", "fields")
            if field["type"] == "choice" and (
                not isinstance(field.get("choices"), list)
                or not field["choices"]
                or any(not isinstance(x, str) for x in field["choices"])
            ):
                fail("Add a choice on each line.", "fields." + field["id"])
            checked_field_schema(field_schema(field))
            if "default" in field and not valid_value(field_schema(field), field["default"]):
                fail("The default does not match this field type.", "fields." + field["id"])
            if field["type"] in {"file", "files"} and "default" in field:
                fail(
                    "Files are scoped run inputs. Use Remember these inputs explicitly, not shared file defaults.",
                    "fields." + field["id"],
                )
            seen.add(field["id"])
        limits = current(self.service)
        budgets = config.setdefault("budgets", {"seconds": 900, "tokens": 65536, "calls": 32})
        for key in ("seconds", "tokens", "calls"):
            if type(budgets.get(key)) is not int or budgets[key] < 1:
                fail("Set a positive finite " + key + " budget.", "budgets." + key)
        if budgets["seconds"] > limits["seconds"]:
            fail("The time budget exceeds the selected workload profile. Review Resources first.", "budgets.seconds")
        if len(encode(config).encode()) > limits["request_bytes"]:
            fail(
                "The configuration exceeds the selected workload byte budget. Review Resources; your draft is kept.",
                "config",
            )
        steps = config.get("steps", []) if config["kind"] == "workflow" else [config]
        if not steps:
            fail("Add a sequential step.", "steps")
        earlier = {}
        sample = {
            f["id"]: f.get("default", False if f["type"] == "boolean" else 0 if f["type"] == "number" else "")
            for f in fields
        }
        for index, step in enumerate(steps):
            if not isinstance(step, dict) or step.get("kind") not in KINDS - {"workflow"}:
                fail("Choose a supported sequential step.", "steps")
            sid = step.get("id", "step")
            if config["kind"] == "workflow" and (not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", sid) or sid in earlier):
                fail("Step IDs must be unique stable names.", "steps")
            if step["kind"] == "native":
                if step.get("task") in {"chat", "text.embed"}:
                    fail("Use a Text task for chat. This operation has no Studio native executor.", "task")
                schema = contract(step.get("task"))
                options = step.get("options", {})
                targets = schema["properties"]["input"].get("properties", {})
                problem = next(Draft202012Validator(schema["properties"]["options"]).iter_errors(options), None)
                if problem:
                    fail(
                        "Unsupported option: " + problem.message,
                        ("steps." + str(index) + "." if config["kind"] == "workflow" else "")
                        + "options"
                        + "".join("." + str(k) for k in problem.absolute_path),
                    )
                output = schema["$defs"]["output"]
            elif step["kind"] == "text":
                targets = {k: {"type": "string"} for k in step.get("bindings", {})}
                if step.get("output_format", "markdown") not in {"markdown", "text", "json"}:
                    fail("Choose Markdown, plain text or JSON.", "output_format")
                template_fields = fields + [
                    {"id": k, "type": "multiline"} for k in step.get("bindings", {}) if k not in seen
                ]
                for key in ("prompt", "system_prompt"):
                    try:
                        render_template(step.get(key, ""), sample, template_fields)
                    except PythonFailure as error:
                        error.details = {
                            "field": ("steps." + str(index) + "." if config["kind"] == "workflow" else "") + key
                        }
                        raise
                output = {"type": "string"}
            else:
                validate("personal_id", step.get("entity"))
                targets = {}
                if step["kind"] == "agent":
                    render_template(
                        step.get("prompt", "{{task}}"),
                        sample,
                        fields + [{"id": k, "type": "multiline"} for k in step.get("bindings", {}) if k not in seen],
                    )
                output = {"type": "string"} if step["kind"] == "agent" else {}
                if step["kind"] == "function":
                    try:
                        function = self.service.local_python.functions.get(step["entity"])
                        targets = function["input_schema"]["properties"]
                        output = function.get("output_schema") or {}
                    except PythonFailure as error:
                        if error.status != 404:
                            raise
                # Missing dependencies can be saved/imported; execution checks approval.
            for target, binding in step.get("bindings", {}).items():
                if not isinstance(binding, dict) or len(binding) != 1:
                    fail("Choose a field, fixed value or earlier output.", "bindings." + target)
                if "field" in binding and binding["field"] not in seen:
                    fail("Choose an existing input field.", "bindings." + target)
                if "step" in binding:
                    source = binding["step"]
                    if not isinstance(source, dict) or source.get("id") not in earlier:
                        fail("Choose a compatible earlier step.", "bindings." + target)
                    if source.get("output", "text") not in earlier[source["id"]]:
                        fail("This output is unavailable on the selected step.", "bindings." + target)
                    actual = earlier[source["id"]][source.get("output", "text")]
                elif "field" in binding:
                    actual = field_schema(next(f for f in fields if f["id"] == binding["field"]))
                else:
                    actual = None
                spec = targets.get(target)
                field_path = ("steps." + sid + "." if config["kind"] == "workflow" else "") + "bindings." + target
                if spec is not None and actual is not None and not compatible_types(actual, spec):
                    if isinstance(spec, dict) and spec.get("type") == "string":
                        fail(
                            "This input expects text, but the selected source has an incompatible schema. Choose a compatible text output or explicit JSON to Text serialization.",
                            field_path,
                        )
                    fail(
                        "This input has an incompatible source schema. Choose a typed compatible output or an explicit conversion.",
                        field_path,
                    )
                if spec is not None and "value" in binding and not valid_value(spec, binding["value"]):
                    fail("This fixed value does not match the destination input schema.", field_path)
                if not set(binding) <= {"field", "value", "step"}:
                    fail("Unsupported input source.", "bindings." + target)
            earlier[sid] = self.output_schemas(step, output)
        return config

    @staticmethod
    def output_schemas(step, schema=None):
        if step["kind"] == "function":
            return {"result": deepcopy(schema or {}), "json_text": {"type": "string"}}
        if step["kind"] == "text" and step.get("output_format") == "json":
            return {"result": {}, "json_text": {"type": "string"}}
        if step["kind"] in {"text", "agent"}:
            return {"text": {"type": "string"}, "json_text": {"type": "string"}}
        result = {"result": deepcopy(schema or {}), "json_text": {"type": "string"}}
        for key, spec in (schema or {}).get("properties", {}).items():
            if key in {"text", "markdown", "segments", "pages"}:
                result["text"] = {"type": "string"}
            if key in {"audio", "image", "mask"}:
                result[key] = {"type": "string"}
            if key == "images":
                result.update(images={"type": "array", "items": {"type": "string"}}, first_image={"type": "string"})
        return result

    @staticmethod
    def outputs(step, schema=None):
        if step["kind"] == "text" and step.get("output_format") == "json":
            return {"result": "object", "json_text": "text"}
        if step["kind"] in {"text", "agent"}:
            return {"text": "text", "json_text": "text"}
        if step["kind"] == "function":
            return {"result": "object", "json_text": "text"}
        schema = schema or contract(step["task"])["$defs"]["output"]
        result = {"result": "object", "json_text": "text"}
        for key, spec in schema.get("properties", {}).items():
            if key in {"text", "markdown", "segments", "pages"}:
                result["text"] = "text"
            if key in {"audio", "image", "mask", "images"}:
                result[key] = "files" if key == "images" else "file"
                if key == "images":
                    result["first_image"] = "file"
        return result

    def save(self, body):
        self.service.local_python._mutation()
        if not isinstance(body, dict):
            fail("Provide a preset configuration.")
        operation = body.get("operation_id")
        if operation:
            validate("personal_id", operation)
        entity = body.get("id") or new_id()
        validate("personal_id", entity)
        config = self.checked(body["config"])
        if not isinstance(body.get("name"), str) or not body["name"].strip():
            fail("Enter a preset name.", "name")
        with self.lock, self.store.transaction() as c:
            prior = self.read("studio-save/" + operation, c) if operation else None
            if prior:
                if prior["digest"] != digest(body):
                    fail("This save key belongs to a different configuration.", code="idempotency_conflict", status=409)
                return prior["result"]
            old = self.read("studio-preset/" + entity, c)
            if body.get("expected_revision", 0) != (old or {}).get("revision", 0):
                fail(
                    "This preset changed in another tab. Your draft is kept. Load the saved version or Save as new.",
                    code="preset_conflict",
                    status=409,
                )
            version = old["config_version"] if old else 1
            if old and config != self.read("studio-version/" + entity + "/" + str(version), c):
                version += 1
            self.write("studio-version/" + entity + "/" + str(version), config, c)
            item = {
                **(
                    old
                    or {
                        "id": entity,
                        "created_at": time.time(),
                        "builtin": None,
                        "pinned": False,
                        "archived": False,
                        "position": time.time(),
                    }
                ),
                "schema_version": 1,
                "revision": (old or {}).get("revision", 0) + 1,
                "config_version": version,
                "name": body["name"],
                "description": body.get("description", ""),
                "tags": body.get("tags", []),
                "updated_at": time.time(),
            }
            if (
                not isinstance(item["description"], str)
                or not isinstance(item["tags"], list)
                or any(not isinstance(t, str) for t in item["tags"])
            ):
                fail("Use text descriptions and tags.")
            self.write("studio-preset/" + entity, item, c)
            result = self.get(entity, c=c)
            if operation:
                self.write("studio-save/" + operation, {"digest": digest(body), "result": result}, c)
            return result

    def presentation(self, entity, body):
        with self.lock, self.store.transaction() as c:
            item = self.get(entity, c=c)
            if item["revision"] != body.get("expected_revision"):
                fail("This card changed. Refresh before applying this action.", code="preset_conflict", status=409)
            action = body.get("action")
            if action == "restore_default":
                builtin = self.read("studio-builtin/" + str(item.get("builtin")), c)
                if not builtin:
                    fail("This is a user preset; there is no factory default.")
                version = item["config_version"] + 1
                self.write("studio-version/" + entity + "/" + str(version), builtin["config"], c)
                item.update(
                    name=builtin["name"],
                    description=builtin["description"],
                    config_version=version,
                    archived=False,
                    sample_version=builtin["sample_version"],
                )
            elif action in {"pin", "unpin", "archive", "restore"}:
                item["pinned" if action in {"pin", "unpin"} else "archived"] = action in {"pin", "archive"}
            elif action == "move":
                position = body.get("position")
                if type(position) not in (int, float) or not math.isfinite(position):
                    fail("Choose a finite position.")
                item["position"] = position
            else:
                fail("Choose a card action.")
            for key in ("config", "customized", "selected_version", "sample_update_available"):
                item.pop(key, None)
            item["revision"] += 1
            self.write("studio-preset/" + entity, item, c)
            result = self.get(entity, c=c)
            if action == "restore_default":
                draft = self.read("studio-draft/" + entity, c)
                if draft and draft.get("value"):
                    draft["revision"] += 1
                    draft["value"]["editor"] = deepcopy(result)
                    self.write("studio-draft/" + entity, draft, c)
            return result

    def draft(self, entity, body=None, *, reconcile=True):
        validate("personal_id", entity)
        key = "studio-draft/" + entity
        with self.lock, self.store.transaction() as c:
            old = self.read(key, c) or {"revision": 0, "value": None}
            if body is None:
                if not reconcile:
                    return old
                value = old.get("value") or {}
                pending = value.get("pendingSave")
                receipt = (
                    self.read("studio-save/" + pending["operation_id"], c)
                    if isinstance(pending, dict) and isinstance(pending.get("operation_id"), str)
                    else None
                )
                if receipt and receipt["digest"] == digest(pending):
                    # A saved receipt proves acceptance. Clear only its stale
                    # correlation; keep the draft, inputs and accepted card.
                    value["pendingSave"] = None
                    old.update(revision=old["revision"] + 1, value=value, updated_at=time.time())
                    self.write(key, old, c)
                return old
            if old["revision"] != body.get("expected_revision"):
                fail(
                    "This draft changed in another tab. Your current editor is kept; save a separate copy or reload the server draft.",
                    code="preset_draft_conflict",
                    status=409,
                )
            from .workload_limits import current

            if len(encode(body.get("value")).encode()) > current(self.service)["request_bytes"]:
                fail("The draft exceeds the selected workload byte budget. Review Resources.")
            value = {"revision": old["revision"] + 1, "value": body["value"], "updated_at": time.time()}
            self.write(key, value, c)
            return value

    def resolve_models(self, config, inputs=None):
        from .task_catalog import ready_candidates, recommendations, accepts_options

        profiles, memory = ready_candidates(self.service)
        steps = config.get("steps", []) if config["kind"] == "workflow" else [config]
        pins = []
        for index, step in enumerate(steps):
            field_prefix = "steps." + str(index) + "." if config["kind"] == "workflow" else ""
            if step["kind"] in {"function", "agent"}:
                continue
            task = "chat" if step["kind"] == "text" else step["task"]
            chosen = step.get("profile", "auto")
            known_input = {
                key: (inputs or {}).get(binding["field"]) if "field" in binding else binding["value"]
                for key, binding in step.get("bindings", {}).items()
                if "field" in binding or "value" in binding
            }
            if chosen == "auto":
                eligible = [
                    p
                    for p in profiles
                    if task in p.get("tasks", {})
                    and (
                        task == "chat"
                        or accepts_options(
                            p,
                            task,
                            step.get("options", {}),
                            known_input
                            if known_input.get("text") or task != "tts.speak"
                            else {"text": "Проверка голоса." if p.get("languages") == ["ru"] else "Voice test."},
                        )
                    )
                ]
                chosen = recommendations(eligible, memory, ready_only=True).get(task)
                if chosen is None:
                    fail(
                        "No Ready permitted model matches "
                        + task
                        + ". Set up a compatible model and return; inputs are kept.",
                        field=field_prefix + "profile",
                        code="preset_needs_setup",
                        status=409,
                    )
            profile = self.service.local_ai.profile(chosen)
            model = self.service.local_ai.model(chosen)
            if task not in profile["tasks"]:
                fail(
                    "The selected model does not implement " + task + ". Choose another model explicitly.",
                    field_prefix + "profile",
                )
            if model.get("state") != "ready":
                fail(
                    "The selected model needs setup. No alternative was selected.",
                    field_prefix + "profile",
                    code="preset_needs_setup",
                    status=409,
                )
            if step["kind"] == "text":
                from .chat_settings import checked_settings

                try:
                    step["settings"] = checked_settings(
                        step.get("settings", {}), self.service.chats._profile(chosen), "local"
                    )
                except PythonFailure as error:
                    error.details = {"field": field_prefix + "settings"}
                    raise
            decision = self.service.placements.resolve(profile)
            if not decision:
                fail(
                    "Review placement consent for the selected model, then return.",
                    field_prefix + "profile",
                    code="placement_consent_required",
                    status=403,
                )
            step["profile"] = chosen
            pins.append(
                {
                    "step": step.get("id"),
                    "profile": chosen,
                    "revision": profile["revision"],
                    "placement_id": decision["id"],
                    "placement": decision["placement"],
                }
            )
        return pins

    def snapshot(self, entity, inputs, *, version=None, timeout=None, scheduled=False, override=None, draft=None):
        item = (
            {"config": draft["editor"]["config"], "name": draft["editor"]["name"], "selected_version": 0}
            if draft
            else self.get(entity, version)
        )
        config = self.checked(override if override is not None else item["config"])
        values = input_values(config["fields"], inputs)
        # Reject incomplete native forms before accepting a root run. Future
        # results are type-checked by checked(); known inputs use the full contract.
        for index, step in enumerate(config.get("steps", []) if config["kind"] == "workflow" else [config]):
            if step["kind"] != "native":
                continue
            schema = contract(step["task"])["properties"]["input"]
            bindings = step.get("bindings", {})
            presence = {**schema, "properties": {k: {} for k in schema.get("properties", {})}}
            problem = next(Draft202012Validator(presence).iter_errors(dict.fromkeys(bindings)), None)
            if not problem and not any("step" in b for b in bindings.values()):
                problem = next(
                    Draft202012Validator(schema).iter_errors(self.bound(step, {"snapshot": {"inputs": values}})), None
                )
            if problem:
                fail(
                    "Check inputs for " + step.get("name", schema.get("title", step["task"])) + ": " + problem.message,
                    ("steps." + str(index) + "." if config["kind"] == "workflow" else "") + "bindings",
                )
        pins = self.resolve_models(config, values)
        from .native_schedules import NativeSchedules

        dependencies = []
        steps = config.get("steps", []) if config["kind"] == "workflow" else [config]
        for step in steps:
            if step["kind"] == "native":
                step.setdefault("name", contract(step["task"])["title"])
            if step["kind"] == "agent":
                # Also rejects unattended auto-approval of generated code.
                dependencies.append(
                    self.service.native_schedules.snapshot(
                        "agent", step["entity"], "Scheduled preset task", config["budgets"]["seconds"]
                    )
                    if scheduled
                    else {
                        "kind": "agent",
                        "entity": step["entity"],
                        "pinned": self.service.agents._pin(self.service.agents.get(step["entity"])),
                    }
                )
            elif step["kind"] == "function":
                f = self.service.local_python.functions.get(step["entity"])
                if f["state"] != "approved" or f.get("code_placement", {}).get("one_call"):
                    fail(
                        "Choose an approved reusable Function version.", "entity", code="approval_required", status=403
                    )
                dependencies.append(
                    {
                        "kind": "function",
                        "entity": f["id"],
                        "execution_digest": f["execution_digest"],
                        "source_digest": f["source_digest"],
                    }
                )
        if timeout:
            config["budgets"]["seconds"] = min(config["budgets"]["seconds"], timeout)
        return {
            "preset_id": entity,
            "version": item["selected_version"],
            "hub_origin": deepcopy(item.get("hub_origin")),
            "name": item["name"],
            "config": config,
            "inputs": values,
            "models": pins,
            "dependencies": dependencies,
            "configuration_digest": digest(config),
            "run_override": override is not None,
            **({"draft_id": entity} if draft else {}),
        }

    def verify_snapshot(self, snapshot):
        for pin in snapshot["models"]:
            p = self.service.local_ai.profile(pin["profile"])
            decision = self.service.placements.resolve(p)
            if p["revision"] != pin["revision"] or not decision or decision["id"] != pin["placement_id"]:
                fail(
                    "A pinned model or placement changed. Review the dependency; no replacement was used.",
                    code="preset_pin_changed",
                    status=409,
                )
        for dep in snapshot.get("dependencies", []):
            if dep["kind"] == "function":
                f = self.service.local_python.functions.get(dep["entity"])
                if f["state"] != "approved" or any(f[k] != dep[k] for k in ("execution_digest", "source_digest")):
                    fail("The exact approved Function is unavailable.", code="approval_required", status=403)
            else:
                a = self.service.agents.get(dep["entity"])
                if digest(self.service.agents._pin(a)) != digest(dep["pinned"]):
                    fail("The approved Agent dependency changed.", code="preset_pin_changed", status=409)

    def start(self, body, *, snapshot=None, source="Studio", input_scope=None):
        self.service.local_python._mutation()
        validate("personal_id", body.get("operation_id"))
        if set(body) - {
            "operation_id",
            "preset_id",
            "version",
            "inputs",
            "configuration",
            "draft_id",
            "draft_revision",
        }:
            fail("Unsupported preset launch setting.")
        request_digest = digest({"body": body, "snapshot": snapshot, "source": source})
        with self.lock:
            prior = self.read("studio-operation/" + body["operation_id"])
            if prior:
                if prior["digest"] != request_digest:
                    fail("This launch key belongs to different inputs.", code="idempotency_conflict", status=409)
                return self.run(prior["id"])
            draft = None
            if body.get("draft_id"):
                saved_draft = self.draft(body["draft_id"])
                if saved_draft["revision"] != body.get("draft_revision"):
                    fail(
                        "The draft changed. Review it before testing this exact configuration.",
                        code="preset_draft_conflict",
                        status=409,
                    )
                draft = saved_draft["value"]
            snapshot = deepcopy(
                snapshot
                or self.snapshot(
                    body.get("preset_id") or body["draft_id"],
                    body.get("inputs", {}),
                    version=body.get("version"),
                    override=body.get("configuration"),
                    draft=draft,
                )
            )
            self.verify_snapshot(snapshot)
            entity = new_id()
            steps = (
                snapshot["config"].get("steps", [])
                if snapshot["config"]["kind"] == "workflow"
                else [snapshot["config"]]
            )
            run = {
                "id": entity,
                "kind": "preset",
                "name": snapshot["name"],
                "source": source,
                "snapshot": snapshot,
                "created_at": time.time(),
                "state": "queued",
                "end_confirmed": False,
                "steps": [
                    {
                        "id": s.get("id", "step"),
                        "operation_id": new_id(),
                        "state": "pending",
                        "child_id": None,
                        "end_confirmed": False,
                        "result": None,
                    }
                    for s in steps
                ],
                "usage": {"tokens": 0, "calls": 0},
                "effective_budgets": deepcopy(snapshot["config"]["budgets"]),
                "cancel_requested": False,
                "error": None,
            }
            snapshot["inputs"] = self.service.media.bind(
                snapshot["inputs"], input_scope or ("owner", self.store.owner_id), ("preset", entity)
            )
            with self.store.transaction() as c:
                self.write("studio-run/" + entity, run, c)
                self.write("studio-operation/" + body["operation_id"], {"id": entity, "digest": request_digest}, c)
            self.active.add(entity)
            self.service.scheduler.wake()
            return run

    def run(self, entity):
        validate("personal_id", entity)
        run = self.read("studio-run/" + entity)
        if not run:
            fail("The saved preset run was not found.", code="preset_run_missing", status=404)
        if run.get("end_confirmed"):
            changed = False
            steps = (
                run["snapshot"]["config"].get("steps", [])
                if run["snapshot"]["config"]["kind"] == "workflow"
                else [run["snapshot"]["config"]]
            )
            for saved, step in zip(run["steps"], steps):
                outcome = saved.get("provenance", {}).get("action_outcome", {})
                if step["kind"] == "agent" and saved.get("child_id") and "failed_calls" not in outcome:
                    saved.setdefault("provenance", {})["action_outcome"] = self.service.agents.status(
                        saved["child_id"]
                    )["action_outcome"]
                    changed = True
            if changed:
                if run["state"] in {"succeeded", "answer_completed_action_denied"} and any(
                    s.get("provenance", {}).get("action_outcome", {}).get("failed_calls") for s in run["steps"]
                ):
                    run["state"] = "answer_completed_action_failed"
                self.write("studio-run/" + entity, run)
        return run

    def history(self, entity=None):
        with self.store.transaction() as c:
            return [
                decode(r[0])
                for r in c.execute(
                    "SELECT body FROM experience WHERE id LIKE 'studio-run/%' AND (? IS NULL OR json_extract(body,'$.snapshot.preset_id')=?) ORDER BY rowid DESC LIMIT 100",
                    (entity, entity),
                )
            ]

    @staticmethod
    def result_text(result):
        if isinstance(result, str):
            return result
        if not isinstance(result, dict):
            return encode(result)
        if result.get("text") is not None:
            return result["text"]
        if result.get("markdown") is not None:
            return result["markdown"]
        if result.get("segments") is not None:
            return "\n".join(s["text"] for s in result["segments"])
        if result.get("pages") is not None:
            return "\n\n".join(p.get("markdown", p.get("text", "")) for p in result["pages"])
        fail("This step did not produce text. Choose a compatible output instead.", "bindings")

    def bound(self, step, run):
        values = run["snapshot"]["inputs"]
        result = {}
        for target, binding in step.get("bindings", {}).items():
            if "field" in binding:
                if binding["field"] in values:
                    result[target] = deepcopy(values[binding["field"]])
            elif "value" in binding:
                result[target] = deepcopy(binding["value"])
            else:
                spec = binding["step"]
                source = next(s for s in run["steps"] if s["id"] == spec["id"])
                output = spec.get("output", "text")
                result[target] = (
                    self.result_text(source["result"])
                    if output == "text"
                    else encode(source["result"])
                    if output == "json_text"
                    else deepcopy(
                        source["result"]
                        if output == "result"
                        else source["result"]["images"][0]
                        if output == "first_image"
                        else source["result"][output]
                    )
                )
                if output in {"image", "audio", "mask", "first_image"} and isinstance(result[target], dict):
                    result[target] = result[target].get("media", result[target])
                if output == "images" and isinstance(result[target], list):
                    result[target] = [v.get("media", v) if isinstance(v, dict) else v for v in result[target]]
        return result

    def _dispatch(self, run, step, saved):
        bound = self.bound(step, run)
        saved["actual_input"] = deepcopy(bound)
        kind = step["kind"]
        source = "Studio preset " + run["id"]

        def accepted(child, c=None):
            saved["child_id"] = child["id"]
            saved["state"] = "running"
            self.write("studio-run/" + run["id"], run, c)

        budgets = run.get("effective_budgets", run["snapshot"]["config"]["budgets"])
        remaining = budgets["tokens"] - run["usage"]["tokens"]
        if remaining <= 0:
            fail(
                "Preset total token budget reached. Completed results are kept; review the budget before an explicit retry.",
                code="preset_token_budget",
                status=429,
            )
        if kind == "native":
            request = {
                "operation_id": saved["operation_id"],
                "task": step["task"],
                "profile": step["profile"],
                "input": bound,
                "options": step.get("options", {}),
            }
            self.service.task_models.run(
                request,
                scope=("preset", run["id"]),
                source=source,
                limits={"max_total_tokens": remaining},
                on_accepted=accepted,
            )
        elif kind == "function":
            f = self.service.local_python.functions.get(step["entity"])
            if (f.get("model_access") or {}).get("tokens", 0) > remaining:
                fail(
                    "The remaining preset allowance cannot reserve this Function’s approved model budget. Increase the preset allowance or review a smaller Function version.",
                    code="preset_token_budget",
                    status=429,
                )
            if "function_arguments" not in saved:
                from .function_inputs import arguments_for

                args = arguments_for(f["input_schema"], bound)
                saved["function_arguments"] = self.service.media.bind(
                    args, ("preset", run["id"]), ("owner", self.store.owner_id)
                )
                if f.get("model_access"):
                    saved["model_plan"] = self.service.local_python.model_calls.plan(f, saved["function_arguments"])
                self.write("studio-run/" + run["id"], run)
            r = self.service.local_python.run(
                {
                    "operation_id": saved["operation_id"],
                    "solution_id": step["entity"],
                    "arguments": saved["function_arguments"],
                    "timeout_seconds": budgets["seconds"],
                    **({"model_plan_digest": saved["model_plan"]["digest"]} if saved.get("model_plan") else {}),
                },
                source=source,
            )
            accepted(r)
        elif kind == "agent":
            prompt_fields = run["snapshot"]["config"]["fields"]
            prompt_fields = prompt_fields + [
                {"id": k, "type": "multiline"} for k in bound if k not in {f["id"] for f in prompt_fields}
            ]
            prompt = render_template(
                step.get("prompt", "{{task}}"), {**run["snapshot"]["inputs"], **bound}, prompt_fields
            )
            if "agent_media" not in saved:
                saved["agent_media"] = self.service.media.bind(
                    bound.get("media", []), ("preset", run["id"]), ("owner", self.store.owner_id)
                )
                self.write("studio-run/" + run["id"], run)
            approved = self.service.agents.get(step["entity"])["definition"]["budgets"]

            def accepted_agent(child, c):
                child["budgets"]["tokens"] = min(approved["tokens"], remaining)
                child["budgets"]["seconds"] = min(approved["seconds"], budgets["seconds"])
                self.service.agents._save(child, c)
                accepted(child, c)

            self.service.agents.start(
                {
                    "operation_id": saved["operation_id"],
                    "agent_id": step["entity"],
                    "prompt": prompt,
                    "media": saved["agent_media"],
                },
                on_accepted=accepted_agent,
                caller={"kind": "studio_preset", "run_id": run["id"], "step_id": saved["id"]},
            )
        else:
            from .chat_settings import checked_settings

            fields = run["snapshot"]["config"]["fields"]
            values = {**run["snapshot"]["inputs"], **bound}
            # A previous output is an explicit text binding, never code evaluation.
            template_fields = fields + [
                {"id": k, "type": "multiline"} for k in bound if k not in {f["id"] for f in fields}
            ]
            prompt = render_template(step.get("prompt", ""), values, template_fields)
            saved["actual_input"] = {"prompt": prompt}
            settings = checked_settings(step.get("settings", {}), self.service.chats._profile(step["profile"]), "local")
            if not saved.get("chat_id"):
                system = render_template(step.get("system_prompt", ""), values, template_fields)
                if step.get("output_format") == "json":
                    system += "\nRequired output protocol: return one valid JSON value, with no code fence or surrounding commentary."
                elif step.get("output_format") == "text":
                    system += "\nOutput format: plain text."
                chat = self.service.chats.create(
                    {
                        "backend": "local",
                        "model": step["profile"],
                        "system_prompt": system,
                        "context_window": settings["context_tokens"],
                    }
                )
                saved["chat_id"] = chat["id"]
                self.write("studio-run/" + run["id"], run)
                # Store exactly the accepted settings; normal Chat runtime planning
                # still enforces admission and consent on dispatch.
                with self.service.chats.lock:
                    stored = self.service.chats._read(chat["id"])
                    stored["settings"] = settings
                    stored["context_window"] = settings["context_tokens"]
                    self.service.chats._save(stored)
            chat = self.service.chats.get(saved["chat_id"])
            if not chat["messages"]:
                chat = self.service.chats.send(chat["id"], {"text": prompt}, token_limit=remaining)
            saved["child_id"] = chat["id"]
            saved["state"] = "running"
            self.write("studio-run/" + run["id"], run)

    def _status(self, kind, saved, step=None):
        if kind == "native":
            return self.service.task_models.status(saved["child_id"])
        if kind == "function":
            r = self.service.local_python.task(saved["child_id"])
            schema = self.service.local_python.functions.get(step["entity"]).get("output_schema") if step else None
            if (
                r.get("state") == "succeeded"
                and r.get("exit_confirmed")
                and schema is not None
                and not valid_value(schema, r.get("result"))
            ):
                r = {
                    **r,
                    "state": "failed",
                    "error": "The Function result did not match its declared output schema. Completed child output is preserved; dependent steps were not dispatched.",
                }
            return {
                **r,
                "end_confirmed": r.get("exit_confirmed", False),
                "usage": {"tokens": r.get("model_usage", {}).get("tokens", 0)},
            }
        if kind == "agent":
            child = self.service.agents.status(saved["child_id"])
            return {**child, "result": child["answer"]}
        chat = self.service.chats.get(saved.get("chat_id") or saved["child_id"])
        last = next((m for m in reversed(chat["messages"]) if m["role"] == "assistant"), {})
        known = last.get("usage_confirmed", bool(last.get("input_tokens") or last.get("output_tokens")))
        dispatched = last.get("native_dispatch_started", bool(last.get("content")))
        reserved = last.get(
            "token_reservation", chat.get("context", {}).get("used", 0) + chat.get("settings", {}).get("max_tokens", 0)
        )
        confirmed = last.get("input_tokens", 0) + last.get("output_tokens", 0)
        charged = confirmed if known else 0 if last.get("end_confirmed") and not dispatched else reserved
        result = {
            **last,
            "id": chat["id"],
            "state": last.get("state", "queued"),
            "end_confirmed": bool(last.get("end_confirmed")),
            "result": last.get("content", ""),
            "usage": {
                "tokens": charged,
                "estimated_tokens": 0 if known else charged,
                "input_tokens": last.get("input_tokens", 0) if known else 0,
                "output_tokens": last.get("output_tokens", 0) if known else 0,
            },
            "profile_id": chat["model"],
            "profile_revision": last.get("model_revision"),
        }
        if result["state"] == "succeeded" and step and step.get("output_format") == "json":
            import json

            try:
                result["result"] = json.loads(result["result"])
            except ValueError:
                result.update(
                    state="failed",
                    error="The model output did not match the selected JSON format. Its text is preserved in the child chat; review the template or explicitly retry.",
                )
        return result

    def cancel(self, entity):
        with self.lock:
            run = self.run(entity)
            if run["end_confirmed"]:
                return run
            run["cancel_requested"] = True
            run["state"] = "cancelling"
            self.write("studio-run/" + entity, run)
            steps = (
                run["snapshot"]["config"].get("steps", [])
                if run["snapshot"]["config"]["kind"] == "workflow"
                else [run["snapshot"]["config"]]
            )
            for saved, step in zip(run["steps"], steps):
                if saved["child_id"] and not saved["end_confirmed"]:
                    kind = step["kind"]
                    controller = (
                        self.service.task_models
                        if kind == "native"
                        else self.service.local_python
                        if kind == "function"
                        else self.service.agents
                        if kind == "agent"
                        else self.service.chats
                    )
                    (controller.stop if kind == "text" else controller.cancel)(saved["child_id"])
            return run

    def retry(self, entity, body):
        # Explicitly retry only a failed END step; successful effects stay pinned.
        with self.lock:
            run = self.run(entity)
            if not run["end_confirmed"] or run["state"] == "succeeded":
                fail("Wait for END before retrying an unsuccessful step.", code="preset_retry_unavailable", status=409)
            index = next((i for i, s in enumerate(run["steps"]) if s["state"] != "succeeded"), None)
            if index is None:
                fail("All steps are complete.")
            self.verify_snapshot(run["snapshot"])
            saved = run["steps"][index]
            saved.setdefault("attempts", []).append({k: deepcopy(v) for k, v in saved.items() if k != "attempts"})
            for key in ("media", "owner_results", "provenance", "actual_input", "error", "queue_reason", "model_plan"):
                saved.pop(key, None)
            saved.update(operation_id=new_id(), state="pending", child_id=None, end_confirmed=False, result=None)
            saved.pop("chat_id", None)
            saved.pop("settled", None)
            saved.pop("dispatch_counted", None)
            if body.get("budgets"):
                candidate = deepcopy(run["snapshot"]["config"])
                candidate["budgets"] = body["budgets"]
                self.checked(candidate)
                if (
                    candidate["budgets"]["tokens"] <= run["usage"]["tokens"]
                    or candidate["budgets"]["calls"] <= run["usage"]["calls"]
                ):
                    fail("The reviewed limits need room for the next step. Completed usage stays charged.")
                run.setdefault("budget_reviews", []).append(
                    {
                        "previous": deepcopy(run.get("effective_budgets", run["snapshot"]["config"]["budgets"])),
                        "accepted": deepcopy(body["budgets"]),
                        "at": time.time(),
                    }
                )
                run["effective_budgets"] = deepcopy(body["budgets"])
            run.update(
                state="queued", end_confirmed=False, cancel_requested=False, error=None, attempt_started_at=time.time()
            )
            self.write("studio-run/" + entity, run)
            self.active.add(entity)
            self.service.scheduler.wake()
            return run

    def tick(self):
        if getattr(self.service, "_closing", False) or not self.active:
            return
        with self.lock:
            for entity in tuple(self.active):
                run = self.run(entity)
                config = run["snapshot"]["config"]
                budgets = run.get("effective_budgets", config["budgets"])
                steps = config.get("steps", []) if config["kind"] == "workflow" else [config]
                index = next(
                    (i for i, s in enumerate(run["steps"]) if s["state"] != "succeeded" or not s.get("end_confirmed")),
                    None,
                )
                if index is None:
                    run.update(
                        state="answer_completed_action_failed"
                        if any(
                            s.get("provenance", {}).get("action_outcome", {}).get("failed_calls") for s in run["steps"]
                        )
                        else "answer_completed_action_denied"
                        if any(
                            s.get("provenance", {}).get("action_outcome", {}).get("denied_calls") for s in run["steps"]
                        )
                        else "succeeded",
                        end_confirmed=True,
                        finished_at=time.time(),
                    )
                else:
                    saved = run["steps"][index]
                    step = steps[index]
                    expired = time.time() - run.get("attempt_started_at", run["created_at"]) > budgets["seconds"]
                    if expired and not run["cancel_requested"]:
                        self.cancel(entity)
                        run = self.run(entity)
                        saved = run["steps"][index]
                        run["error"] = "Preset wall time budget reached. Completed results are kept."
                    try:
                        if not saved["child_id"] and not run["cancel_requested"]:
                            if run["usage"]["calls"] >= budgets["calls"]:
                                fail(
                                    "Preset call budget reached. Review the call allowance; completed effects are kept.",
                                    code="preset_call_budget",
                                    status=429,
                                )
                            self.verify_snapshot(run["snapshot"])
                            if not saved.get("dispatch_counted"):
                                run["usage"]["calls"] += 1
                                saved["dispatch_counted"] = True
                                self.write("studio-run/" + entity, run)
                            self._dispatch(run, step, saved)
                        if saved["child_id"]:
                            child = self._status(step["kind"], saved, step)
                            saved.update(
                                state=child["state"],
                                end_confirmed=child.get("end_confirmed", False),
                                queue_reason=child.get("queue_reason"),
                                error=child.get("error"),
                                result=child.get("result", child.get("answer")),
                                owner_results=child.get("owner_results", []),
                                provenance={
                                    k: child[k]
                                    for k in (
                                        "profile_id",
                                        "profile_title",
                                        "profile_revision",
                                        "placement",
                                        "accelerator",
                                        "model_license",
                                        "model_profile",
                                        "model_revision",
                                        "usage",
                                        "action_outcome",
                                        "options",
                                        "timings",
                                        "completed_units",
                                        "total_units",
                                        "queue_position",
                                    )
                                    if k in child
                                },
                            )
                            run["active_token_reserve"] = (
                                0 if saved["end_confirmed"] else child.get("usage", {}).get("tokens", 0)
                            )
                            if saved["end_confirmed"]:
                                # Charge once, after END; child controllers retain all
                                # resource holds and unconfirmed runtime reservations.
                                if not saved.get("settled"):
                                    if step["kind"] == "native" and saved["result"] is not None:
                                        saved["result"] = self.service.media.bind(
                                            saved["result"], ("task", saved["child_id"]), ("preset", run["id"])
                                        )
                                        from .task_models import TaskModels

                                        saved["media"] = [
                                            self.service.media.metadata(ref, ("preset", run["id"]))
                                            for ref in dict.fromkeys(TaskModels._refs(saved["result"]))
                                        ]
                                    run["usage"]["tokens"] += child.get("usage", {}).get("tokens", 0)
                                    run["usage"]["estimated_tokens"] = run["usage"].get(
                                        "estimated_tokens", 0
                                    ) + child.get("usage", {}).get("estimated_tokens", 0)
                                    saved["settled"] = True
                                if saved["state"] != "succeeded":
                                    run.update(
                                        state="cancelled" if run["cancel_requested"] else "failed",
                                        end_confirmed=True,
                                        error=child.get("error")
                                        or "The step did not complete. Review its saved result and exact child trace before retrying.",
                                    )
                        elif run["cancel_requested"]:
                            run.update(state="cancelled", end_confirmed=True)
                        run["state"] = run["state"] if run["end_confirmed"] or run["cancel_requested"] else "running"
                    except PythonFailure as error:
                        # A dispatch refusal has no child; an accepted child's END
                        # must still be obtained from its existing controller.
                        run["error"] = error.public_message
                        run["error_code"] = error.code
                        if not saved["child_id"]:
                            saved.update(state="failed", end_confirmed=True)
                            run.update(state="failed", end_confirmed=True)
                    if run["cancel_requested"] and saved.get("end_confirmed"):
                        run.update(state="cancelled", end_confirmed=True)
                if run["end_confirmed"]:
                    run["duration_seconds"] = time.time() - run["created_at"]
                self.write("studio-run/" + entity, run)
                if run["end_confirmed"]:
                    self.active.discard(entity)

    def export(self, entities):
        if not isinstance(entities, list):
            fail("Select presets to export.")
        for entity in entities:
            validate("personal_id", entity)

        def safe(value):
            if isinstance(value, str):
                if value.startswith(("media:", "/", "file:", "~/", "Bearer ")):
                    return None
                return re.sub(
                    "(?<![:\\w])(?:/(?:Users|home|private|var|tmp|Volumes)/[^\\s\"'<>,;]+|[A-Za-z]:[\\\\/][^\\s\"'<>,;]+)",
                    "[local path omitted]",
                    value,
                )
            if isinstance(value, list):
                return [safe(v) for v in value]
            if isinstance(value, dict):
                result = {}
                for key, child in value.items():
                    if key.lower() in {
                        "token",
                        "api_key",
                        "password",
                        "secret",
                        "grant",
                        "grants",
                        "path",
                        "authorization",
                    }:
                        continue
                    if key == "default" and re.search(
                        r"(token|api_?key|password|secret|authorization)", str(value.get("id", "")), re.I
                    ):
                        continue
                    cleaned = safe(child)
                    if key == "default" and cleaned is None:
                        continue
                    result[key] = cleaned
                return result
            return value

        cards = [self.get(e) for e in entities]
        dependencies = {}
        for card in cards:
            config = card["config"]
            steps = config.get("steps", []) if config["kind"] == "workflow" else [config]
            for step in steps:
                kind = "model" if step["kind"] in {"text", "native"} else step["kind"]
                entity = step.get("profile", "auto") if kind == "model" else step["entity"]
                if entity == "auto":
                    continue
                key = kind + ":" + entity
                try:
                    dependency = (
                        self.service.local_ai.profile(entity)
                        if kind == "model"
                        else (self.service.agents if kind == "agent" else self.service.local_python.functions).get(
                            entity
                        )
                    )
                    dependencies[key] = {
                        "kind": kind,
                        "id": entity,
                        "name": dependency.get("title", dependency.get("name", entity)),
                        **{
                            k: dependency[k]
                            for k in ("revision", "version", "source_digest", "execution_digest", "definition_digest")
                            if k in dependency
                        },
                    }
                except PythonFailure as error:
                    if error.status != 404:
                        raise
                    dependencies[key] = {"kind": kind, "id": entity, "state": "unavailable"}
        return {
            "format": "splime-studio-presets",
            "schema_version": 1,
            "presets": [safe({k: card[k] for k in ("name", "description", "tags", "config")}) for card in cards],
            "dependencies": list(dependencies.values()),
            "notice": "Configuration only. No inputs, files, weights, credentials or grants. Function/Agent dependencies must be mapped and approved on the destination.",
        }

    def import_manifest(self, body, *, commit=False):
        manifest = body.get("manifest", {})
        if (
            manifest.get("format") != "splime-studio-presets"
            or manifest.get("schema_version") != 1
            or not isinstance(manifest.get("presets"), list)
        ):
            fail("Choose a supported versioned Studio manifest.")
        mapping = body.get("models", {})
        dependencies = body.get("dependencies", {})
        items = []
        missing = []
        requirements = []
        for raw in manifest["presets"]:
            value = deepcopy(raw)
            config = value["config"]
            steps = config.get("steps", []) if config["kind"] == "workflow" else [config]
            for step in steps:
                if step["kind"] in {"native", "text"}:
                    profile = step.get("profile", "auto")
                    step["profile"] = mapping.get(profile, profile)
                    if step["profile"] != "auto":
                        task = "chat" if step["kind"] == "text" else step["task"]
                        try:
                            candidate = self.service.local_ai.profile(step["profile"])
                            if task not in candidate["tasks"]:
                                fail(
                                    "The selected mapping does not support " + task + ". Choose a compatible model.",
                                    "profile",
                                )
                            requirements.append(
                                {
                                    "kind": "model",
                                    "source_id": profile,
                                    "selected_id": candidate["id"],
                                    "name": candidate["title"],
                                    "revision": candidate["revision"],
                                    "state": self.service.local_ai.model(candidate["id"])["state"],
                                }
                            )
                        except PythonFailure as error:
                            if error.status != 404:
                                raise
                            missing.append({"kind": "model", "id": profile, "tasks": [task]})
                else:
                    original = step["entity"]
                    step["entity"] = dependencies.get(original, original)
                    try:
                        candidate = (
                            self.service.agents if step["kind"] == "agent" else self.service.local_python.functions
                        ).get(step["entity"])
                        requirements.append(
                            {
                                "kind": step["kind"],
                                "source_id": original,
                                "selected_id": candidate["id"],
                                "name": candidate["name"],
                                "version": candidate["version"],
                                "state": candidate["state"],
                            }
                        )
                    except PythonFailure as error:
                        if error.status != 404:
                            raise
                        missing.append({"kind": step["kind"], "id": original})
            self.checked(config)
            items.append(value)
        # A dependency shared by several cards has one mapping, with every
        # required operation retained for compatibility review.
        unique_missing = {}
        for dependency in missing:
            key = (dependency["kind"], dependency["id"])
            if key not in unique_missing:
                unique_missing[key] = dependency
            elif dependency.get("tasks"):
                unique_missing[key]["tasks"] = list(
                    dict.fromkeys(unique_missing[key].get("tasks", []) + dependency["tasks"])
                )
        missing = list(unique_missing.values())
        requirements = list({(r["kind"], r["source_id"], r["selected_id"]): r for r in requirements}.values())
        if commit:
            # Import saves configuration only, including Needs setup cards.
            return {
                "items": [self.save({**v, "expected_revision": 0}) for v in items],
                "missing": missing,
                "requirements": requirements,
                "executed": False,
            }
        return {
            "items": items,
            "missing": missing,
            "requirements": requirements,
            "source_dependencies": manifest.get("dependencies", []),
            "executed": False,
        }

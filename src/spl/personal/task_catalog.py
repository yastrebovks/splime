"""Catalog v2 and the compatibility projection used by existing chat runtimes."""

from copy import deepcopy
from importlib.resources import files
import json
from .search import SearchIndex, synonyms
from .task_contracts import contracts


def profile_v2(profile):
    p = deepcopy(profile)
    task = "text.embed" if p.get("kind") == "embedding" else "chat"
    p.setdefault("tasks", {task: {}})
    p.setdefault("publisher", p.get("title", "").split("/")[0])
    imported = p.get("origin") == "imported"
    if imported:
        p.setdefault("description_short", "Imported model · description not provided by the catalog")
    p.setdefault("description_short", "")
    p.setdefault("description", p["description_short"])
    p.setdefault("good_for", [])
    if imported and p.get("kind") == "task":
        names = {
            "image.generate": "Image generation",
            "image.edit": "Reference editing and protected-area masks",
            "image.upscale": "Image upscaling",
            "image.remove_background": "Transparent cutouts",
            "asr.transcribe": "Speech transcription",
            "audio.diarize": "Speaker turns",
            "ocr.document": "Document text",
            "vision.describe": "Image description",
            "tts.speak": "Speech synthesis",
            "text.rerank": "Document relevance",
        }
        p["good_for"] = [names.get(task, task) for task in p["tasks"]]
    p.setdefault("limitations", ["Not measured on this computer."])
    p.setdefault("modalities", {"input": ["text"], "output": ["vector" if task == "text.embed" else "text"]})
    if isinstance(p.get("license"), str):
        p["license"] = {
            "name": p["license"],
            "url": p.get("license_url"),
            "commercial": "conditional" if imported else "allowed",
            "attribution_required": False,
            "gated": False,
            "summary": "Owner supplied license label. Review the source terms; license and ancestry have not been verified by the catalog."
            if imported
            else "See the pinned publisher license.",
        }
    if isinstance(p.get("languages"), list):
        p["languages"] = {
            "codes": p["languages"],
            "evidence": p.get("language_evidence", p.get("source")),
            "note": p.get("language_note", "Publisher claim; not qualified by splime."),
        }
    p.setdefault("engine", {"id": "llama.cpp", "min_release": "b12722", "mode": "resident"})
    p.setdefault("components", [{"role": "weights", **f} for f in p.get("files", [])])
    p.setdefault("risk", {"weights": "data", "engine_tier": "A"})
    p.setdefault("aliases", [p.get("id", ""), p.get("family", "")])
    p.setdefault("recommended_rank", {"8gb": 10, "16gb": 10, "32gb": 10, "64gb+": 10})
    p.setdefault("qualification", "NOT_RUN")
    p.setdefault("acceleration", {"metal": True, "cuda": True, "vulkan": True, "cpu": True})
    p.setdefault("placement", {"docker": {"cpu": True, "cuda": True}, "host": deepcopy(p["acceleration"])})
    return p


def compatible_profile(profile):
    p = profile_v2(profile)
    p["license_details"] = p["license"]
    p["license"] = p["license"]["name"]
    p["license_url"] = p["license_details"].get("url")
    p["language_details"] = p["languages"]
    p["languages"] = p["languages"]["codes"]
    p.setdefault(
        "files",
        [
            {k: v for k, v in c.items() if k not in ("role", "optional")}
            for c in p["components"]
            if not c.get("optional")
        ],
    )
    p.setdefault("bytes", sum(f["bytes"] for f in p["files"]))
    p.setdefault(
        "kind", "embedding" if set(p["tasks"]) == {"text.embed"} else "chat" if "chat" in p["tasks"] else "task"
    )
    return p


def load_catalog(value=None):
    raw = (
        deepcopy(value)
        if value is not None
        else json.loads(files("spl.personal").joinpath("local-ai-catalog.json").read_text())
    )
    if raw.get("schema_version") not in (1, 2):
        raise ValueError("Unsupported local model catalog version.")
    raw["profiles"] = [compatible_profile(p) for p in raw["profiles"]]
    return raw


def model_document(profile):
    tasks = list(profile["tasks"])
    state = profile.get("state", "not_downloaded")
    fit = profile.get("fit", {})
    status = fit.get("capacity", {}).get("status", fit.get("status", ""))
    fits = (
        "wont_fit"
        if "Won't fit" in status
        else "tight"
        if "Tight" in status
        else "fits"
        if "Fits" in status
        else "unknown"
    )
    license = profile.get("license_details", {})
    commercial = license.get("commercial", "allowed")
    label = str(profile.get("license", "")).lower()
    license_facets = [
        "commercial" if commercial == "allowed" else "conditional" if commercial == "conditional" else "non-commercial"
    ]
    families = [name for name in ("apache", "mit", "bsd", "cc") if name in label]
    if not families:
        families = [
            "qwen-research"
            if "qwen" in label
            else "flux-kommunity"
            if "kommunity" in label
            else "flux-non-commercial"
            if "flux" in label
            else "other-terms"
        ]
    license_facets += families
    languages = profile.get("languages", [])
    language_codes = []
    from .search import LANGUAGES
    from .search.normalize import normalize
    import re

    for language in languages:
        if re.fullmatch(r"[a-z]{2,3}(?:-[a-zA-Z0-9]{2,8})*", language):
            language_codes.append(language.split("-")[0])
        elif "languages" in language or "language tags" in language:
            language_codes.append("multilingual")
        for code, names in LANGUAGES.items():
            if any(normalize(name) in normalize(language).split() for name in names):
                language_codes.append(code)
    language_codes = list(dict.fromkeys(language_codes))
    qualified = profile.get("qualification")
    measured = (
        isinstance(qualified, dict) and not qualified.get("stale") and qualified.get("status") not in ("NOT_RUN", None)
    )
    size = profile.get("bytes", 0)
    return {
        "id": profile["id"],
        "kind": "model_profile",
        "title": profile["title"],
        "aliases": profile.get("aliases", []),
        # A query may map "coding" to Chat without advertising every chat
        # model as a coding specialist. Specialties come from that model's
        # own aliases/description, rather than shared routing synonyms.
        "task_names": [
            s
            for task in tasks
            for s in (
                ["chat", "assistant", "llm", "чат", "ассистент", "разговор"]
                if task == "chat"
                else synonyms().get(task, [])
            )
        ],
        "description": profile.get("description", "") + " " + " ".join(profile.get("good_for", [])),
        "publisher": profile.get("publisher", ""),
        "languages": languages,
        "bytes": size,
        "profile": profile,
        "url": "#library/models?model=" + profile["id"],
        "subtitle": profile.get("description_short", ""),
        "recommended": bool(profile.get("recommended")),
        "badges": [state, "Measured on this computer" if measured else "Not measured"],
        "facets": {
            "task": tasks,
            "status": [state, "downloaded"] if state in ("ready", "in_cache", "needs_setup") else [state],
            "fit": fits,
            "license": license_facets,
            "language": language_codes,
            "verified": "qualified" if measured else "not_measured",
            "accelerator": [k for k, v in profile.get("acceleration", {}).items() if v],
            "placement": list(profile.get("placement", {})),
            "size": "under_1gb" if size < 1e9 else "1_5gb" if size < 5e9 else "5_20gb" if size < 20e9 else "over_20gb",
        },
    }


def action_documents():
    names = synonyms()
    return [
        {
            "id": "task:" + task,
            "kind": "task",
            "title": schema["title"],
            "aliases": names.get(task, []),
            "description": schema["title"],
            "task_names": [task],
            "url": (
                "#studio/" + task
                if task
                in {
                    "asr.transcribe",
                    "audio.diarize",
                    "ocr.document",
                    "vision.describe",
                    "tts.speak",
                    "image.remove_background",
                    "image.generate",
                    "image.edit",
                    "image.upscale",
                    "text.rerank",
                }
                else "#library/models?task=" + task
            ),
            "facets": {"task": [task]},
        }
        for task, schema in contracts().items()
        if task not in ("chat", "text.embed")
    ]


class PersonalSearch:
    """Rebuild on mutations. Reading an idle UI starts no timer or monitor."""

    def __init__(self, service):
        self.service = service
        self.index = None
        self.signature = None
        self.dirty = True
        from .search.semantic import SemanticSearch

        self.semantic = SemanticSearch(service)

    def close(self):
        self.semantic.close()

    def invalidate(self):
        self.dirty = True

    def _index(self):
        if getattr(self.service, "studio", None):
            self.service.studio.ensure_builtins()
        with self.service.store.transaction() as conn:
            signature = conn.total_changes
        signature = (signature, self.service.host.policy()["revision"], self.service.local_ai.digest)
        if self.index is None or self.dirty or signature != self.signature:
            documents = (
                [d for d in action_documents() if d["kind"] != "task"]
                if getattr(self.service, "studio", None)
                else action_documents()
            ) + [model_document(p) for p in self.service.local_ai.catalog()["profiles"]]
            if getattr(self.service, "studio", None):
                with self.service.store.transaction() as c:
                    for row in c.execute(
                        "SELECT json_extract(body,'$.id'),json_extract(body,'$.name'),json_extract(body,'$.description'),json_extract(body,'$.builtin') FROM experience WHERE id LIKE 'studio-preset/%' AND coalesce(json_extract(body,'$.archived'),0)=0"
                    ):
                        documents.append(
                            {
                                "id": "preset:" + row[0],
                                "kind": "studio_action",
                                "title": row[1],
                                "description": row[2],
                                "aliases": synonyms().get(row[3], []),
                                "url": "#studio/preset/" + row[0],
                                "facets": {"task": [row[3]]} if row[3] else {},
                            }
                        )
            for kind, path in (("function", "functions"), ("agent", "agents")):
                rows = self.service.local_python.list("solutions") if kind == "function" else self.service.agents.list()
                for row in rows:
                    documents.append(
                        {
                            "id": kind + ":" + row["id"],
                            "kind": kind,
                            "title": row.get("name", row.get("entrypoint", "Function")),
                            "description": row.get("description", ""),
                            "url": "#" + ("function/" if kind == "function" else "agent/") + row["id"],
                            "facets": {},
                        }
                    )
            for recipe in self.service.recipes.list():
                documents.append(
                    {
                        "id": "recipe:" + recipe["id"],
                        "kind": "recipe",
                        "title": recipe["name"],
                        "description": recipe["description"],
                        "url": "#library/recipes",
                        "facets": {"task": recipe["tasks"]},
                    }
                )
            for run in self.service.task_models.list()[:20]:
                documents.append(
                    {
                        "id": "recent:" + run["id"],
                        "kind": "recent_task",
                        "title": run["name"],
                        "description": run["profile_id"] + " " + run["state"],
                        "url": "#studio/" + run["task"] + "?run=" + run["id"],
                        "facets": {"task": [run["task"]]},
                    }
                )
            for page, title in (
                ("general", "General"),
                ("resources", "Resources"),
                ("runtimes", "Model runtimes"),
                ("integrations", "Integrations"),
            ):
                documents.append(
                    {
                        "id": "settings:" + page,
                        "kind": "settings_page",
                        "title": title,
                        "url": ("#settings/advanced/runtimes" if page == "runtimes" else "#settings/" + page),
                        "facets": {},
                    }
                )
            for page, title, aliases in [
                ("tasks", "Tasks", ["history", "история", "задачи"]),
                (
                    "tasks/scheduled",
                    "Scheduled / Schedules",
                    ["schedule", "schedules", "scheduled", "расписание", "расписания", "запланированные"],
                ),
                ("settings/advanced", "Advanced VM", ["advanced", "виртуальная машина"]),
                ("settings/context", "Context", ["контекст"]),
                ("settings/diagnostics", "Diagnostics", ["диагностика"]),
            ]:
                documents.append(
                    {
                        "id": "page:" + page,
                        "kind": "settings_page",
                        "title": title,
                        "aliases": aliases,
                        "url": "#" + page,
                        "facets": {},
                    }
                )
            self.index = SearchIndex(documents)
            self.signature = signature
            self.dirty = False
        return self.index

    def search(self, q="", **options):
        index = self._index()
        scores = (
            self.semantic.scores(index, q, self.service.experience.preferences())
            if options.get("sort", "best_match") == "best_match"
            else None
        )
        return index.search(q, semantic_scores=scores, **options)

    def catalog(self, query):
        allowed = {
            "q",
            "task",
            "fit",
            "placement",
            "license",
            "language",
            "size",
            "status",
            "verified",
            "sort",
            "model",
            "run_on",
            "context_tokens",
            "ignore",
        }
        if set(query) - allowed:
            raise ValueError("Unknown catalog facet.")
        facets = {
            k: v.split(",")
            for k, v in query.items()
            if k not in {"q", "sort", "model", "run_on", "context_tokens", "ignore"} and v
        }
        ignored = set(query.get("ignore", "").split(",")) - {""}
        if ignored - {
            "task",
            "language",
            "license",
            "accelerator",
            "status",
            "fit",
            "max_bytes",
            "exclude_accelerator",
        }:
            raise ValueError("Unknown recognized facet.")
        sort = {"size_asc": "smallest", "size_desc": "largest"}.get(query.get("sort"), query.get("sort", "best_match"))
        configuration = None
        if "run_on" in query or "context_tokens" in query:
            from .local_python.service import PythonFailure

            try:
                context = int(
                    query.get("context_tokens", self.service.host.policy()["limits"].get("model_context_tokens", 4096))
                )
            except (TypeError, ValueError):
                raise PythonFailure("invalid_chat_settings", 422, "Choose an integer context size.") from None
            configuration = {"run_on": query.get("run_on", "auto"), "context_tokens": context, "gpu_layers": -1}
        target = query.get("placement") if query.get("placement") in {"host", "docker"} else None
        arguments = {
            **({"configuration": configuration} if configuration else {}),
            **({"placement": target} if target else {}),
        }
        base = self.service.local_ai.catalog(**arguments)
        if query.get("model"):
            from .model_details import details

            base = {
                **base,
                "profiles": [details(self.service, p) if p["id"] == query["model"] else p for p in base["profiles"]],
            }
        # A catalog response uses one readiness/configuration snapshot for its
        # cards, facets and search-model selector. The shared palette index may
        # have been built while an asynchronous setup was still finishing.
        profiles = {p["id"]: p for p in base["profiles"]}
        documents = []
        for profile in base["profiles"]:
            document = model_document(profile)
            document.pop("profile")
            documents.append(document)
        index = SearchIndex(documents)
        scores = (
            self.semantic.scores(index, query.get("q", ""), self.service.experience.preferences())
            if sort == "best_match"
            else None
        )
        result = index.search(
            query.get("q", ""),
            scope="models",
            facets=facets,
            limit=100,
            sort=sort,
            semantic_scores=scores,
            ignore_parsed=ignored,
        )
        return {
            **base,
            "digest": self.service.local_ai.digest,
            "profiles": [{**profiles[d["id"]], "search_matched": d["matched"]} for d in result["results"]],
            "semantic_profiles": [
                {"id": p["id"], "title": p["title"]}
                for p in base["profiles"]
                if p["kind"] == "embedding" and p["state"] == "ready"
            ],
            **{k: result[k] for k in ("query", "parsed_facets", "facet_counts", "total")},
        }


def accepts_options(profile, task, options, input=None):
    """Eligibility before an Auto choice is pinned; never switches a live run."""
    if task not in profile["tasks"]:
        return False
    if task in {"asr.transcribe", "tts.speak"}:
        language = options.get("language", "auto")
        if language != "auto" and language not in profile.get("languages", []):
            return False
    if (
        task == "asr.transcribe"
        and profile["engine"]["id"] == "sherpa-onnx"
        and (options.get("glossary") or options.get("vad") is False)
    ):
        return False
    if task == "tts.speak":
        from .task_speech import readable_text
        from .task_speech_text import compatible, SpeechTextError

        try:
            compatible(profile, readable_text((input or {}).get("text", "")), options)
        except SpeechTextError:
            return False
    if (
        task == "tts.speak"
        and options.get("voice")
        and options["voice"] not in {v["id"] for v in profile["tasks"][task].get("voices", [])}
    ):
        return False
    if task in {"image.generate", "image.edit"}:
        spec = profile["tasks"][task]
        if options.get("steps") and options["steps"] > spec.get("max_steps", 100):
            return False
        if task == "image.generate":
            if (input or {}).get("negative_prompt") and not spec.get("negative_prompt"):
                return False
            low, high = spec.get("guidance_range", [1, 1])
            guidance = options.get("guidance")
            if guidance is not None and not low <= guidance <= high:
                return False
    return True


def recommendations(profiles, memory_bytes, *, ready_only=False, commercial_only=False):
    result = {}
    for profile in profiles:
        if ready_only and profile.get("state") != "ready":
            continue
        if commercial_only and profile.get("license_details", {}).get("commercial") != "allowed":
            continue
        fit = profile.get("fit", {}).get("capacity", {}).get("status", profile.get("fit", {}).get("status", ""))
        if fit not in ("Fits on this computer", "Fits in this Docker VM", "Fits", "fits"):
            continue
        memory = profile.get("fit", {}).get("memory_class_bytes", memory_bytes)
        tier = "8gb" if memory < 16 << 30 else "16gb" if memory < 32 << 30 else "32gb" if memory < 64 << 30 else "64gb+"
        for task in profile["tasks"]:
            if ready_only and task not in profile.get("ready_tasks", profile["tasks"]):
                continue
            q = profile.get("qualification")
            rank = (
                profile.get("recommended_rank", {}).get(tier, 100),
                0
                if profile.get("state") == "ready"
                else 1
                if profile.get("state") in ("in_cache", "needs_setup")
                else 2,
                0 if isinstance(q, dict) and not q.get("stale") else 1,
                profile.get("bytes", 0),
                0 if profile.get("license_details", {}).get("commercial") == "allowed" else 1,
                profile["id"],
            )
            if task not in result or rank < result[task][0]:
                result[task] = (rank, profile["id"])
    return {task: item[1] for task, item in result.items()}


def ready_candidates(service):
    """Lock-free metadata projection for callers already holding registry locks.

    This grants no execution right. Task acceptance rechecks the exact model,
    revision, placement consent and media capability after pinning.
    """
    from spl.hardware import hardware
    from .local_ai import estimate, runtime_profile

    root = service.local_ai
    host = hardware()
    limits = service.host.policy()["limits"]
    result = []
    for profile in root.all_profiles():
        data = root.models.get(profile["id"], {})
        if data.get("state") != "ready" or not data.get("hash_verified"):
            continue
        placements = getattr(service, "placements", None)
        if data.get("placement_id") and placements:
            decision = placements.resolve(profile)
            if decision is None or decision["placement"] != data.get("placement", "host"):
                continue
        ready = [
            task
            for task in profile["tasks"]
            if profile["engine"]["id"] != "llama.cpp"
            or task not in {"vision.describe", "ocr.document"}
            or data.get("task_components", {}).get("projector")
        ]
        if profile.get("requires_task_qualification"):
            from .task_qualification import driver_identity

            manager = getattr(root, "qualifications", None)
            records = tuple(manager.jobs.values()) if manager else ()
            ready = [
                task
                for task in ready
                if any(
                    q.get("profile_id") == profile["id"]
                    and q.get("task") == task
                    and q.get("state") == "succeeded"
                    and q.get("end_confirmed")
                    and q.get("model_identity", {}).get("task_driver_identity") == driver_identity()
                    and q.get("runtime", {}).get("archive_sha256") == data.get("runtime_sha256")
                    for q in records
                )
            ]
            if not ready:
                continue
        fit = estimate(
            runtime_profile(profile, data),
            host,
            limits.get("model_context_tokens", 4096),
            limits.get("model_slots", 1),
            limits.get("gpu_use", "auto"),
            limits.get("gpu_device", -1),
        )
        # Pure metadata projection under Function/Agent locks. Execution still
        # uses the shared admission, including sustainable/Docker limits.
        ram = (fit.get("gpu") or {}).get("ram_bytes", fit["terms"]["resident_bytes"])
        if ram > limits["memory_cap_bytes"]:
            fit["status"] = "Won't fit"
            fit["capacity"]["status"] = "Won't fit on this computer"
        result.append({**profile, "state": "ready", "ready_tasks": ready, "fit": fit})
    return result, host["memory"]["total_bytes"]

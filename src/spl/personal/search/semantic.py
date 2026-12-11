"""Opt-in, deadline-bounded embeddings. No work or threads while disabled."""

from array import array
from collections import OrderedDict
import hashlib
import json
import math
import time
from threading import Event, Lock, Thread
from ..local_python.service import PythonFailure
from ..model_catalog import ModelError
from ..errors import PersonalError


def description(doc):
    # Catalog metadata only. Never include source code, arguments, or media.
    return "\n".join(str(doc.get(k, "") or "") for k in ("title", "description", "subtitle"))[:1800]


def vector(value):
    if (
        not isinstance(value, list)
        or len(value) != 1024
        or any(type(v) not in (int, float) or not math.isfinite(v) for v in value)
    ):
        raise ValueError("Invalid search embedding.")
    norm = math.sqrt(sum(v * v for v in value))
    if not norm:
        raise ValueError("Empty search embedding.")
    return array("f", (v / norm for v in value))


class SemanticSearch:
    def __init__(self, service):
        self.service = service
        self.lock = Lock()
        self.busy = Lock()
        self.cache = {}
        self.queries = OrderedDict()
        self.identity = None
        self.thread = None
        self.cancel = None
        self.closed = False

    def scores(self, index, query, preferences):
        if not preferences.get("semantic_search") or not query.strip() or self.closed:
            return None
        profile_id = preferences.get("semantic_profile")
        if not profile_id or not self.busy.acquire(blocking=False):
            return None
        deadline = time.monotonic() + 0.150
        done = Event()
        answer = []

        def work():
            entity = None
            root = self.service.local_ai

            def guard():
                if self.closed or time.monotonic() >= deadline:
                    raise PythonFailure(
                        "search_timeout", 409, "Search returned lexical results after its embedding deadline."
                    )
                current = self.service.experience.preferences()
                if not current.get("semantic_search") or current.get("semantic_profile") != profile_id:
                    raise PythonFailure("search_cancelled", 409, "Semantic search settings changed.")
                if root.model(profile_id)["state"] != "ready":
                    raise PythonFailure(
                        "model_not_ready", 409, "The search embedding model needs setup or placement review."
                    )

            def accepted(row):
                nonlocal entity
                entity = row["id"]
                self.cancel = lambda: root.cancel(entity)
                guard()

            try:
                guard()
                profile = root.profile(profile_id)
                if profile["kind"] != "embedding":
                    return
                # The worker may finish after the caller's deadline, but cannot
                # start inference or another batch after it.
                state = root.models.get(profile_id, {})
                if state.get("state") != "ready" or not state.get("hash_verified"):
                    return
                identity = (
                    root.digest,
                    profile_id,
                    profile["revision"],
                    json.dumps(profile.get("files", []), sort_keys=True),
                )
                documents = {
                    key: description(doc) for key, doc in index.documents.items() if doc["kind"] != "recent_task"
                }
                hashes = {key: hashlib.sha256(text.encode()).hexdigest() for key, text in documents.items()}
                with self.lock:
                    if self.identity != identity:
                        self.cache = {}
                        self.queries.clear()
                        self.identity = identity
                    # Models and the global palette expose different document
                    # sets. A narrower view must not evict the palette's cache.
                    for key, text_hash in hashes.items():
                        if key in self.cache and self.cache[key][0] != text_hash:
                            del self.cache[key]
                    missing = [key for key in documents if key not in self.cache]
                    q = self.queries.get(query)
                # One description per foreground request keeps useful progress
                # inside the same 150 ms deadline, including cache erasure and
                # END verification. Never extend the deadline to fill a batch.
                keys = missing[:1]
                texts = ([query] if q is None else []) + [documents[key] for key in keys]
                if texts:
                    guard()
                    row = root.embed_async(
                        {"profile_id": profile_id, "texts": texts},
                        queue_seconds=0.15,
                        request_label="Opt-in semantic search",
                        guard=guard,
                        on_accepted=accepted,
                        resident_only=not preferences.get("semantic_allow_load", False),
                    )
                    while not row.get("request_end_confirmed"):
                        guard()
                        done.wait(0.002)
                        row = root.generation(row["id"])
                    guard()
                    if row["state"] != "succeeded":
                        return
                    vectors = [vector(v) for v in row["vectors"]]
                    if len(vectors) != len(texts):
                        return
                    with self.lock:
                        if q is None:
                            q = vectors.pop(0)
                            self.queries[query] = q
                        for key, v in zip(keys, vectors):
                            self.cache[key] = (hashes[key], v)
                        while len(self.cache) > 1024:
                            self.cache.pop(next(iter(self.cache)))
                        self.queries.move_to_end(query)
                        while len(self.queries) > 32:
                            self.queries.popitem(last=False)
                with self.lock:
                    if q is None or any(key not in self.cache for key in documents):
                        return
                    answer.append({key: sum(a * b for a, b in zip(q, self.cache[key][1])) for key in documents})
            except (PythonFailure, ModelError, PersonalError, OSError, ValueError, KeyError):
                # Semantic search is optional. Its failure never changes the
                # complete lexical response or grants an alternate placement.
                pass
            finally:
                if entity:
                    try:
                        root.cancel(entity)
                    except (PythonFailure, ModelError, PersonalError, OSError, ValueError):
                        pass
                self.cancel = None
                done.set()
                self.busy.release()

        self.thread = Thread(target=work, daemon=True, name="semantic-search")
        try:
            self.thread.start()
        except RuntimeError:
            self.busy.release()
            return None
        done.wait(max(0, deadline - time.monotonic()))
        return answer[0] if done.is_set() and answer else None

    def close(self):
        self.closed = True
        if self.cancel:
            self.cancel()
        if self.thread:
            self.thread.join(1)
        if self.thread and self.thread.is_alive():
            raise RuntimeError("Semantic search request cleanup has not returned.")

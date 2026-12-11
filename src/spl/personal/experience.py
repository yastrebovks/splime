"""Home-scoped guided setup and presentation preferences; no automatic work."""

from copy import deepcopy
from .database import decode, encode
from .local_python.service import PythonFailure

DEFAULTS = {
    "model_sort": "size_asc",
    "hide_unfit": False,
    "semantic_search": False,
    "semantic_profile": None,
    "semantic_allow_load": False,
    "model_group": "task",
}
SETUP = {"offered": False, "completed": False, "dismissed": False, "step": 0, "skipped": []}


def starter_models(profiles):
    suitable = [
        deepcopy(p)
        for p in profiles
        if p.get("kind") == "chat"
        and p.get("downloadable")
        and p.get("fit", {}).get("capacity", {}).get("status") in {"Fits on this computer", "Fits in this Docker VM"}
        and p.get("fit", {}).get("availability", {}).get("status")
        in {"Enough free memory now", "Enough free memory in the Docker VM now"}
    ]
    comfortable = [
        p
        for p in suitable
        if p["fit"].get("terms", {}).get("resident_bytes", 0)
        <= p["fit"].get("terms", {}).get("available_bytes", 1) * 0.7
    ]
    pool = comfortable or suitable
    cached = lambda p: p.get("state") in {"ready", "in_cache"}
    qualified = lambda p: bool(
        p.get("qualification")
        and not p["qualification"].get("stale")
        and p["qualification"].get("status") == "Runs well"
    )
    if not pool:
        return []
    fast = min(pool, key=lambda p: (not cached(p), p["bytes"], p["id"]))
    remaining = [p for p in pool if p["id"] != fast["id"]]
    quality = max(remaining, key=lambda p: (cached(p), qualified(p), p["bytes"], p["id"])) if remaining else None
    result = []
    for p, label in [(fast, "Fast option"), (quality, "Higher-capacity option")]:
        if p is None:
            continue
        p["recommendation_reason"] = (
            label
            + " · "
            + ("Already downloaded or in cache; " if cached(p) else "")
            + ("Runs well in this computer’s qualification; " if qualified(p) else "")
            + "fits current free memory. Quality is model-dependent, not a measured ranking."
        )
        result.append(p)
    return result


def starter_status(profiles):
    models = starter_models(profiles)
    if models:
        return {
            "models": models,
            "message": "Suggestions match the selected placement and current memory. This is not a measured quality ranking.",
        }
    candidates = sorted(
        (p for p in profiles if p.get("kind") == "chat" and p.get("downloadable")),
        key=lambda p: (p.get("state") not in {"ready", "in_cache"}, p["bytes"]),
    )
    if not candidates:
        return {
            "models": [],
            "message": "No downloadable chat profile is available in this catalog. Open Models to review the catalog or import a compatible model.",
        }
    p = candidates[0]
    fit = p.get("fit", {})
    capacity = fit.get("capacity", {})
    availability = fit.get("availability", {})
    placement = p.get("selected_execution", {}).get("placement") or fit.get("estimate_placement") or "not confirmed"
    return {
        "models": [],
        "message": p["title"]
        + " · selected placement: "
        + placement
        + ". "
        + capacity.get("status", "Capacity detection is unconfirmed")
        + ". "
        + availability.get("status", "Current free memory is unconfirmed")
        + ". "
        + availability.get(
            "hint",
            capacity.get("hint", "Review Graphics, placement and resource limits, then check suggestions again."),
        ),
        "candidate": p["id"],
        "placement": placement,
    }


def server_failure(error, stage):
    import socket
    import ssl

    cause = error
    tls = False
    dns = False
    transport = False
    for _ in range(8):
        tls = tls or isinstance(cause, ssl.SSLError)
        dns = dns or isinstance(cause, socket.gaierror)
        transport = transport or bool(getattr(cause, "transport_failure", False))
        reason = getattr(cause, "reason", None)
        cause = reason if isinstance(reason, BaseException) else cause.__cause__
        if cause is None:
            break
    code = getattr(error, "code", None)
    status = getattr(error, "status_code", 0)
    if tls:
        return {
            "ok": False,
            "code": "server_tls_error",
            "message": "The server’s TLS certificate could not be verified. Check its certificate and this computer’s clock.",
        }
    if code in {"server_version_unsupported", "server_version_mismatch", "protocol_unsupported"} or status == 426:
        return {
            "ok": False,
            "code": "server_version_mismatch",
            "message": "This server version is incompatible. Update the server or use a compatible splime version.",
        }
    if status in {401, 403} or code in {"machine_id_mismatch", "machine_not_found", "machine_revoked"}:
        worker = stage == "worker"
        return {
            "ok": False,
            "code": "worker_token_rejected" if worker else "account_token_rejected",
            "message": "The worker token or Machine ID was rejected. Copy a matching pair from Console → Workers."
            if worker
            else "The account token was rejected. Copy a valid account token from Console → Tokens.",
        }
    if dns or transport:
        return {
            "ok": False,
            "code": "server_unreachable",
            "message": "The server name could not be resolved. Check the URL and network connection."
            if dns
            else "The server could not be reached. Check the URL, network connection and whether it is running.",
        }
    return {
        "ok": False,
        "code": "server_refused",
        "message": "The server could not complete this connection test. Review the server status and try again.",
    }


class Experience:
    def __init__(self, service):
        self.service, self.store = service, service.store

    def home(self, value=None):
        from .home_actions import home

        return home(self.service, value)

    def read(self, key, default):
        with self.store.transaction() as c:
            row = c.execute("SELECT body FROM experience WHERE id=?", (key,)).fetchone()
        return decode(row[0]) if row else deepcopy(default)

    def write(self, key, value):
        with self.store.transaction() as c:
            c.execute(
                "INSERT INTO experience VALUES(?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
                (key, encode(value)),
            )
        return value

    def preferences(self, value=None):
        current = {**DEFAULTS, **self.read("preferences", DEFAULTS)}
        if value is not None:
            if (
                not isinstance(value, dict)
                or set(value) - set(DEFAULTS) - {"model_view", "commercial_only", "theme"}
                or "theme" in value
                and (not isinstance(value["theme"], str) or value["theme"] not in {"light", "dark"})
                or "model_sort" in value
                and (not isinstance(value["model_sort"], str) or value["model_sort"] not in {"size_asc", "size_desc"})
                or "model_group" in value
                and (not isinstance(value["model_group"], str) or value["model_group"] not in {"none", "task"})
                or "model_view" in value
                and (not isinstance(value["model_view"], str) or value["model_view"] not in {"cards", "table"})
                or "commercial_only" in value
                and type(value["commercial_only"]) is not bool
                or any(
                    key in value and type(value[key]) is not bool for key in ("semantic_search", "semantic_allow_load")
                )
                or "hide_unfit" in value
                and type(value["hide_unfit"]) is not bool
            ):
                raise PythonFailure(
                    "invalid_preferences", 422, "Choose size ascending or descending and a memory filter."
                )
            if "semantic_profile" in value and value["semantic_profile"] is not None:
                if not isinstance(value["semantic_profile"], str):
                    raise PythonFailure("invalid_preferences", 422, "Choose a Ready embedding profile.")
                model = self.service.local_ai.model(value["semantic_profile"])
                profile = self.service.local_ai.profile(value["semantic_profile"])
                if profile["kind"] != "embedding" or model["state"] != "ready":
                    raise PythonFailure(
                        "model_not_ready", 409, "Set up a Ready embedding profile before selecting it for search."
                    )
            if value.get("semantic_search") and not value.get("semantic_profile", current.get("semantic_profile")):
                raise PythonFailure(
                    "invalid_preferences", 422, "Select a Ready embedding profile before enabling semantic search."
                )
            current = self.write("preferences", {**current, **value})
        return current

    def setup(self, value=None):
        state = self.read("setup", SETUP)
        if value is not None:
            if (
                not isinstance(value, dict)
                or set(value) != {"step", "action"}
                or type(value["step"]) is not int
                or not 0 <= value["step"] <= 6
                or value["action"] not in {"next", "skip", "finish", "dismiss", "close"}
            ):
                raise PythonFailure("invalid_setup", 422, "Choose a setup step and action.")
            state["offered"] = True
            if value["action"] == "skip":
                state["skipped"] = sorted(set(state["skipped"] + [value["step"]]))
            if value["action"] == "finish":
                state["completed"] = True
            if value["action"] == "dismiss":
                state["dismissed"] = True
            state["step"] = min(6, value["step"] + (value["action"] in {"next", "skip"}))
            self.write("setup", state)
        placements = getattr(self.service, "placements", None)
        preferred = (
            placements.preferred({"id": "setup", "engine": {"id": "llama.cpp"}, "risk": {"engine_tier": "A"}})
            if placements
            else None
        )
        return {**state, "model_placement": preferred or "docker"}

    def offer(self):
        # Transaction covers the offered bit: two first tabs cannot both offer.
        with self.store.transaction() as c:
            row = c.execute("SELECT body FROM experience WHERE id='setup'").fetchone()
            state = decode(row[0]) if row else deepcopy(SETUP)
            offered = not state["offered"] and not state["completed"] and not state["dismissed"]
            state["offered"] = True
            c.execute(
                "INSERT INTO experience VALUES('setup',?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
                (encode(state),),
            )
        return {
            **state,
            "open": offered,
            "recovery": getattr(getattr(self.service, "runtime_session", None), "notice", None),
        }

    def server(self, value, *, connect=False):
        from .fleet_console112 import _authority
        from spl.daemon.remote_client import ServerClient, ServerClientError
        from spl.daemon.server_connection import ServerConnectionManager, ServerOfflineError

        if (
            not isinstance(value, dict)
            or set(value) != {"server_url", "user_token", "machine_token", "machine_id", "display_name"}
            or any(not isinstance(value[k], str) or len(value[k]) > 2048 for k in value)
            or not value["user_token"]
            or not value["machine_token"]
        ):
            raise PythonFailure("invalid_connection", 422, "Provide the server URL, account token and worker token.")
        url = _authority(value["server_url"])
        stage = "version"
        try:
            client = ServerClient(
                url, value["machine_token"], user_token=value["user_token"], request_timeout_seconds=3
            )
            client.get_server_version()
            stage = "account"
            ServerClient(url, value["user_token"], user_token=value["user_token"], request_timeout_seconds=3).whoami()
            stage = "worker"
            identity = client.whoami()
            if value["machine_id"] and identity.get("machine_id") and identity["machine_id"] != value["machine_id"]:
                raise ServerClientError(403, "Machine ID mismatch", code="machine_id_mismatch")
            if connect:
                manager = ServerConnectionManager(self.service.registry.store, ServerClient)
                saved = manager.connect_server(
                    server_url=url,
                    machine_token=value["machine_token"],
                    user_token=value["user_token"],
                    machine_id=value["machine_id"] or None,
                    display_name=value["display_name"] or None,
                    capabilities={},
                    heartbeat_interval_seconds=None,
                )
                return {
                    "ok": bool(saved["connected"]),
                    "message": "Connected. Choose this connection in Devices. Local files, history and secrets are not uploaded automatically."
                    if saved["connected"]
                    else "Connection saved, but the server is unavailable. Test the connection again when it is reachable.",
                    "connection_id": saved["connection"]["id"],
                }
            return {"ok": True, "message": "Connection succeeded. Save to link this computer."}
        except (ServerClientError, ServerOfflineError) as exc:
            return server_failure(exc, stage)

"""Local half of a single Fleet text call. No server socket or autonomous agent."""
import json
import secrets
from threading import Event, RLock
import time

from spl.fleet import FleetError, MAX_BYTES, fingerprint, identifier, wire
from spl.fleet import inference as dto
from . import generation_identity
from .local_python.service import PythonFailure


def pin(runtime, profile):
    model = runtime.model(profile)
    definition = runtime.profile(profile)
    identity = generation_identity.resolved(definition)
    current = runtime.loaded or {}
    actual = current.get("model_identity") or {}
    engine = actual.get("engine", {})
    if (definition["kind"] != "chat" or model["state"] != "ready" or not model.get("hash_verified")
            or current.get("state") != "loaded" or engine.get("placement") != "host"
            or not generation_identity.matches(actual, identity) or not engine.get("runtime_sha256")
            or not identity["artifacts"] or any(not item.get("sha256") for item in identity["artifacts"])):
        raise FleetError("model_unready",409)
    return dto.model(dict(profile=profile,revision=str(identity["profile_revision"]),
                          runtime=fingerprint(engine),file_digest=fingerprint(identity)))


def parts(text):
    dto.text(text,dto.MAX_TOTAL)
    yield from _fragments(text)


def _fragments(text):
    # Input already passed dto.block. Whitespace is legal on the wire.
    # Worst-case envelope with two bounded ASCII identifiers, seq and JSON
    # layout fits in 512 bytes. Include escaping on both legs of the wire.
    start=size=escaped=0
    for i,char in enumerate(text):
        length=len(char.encode())
        cost=6 if ord(char)<32 else 2 if char in ('"', '\\') else length
        if size+length>dto.MAX_FRAGMENT or escaped+cost>MAX_BYTES-512:
            yield text[start:i]
            start=i
            size=escaped=0
        size+=length
        escaped+=cost
    yield text[start:]


class Receiver:
    """Explicit foreground wait, one local generation at most, no idle polls."""
    def __init__(self, service, transport, user_token):
        self.service = service
        self.transport = transport
        self.authority = fingerprint(transport.authority)
        self.user_token = user_token
        self.pool = None
        self.dispatch = RLock()
        self.draining = Event()
        self.stopping = Event()

    def send(self, verb, **data):
        return self.transport.inference(self.user_token, verb, data)

    def receive(self, profiles, limits, ceilings, expires_at, revision=0):
        self.service.local_python._mutation()
        binding = self.send("binding")
        if (binding["authority"] != self.authority or
                dto.peer(binding["peer"])["installation_id"] != self.service.store.installation_id):
            raise FleetError("fleet_binding_changed",409)
        ai = self.service.local_ai
        models = [pin(ai.runtime_for(p),p) for p in profiles]
        if not models:
            raise FleetError("model_unready",409)
        terms = dict(models=models, limits=dto.limits(limits), ceilings=ceilings)
        pool = self.send("pool",receive=True,terms=terms,expires_at=expires_at,expected_revision=revision)
        if pool["authority"] != self.authority:
            raise FleetError("fleet_binding_changed",409)
        self.pool = dict(pool,**terms,expires_at=expires_at)
        self.stopping.clear()
        self.draining.clear()
        return pool

    def drain(self, *, immediate=False):
        self.draining.set()
        if immediate:
            self.stopping.set()
        if self.pool:
            return self.send("revoke" if immediate else "pause",pool_id=self.pool["pool_id"],
                             pool_revision=self.pool["pool_revision"])

    def wait(self, seconds=20):
        if not self.pool or self.draining.is_set():
            return None
        until = time.monotonic()+min(seconds,20)
        while not self.draining.is_set() and time.monotonic()<until:
            offer = self.send("offer")
            if offer:
                return self.once(offer)
            self.draining.wait(min(1,max(0,until-time.monotonic())))
        return None

    def _save(self, key, phase, local_id=None, receipt=None):
        with self.service.store.transaction() as db:
            result = db.execute("""UPDATE inference_steps SET phase=?,local_id=COALESCE(?,local_id),
                terminal=COALESCE(?,terminal) WHERE authority=? AND side='target' AND step=? AND attempt=?
                AND phase!='ended'""", (phase,local_id,wire(receipt).decode() if receipt else None,
                                        self.authority,key["run_id"],key["attempt"]))
            if not result.rowcount:
                # Two explicit recoveries may have committed the same final receipt.
                if phase == "ended" and receipt and db.execute("""SELECT 1 FROM inference_steps
                        WHERE authority=? AND side='target' AND step=? AND attempt=? AND phase='ended'
                        AND terminal=?""", (self.authority, key["run_id"], key["attempt"],
                                            wire(receipt).decode())).fetchone():
                    return
                raise PythonFailure("stale_attempt",409,"This model request is no longer active.")

    def _dispatch_decision(self,key,binding,refusal=None):
        """Exactly one exit from committed. No network under the store lock."""
        with self.service.store.transaction() as db:
            changed=db.execute("""UPDATE inference_steps SET phase=?,terminal=?
                WHERE authority=? AND side='target' AND step=? AND attempt=? AND binding=?
                AND phase='committed' AND terminal IS NULL AND local_id IS NULL""",
                ("ended" if refusal else "running",wire(refusal).decode() if refusal else None,
                 self.authority,key["run_id"],key["attempt"],binding))
            if changed.rowcount!=1:
                raise FleetError("stale_attempt",409)

    def reconcile(self, key):
        with self.dispatch:
            return self._reconcile(key)

    def _reconcile(self, key):
        with self.service.store.transaction() as db:
            row = db.execute("""SELECT terminal,phase FROM inference_steps WHERE authority=? AND side='target'
                AND step=? AND attempt=?""", (self.authority,key["run_id"],key["attempt"])).fetchone()
        if row and row[0]:
            receipt = json.loads(row[0])
            if any(receipt[k] != key[k] for k in ("run_id","attempt")):
                raise FleetError("stale_attempt",409)
            if row[1]=="ended" and receipt.get("reason")=="guard_closed":
                return self.send("guard_refused",**receipt)
            if row[1] == "ended" and receipt.get("reason") == "queue_full":
                return self.send("queue_refused", **receipt)
            if row[1]=="unknown" and receipt.get("usage_pending") is True:
                return self.send("end_unmeasured",**key)
            if row[1] != "ended":
                observed = self.send("status",**key)
                if any(observed[k] != key[k] for k in ("run_id","attempt")):
                    raise FleetError("stale_attempt",409)
                receipt["parts"] = observed["parts"]
                expected = receipt.pop("expected_parts", None)
                if expected is not None:
                    if observed["stop"]:
                        receipt["delivery"] = "cancelled"
                    elif receipt["parts"] != expected:
                        receipt["delivery"] = "lost"
                self._save(key,"ended",receipt=receipt)
            return self.send("terminal",**receipt)
        return self.send("status",**key)

    def once(self, offer):
        if not self.dispatch.acquire(blocking=False):
            raise FleetError("busy",409)
        try:
            return self._once(offer)
        finally:
            self.dispatch.release()

    def _once(self, offer):
        from .local_ai import count_prompt
        self.service.local_python._mutation()
        req = dto.request(offer["request"])
        key = {k:identifier(offer[k]) for k in ("run_id","attempt")}
        pool = self.pool
        if (not pool or self.draining.is_set() or any(pool[k]!=req[k] for k in
                ("authority","pool_id","pool_revision","target")) or req["model"] not in pool["models"]
                or any(n > pool["limits"][k] for k,n in req["limits"].items())):
            raise FleetError("pool_changed",409)
        profile = req["model"]["profile"]
        runtime = self.service.local_ai.runtime_for(profile)
        def available():
            from .model_catalog import ModelError
            try:
                return (pin(runtime,profile)==req["model"] and not self.stopping.is_set()
                        and not runtime.stopping.is_set())
            except (FleetError, ModelError):
                return False
        if not available() or any(not g["request_end_confirmed"] for g in runtime.generations.copy().values()):
            raise FleetError("busy",409)
        with self.service.store.transaction() as db:
            inserted = db.execute("""INSERT INTO inference_steps(authority,side,step,binding,attempt,phase)
                VALUES(?,'target',?,?,?,'accepted') ON CONFLICT DO NOTHING""",
                (self.authority,key["run_id"],fingerprint(req),key["attempt"])).rowcount
        if not inserted:
            return self.reconcile(key)
        received = self.send("accept",**key)
        if received.get("binding") != fingerprint(req) or any(received.get(k)!=v for k,v in key.items()):
            raise FleetError("fleet_binding_changed",409)
        body = dto.text(received["text"])
        limits = req["limits"]
        messages = [dict(role="user",content=body)]
        template = dict(messages=messages, tools=[], thinking="off")
        def no_start():
            receipt = dict(key,outcome="no_start",parts=0,usage=dict.fromkeys(dto.METRICS,0))
            self._save(key,"ended",receipt=receipt)
            return self.send("terminal",**receipt)
        if self.draining.is_set() or not available():
            return no_start()
        fits = False
        if runtime.request_lock.acquire(blocking=False):
            try:
                if available() and not any(s["busy"] for s in runtime.slots):
                    bound = count_prompt(runtime,template)
                    fits = bound <= limits["input_tokens"] and bound+limits["output_tokens"] <= runtime.loaded["context_tokens"]
            finally:
                runtime.request_lock.release()
        if not fits:
            return no_start()
        mark = time.monotonic()
        authorized = self.send("go", **key)
        if authorized["state"] != "go" or any(authorized.get(k) != v for k,v in key.items()):
            raise FleetError("outcome_unknown",409)
        if time.monotonic()-mark >= 5 or self.draining.is_set() or not available():
            return no_start()
        self._save(key,"committed")
        fenced=authorized.get("launch_profile")==dto.RECOVERY_PROFILE
        nonce=secrets.token_hex(32) if fenced else None
        fence=fingerprint([req,key["run_id"],key["attempt"],nonce]) if fenced else None
        started = self.send("start", **key, **({"fence":fence} if fenced else {}))
        if started["state"] != "running" or any(started.get(k) != v for k,v in key.items()):
            raise FleetError("outcome_unknown",409)
        if fenced:
            if (started.get("fence")!=fence or started.get("parts")!=0 or started.get("stop") is not False
                    or started.get("terminal") is not None or started.get("usage_pending") is not False
                    or dto.integer(started.get("revision"),1)!=dto.integer(authorized.get("revision"),1)+1):
                raise FleetError("outcome_unknown",409)
            dto.sha(started.get("guard_ticket"))
        active_until = mark + limits["active_ms"]/1000
        lease = mark + 15
        output = []
        def guard():
            if not available() or time.monotonic() >= min(lease, active_until, mark+5):
                raise PythonFailure("fleet_expired",409,"Model start authorization ended.")
        entered = False
        def accepted(record):
            nonlocal entered
            entered = True
            self._save(key,"running",record["id"])
        def capture(value):
            try:
                output.append(dto.block(value,dto.MAX_TOTAL))
            except FleetError:
                # A non-transportable result still needs a measured terminal.
                output.append(None)
        try:
            guard()
        except PythonFailure as exc:
            if not fenced or exc.code!="fleet_expired":
                raise
            rejection=dict(key,reason="guard_closed",ticket=started["guard_ticket"],
                           revision=started["revision"],nonce=nonce)
            self._dispatch_decision(key,fingerprint(req),rejection)
            try:
                self.send("guard_refused",**rejection)
            except FleetError as delivery:
                raise exc from delivery
            raise
        self._dispatch_decision(key,fingerprint(req))
        del nonce
        try:
            generation = runtime.chat(dict(template,profile_id=profile,session_id="fleet-"+key["attempt"],
                max_tokens=limits["output_tokens"],cache=False), queue_seconds=1, request_label="Fleet",
                on_accepted=accepted,guard=guard,options={"check_context":True},_fleet_output=capture)
        except PythonFailure as exc:
            # _accept checks this bound before inserting a generation. Once the
            # callback has begun, even a journal failure cannot prove rejection.
            if entered or exc.code != "queue_full" or not started.get("admission_ticket"):
                raise
            rejection = dict(key, ticket=started["admission_ticket"], reason="queue_full")
            self._save(key, "ended", receipt=rejection)
            return self.send("queue_refused", **rejection)
        local = generation["id"]
        stopping = False
        while not generation.get("request_end_confirmed"):
            now = time.monotonic()
            if not stopping and (self.stopping.is_set() or now>=min(active_until,lease)):
                runtime.cancel(local)
                stopping = True
            if not stopping and lease-now<=10:
                try:
                    renewed = self.send("renew",**key)
                    if renewed["state"] == "running":
                        lease = now+15
                    else:
                        runtime.cancel(local)
                        stopping = True
                except FleetError:
                    runtime.cancel(local)
                    stopping = True
            if now >= active_until+15 or generation["state"]=="unknown":
                self._save(key,"unknown")
                return self.send("status",**key)
            time.sleep(.04)
            generation = runtime.generation(local)
        milliseconds = max(1,int((time.monotonic()-mark)*1000))
        if (not generation.get("usage_confirmed") or generation["input_tokens"]>limits["input_tokens"]
                or generation["output_tokens"]>limits["output_tokens"] or milliseconds>limits["active_ms"]):
            known = {k:generation[k] for k in ("input_tokens", "output_tokens")
                     if type(generation.get(k)) is int and generation[k] >= 0}
            self._save(key,"unknown",receipt=dict(key,usage_pending=True, observed=known))
            return self.send("end_unmeasured",**key)
        usage = dict(tasks=1,actions=1,tokens=generation["input_tokens"]+generation["output_tokens"],
                     canonical_ms=milliseconds)
        succeeded = (generation["state"]=="succeeded" and len(output)==1 and output[0] is not None and not stopping)
        count = 0
        if succeeded:
            # Record measured usage before any unreliable fragment exchange.
            # Recovery only closes this attempt, never regenerates the lost text.
            text = output.pop()
            # Semantic usability is not a transport error. Preserve valid bytes
            # even when the recipient will have to discard the delivery.
            blocks = list(parts(text) if dto.has_content(text) else _fragments(text))
            pending = dict(key, outcome="failed", parts=0, usage=usage)
            if started.get("admission_ticket"):
                pending.update(outcome="succeeded", expected_parts=len(blocks))
            self._save(key, "running", receipt=pending)
            try:
                for index, block in enumerate(blocks,1):
                    self.send("fragment",**key,seq=index,text=block)
                    count = index
            except FleetError:
                # The write may have landed. Reconcile sequence, never regenerate.
                return self._reconcile(key)
        receipt = dict(key,outcome="succeeded" if succeeded else "cancelled" if stopping or generation["state"]=="cancelled" else "failed",
                       parts=count,usage=usage)
        self._save(key,"ended",receipt=receipt)
        return self.send("terminal",**receipt)

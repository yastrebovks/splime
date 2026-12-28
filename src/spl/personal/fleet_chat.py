"""One owner-approved text turn in existing Chat history, never a local Run."""
import json
import time
from threading import Lock

from spl.fleet import FleetError, closed, fingerprint, identifier, integer, wire
from spl.fleet import inference as dto
from .local_python.service import PythonFailure, operation_id
from .validation import new_id


def unavailable():
    raise PythonFailure("fleet_chat_closed",409,"This Fleet connection is unavailable. Saved conversations are still readable.")


def unusable(content):
    return not dto.has_content(dto.block(content,dto.MAX_TOTAL))


def review_delivery(saved):
    """Re-evaluate old local receipts without undoing a historic server ACK."""
    call=saved["fleet"]
    report=call.get("terminal")
    if (report and report["outcome"]=="succeeded" and not report.get("delivery")
            and report["parts"] and call.get("seq")==report["parts"]):
        if unusable(saved["messages"][1]["content"]):
            call.update(delivery="invalid",ack_pending=False)
            saved["messages"][1]["state"]="incomplete"
        elif call.get("delivery")=="invalid" and not call.get("delivery_closed"):
            # An older receiver retained all bytes. Fence discard until an
            # explicit refresh confirms attempt, sequence and terminal again.
            call["delivery"]="pending"


def actions(call):
    """Only persisted observations may unlock destructive actions."""
    state=call["state"]
    report=call.get("terminal")
    unsent=state in ("draft","refused")
    ended=bool(state=="ended" and report and not call.get("usage_pending"))
    closed=ended and call.get("delivery_closed") is True and not call.get("ack_pending")
    unread=bool(ended and not closed and report["outcome"]=="succeeded"
                and call.get("seq",0)<report["parts"] and not call.get("ack_pending"))
    invalid=ended and not closed and call.get("delivery")=="invalid" and call["seq"]==report["parts"]
    return dict(delete=unsent or closed, submit=state=="draft" and not call.get("blocked"),
                choose=unsent, refresh=not unsent and not closed,
                close_missing=state=="outcome_unknown" and not call.get("key") and call.get("can_forbid") is True,
                cancel=bool(call.get("key")) and not unsent and not report and not call.get("usage_pending") and not call.get("stopped"),
                discard=(unread or invalid) and bool(call.get("key")), read=unread,
                acknowledge=bool(ended and call.get("ack_pending")))


class FleetChat:
    def __init__(self, service, transport, user_token):
        self.service = service
        self.chats = service.chats
        self.store = service.store
        self.transport = transport
        self.user_token = user_token
        self.authority = fingerprint(transport.authority)
        self.lock = Lock()

    def send(self, verb, **values):
        return self.transport.inference(self.user_token,verb,values)

    def binding(self):
        info = closed(self.send("binding"), {"authority","peer","owner"})
        if (info["authority"] != self.authority or
                dto.peer(info["peer"])["installation_id"] != self.store.installation_id):
            unavailable()
        identifier(info["owner"])
        return fingerprint(info)

    def models(self):
        items, _ = self.catalog()
        return [item for item in items if "availability" not in item]

    def catalog(self):
        origin = self.binding()
        result = []
        response = self.send("catalog")
        for pool in response["items"]:
            if pool["authority"] != self.authority:
                unavailable()
            for model in pool["models"]:
                item = {k:pool[k] for k in ("target","pool_id","pool_revision","grant_id","grant_revision","authority")}
                item.update(model=dto.model(model), limits=dto.limits(pool["limits"]))
                dto.request(dict(item,profile=dto.PROFILE,operation_id="preview",consent="single_user_message"))
                item.update(server=self.transport.authority,owner=identifier(pool["owner"]),expires_at=pool["expires_at"],origin=origin)
                item["selection"] = fingerprint(item)
                availability = pool.get("availability", "available")
                if availability != "available":
                    item["availability"] = availability if availability in ("busy", "quota_exceeded") else "pool_changed"
                result.append(item)
        return result, (2 if response.get("decisions")==2 and response.get("confirm_refusal") is True
                        else response.get("confirm_refusal") is True)

    def prepare(self, data):
        self.service.local_python._mutation()
        closed(data,{"selection","text","operation_id"})
        operation_id(data["operation_id"])
        body = dto.text(data["text"])
        with self.chats.lock, self.store.transaction() as db:
            old = db.execute("""SELECT binding,local_id FROM inference_steps
                WHERE authority=? AND side='origin' AND step=?""",(self.authority,data["operation_id"])).fetchone()
            if old:
                previous = self._exists(db, old["local_id"])["fleet"]
                if (previous["recipient"]["selection"] != data["selection"] or
                        fingerprint([previous["recipient"], body, previous["request"]]) != old["binding"]):
                    raise FleetError("fleet_idempotency_conflict", 409)
        if old:
            if self.binding() != previous["recipient"]["origin"]:
                unavailable()
            with self.chats.lock, self.store.transaction() as db:
                self._exists(db, old["local_id"])
                return dict(id=old["local_id"])
        if not dto.has_request(body):
            raise FleetError("unsupported_input")
        selected = next((r for r in self.models() if r["selection"]==data["selection"]),None)
        if selected is None or selected.get("availability"):
            unavailable()
        request = {k:v for k,v in selected.items() if k not in ("owner","expires_at","origin","selection","server")}
        request = dto.request(dict(request,profile=dto.PROFILE,operation_id=data["operation_id"],consent="single_user_message"))
        stamp = fingerprint([selected,body,request])
        with self.chats.lock, self.store.transaction() as db:
            old = db.execute("""SELECT binding,local_id FROM inference_steps
                WHERE authority=? AND side='origin' AND step=?""",(self.authority,request["operation_id"])).fetchone()
            if old:
                if old["binding"] != stamp:
                    raise FleetError("fleet_idempotency_conflict",409)
                self._exists(db, old["local_id"])
                return dict(id=old["local_id"])
            entity = new_id()
            db.execute("""INSERT INTO inference_steps(authority,side,step,binding,local_id,phase)
                VALUES(?,'origin',?,?,?,'intent')""",(self.authority,request["operation_id"],stamp,entity))
            profile = selected["model"]["profile"]
            saved = dict(id=entity, backend="fleet", model=profile, model_name=profile,
                title="Fleet · "+profile, system_prompt="", provider_id=None, agent_id=None, active=None,
                created_at=time.time(),context=dict(notice="",used=0,window=selected["limits"]["input_tokens"]),
                messages=[dict(id=new_id(),role="user",content=body),dict(id=new_id(),role="assistant",content="",
                    state="draft",end_confirmed=False,model=profile,backend="fleet")],
                fleet=dict(request=request,recipient=selected,confirmation=stamp,state="draft",seq=0))
            self.chats._save(saved,db)
            return dict(id=entity)

    def _exists(self, db, entity):
        row = db.execute("SELECT body FROM chats WHERE id=?", (entity,)).fetchone()
        if not row:
            raise PythonFailure("missing_entity", 404, "Conversation not found.")
        return json.loads(row[0])

    def _update(self, saved):
        with self.chats.lock, self.store.transaction() as db:
            self._persist(db, saved)

    def _persist(self, db, saved):
        current = self._exists(db, saved["id"])
        if current == saved:
            return
        if current["updated_at"] != saved["updated_at"]:
            unavailable()
        self.chats._save(saved, db)

    def _supports_close(self):
        caps=closed(self.send("capabilities"),{"profile","close_missing"})
        return caps["profile"]==dto.RECOVERY_PROFILE and caps["close_missing"] is True

    def _refused(self,saved,reply,proof):
        call=saved["fleet"]
        closed(reply, {"refusal_for","refused"})
        if (call.get("key") or call["state"]!="outcome_unknown" or reply["refusal_for"]!=proof
                or reply["refused"] not in ("busy","quota_exceeded","pool_changed")):
            unavailable()
        call.update(state="refused",refusal=reply["refused"],delivery="not_sent")
        with self.chats.lock,self.store.transaction() as db:
            updated=db.execute("""UPDATE inference_steps SET phase='ended',terminal=?
                WHERE authority=? AND side='origin' AND step=? AND local_id=? AND phase='committed'
                AND binding=?""",(wire(reply).decode(),self.authority,call["request"]["operation_id"],
                                  saved["id"],call["confirmation"]))
            if updated.rowcount!=1:
                unavailable()
            self._persist(db,saved)
        return saved

    def command(self, entity, verb, data):
        with self.lock:
            saved = self.chats._read(entity)
            if saved["backend"] != "fleet":
                unavailable()
            review_delivery(saved)
            call = saved["fleet"]
            req = dto.request(call["request"])
            operation = req["operation_id"]
            try:
                if req["authority"] != self.authority or self.binding()!=call["recipient"]["origin"]:
                    unavailable()
            except (FleetError, PythonFailure):
                if verb == "submit" and call["state"] == "draft":
                    call["blocked"] = "unverified"
                    self._update(saved)
                raise
            if call["state"] == "refused":
                if verb == "refresh":
                    closed(data, set())
                    return saved
                unavailable()
            if verb == "submit":
                closed(data,{"confirmation"})
                self.service.local_python._mutation()
                text = dto.text(saved["messages"][0]["content"])
                stamp = fingerprint([call["recipient"],text,req])
                if stamp != data["confirmation"] or call["confirmation"] != stamp:
                    unavailable()
                if call["state"] == "draft":
                    if not dto.has_request(text):
                        raise FleetError("unsupported_input")
                    try:
                        items, confirm = self.catalog()
                    except (FleetError, PythonFailure):
                        call["blocked"] = "unverified"
                        self._update(saved)
                        raise
                    match = next((i for i in items if i["selection"] == call["recipient"]["selection"]), None)
                    if match != call["recipient"]:
                        call["blocked"] = (match or {}).get("availability", "pool_changed")
                        self._update(saved)
                        unavailable()
                    with self.chats.lock, self.store.transaction() as db:
                        sent = db.execute("""UPDATE inference_steps SET phase='committed'
                            WHERE authority=? AND side='origin' AND step=? AND local_id=? AND binding=? AND phase='intent'""",
                            (self.authority,operation,entity,stamp)).rowcount
                        if not sent:
                            unavailable()
                        call.pop("blocked", None)
                        if confirm==2:
                            call["decision_version"]=2
                        call["state"] = "outcome_unknown"
                        saved["messages"][-1]["state"] = "incomplete"
                        self._persist(db, saved)
                    # A committed v2 decision can also be looked up after a lost reply.
                    proof = fingerprint([call["recipient"]["origin"], req, text])
                    reply = self.send("submit", request=req, text=text, **({"refusal_for":proof} if confirm else {}))
                    if confirm and "refused" in reply:
                        return self._refused(saved,reply,proof)
            elif verb=="close_missing":
                closed(data,{"confirmation","forbid"})
                self.service.local_python._mutation()
                if (not actions(call)["close_missing"] or not req["grant_id"]
                        or call.get("decision_version")!=2 or data["forbid"] is not True
                        or data["confirmation"]!=call["confirmation"] or
                        fingerprint([call["recipient"],saved["messages"][0]["content"],req])!=call["confirmation"]):
                    unavailable()
            elif verb == "discard":
                closed(data, {"confirmation","attempt","seq"})
                if (not actions(call)["discard"] or call["confirmation"]!=data["confirmation"]
                        or call["key"]["attempt"]!=data["attempt"] or integer(data["seq"])!=call["seq"]):
                    unavailable()
            elif verb in ("refresh","cancel"):
                closed(data,set())
                if call["state"]=="draft":
                    unavailable()
            else:
                unavailable()
            if call.get("decision_version")==2:
                proof=fingerprint([call["recipient"]["origin"],req,saved["messages"][0]["content"]])
                if verb=="close_missing":
                    if not self._supports_close():
                        unavailable()
                    status=self.send("close_missing",request=req,refusal_for=proof,forbid=True)
                else:
                    try:
                        status=self.send("lookup",operation_id=operation,refusal_for=proof)
                    except FleetError as exc:
                        if (verb=="refresh" and exc.code=="not_found" and not call.get("key")
                                and req["grant_id"] and self._supports_close()):
                            call["can_forbid"]=True
                            self._update(saved)
                            return saved
                        raise
                call.pop("can_forbid",None)
                if "refused" in status:
                    return self._refused(saved,status,proof)
                if status.get("intent")!=proof:
                    unavailable()
            else:
                status=self.send("lookup",operation_id=operation)
                if "refused" in status:
                    unavailable()
            key = {k:identifier(status[k]) for k in ("run_id","attempt")}
            if call.get("key",key) != key:
                unavailable()
            call["key"] = key
            if verb=="cancel":
                if not actions(call)["cancel"]:
                    unavailable()
                status = self.send("cancel",**key)
            if verb=="discard":
                if (status.get("terminal")!=call["terminal"] or status.get("acknowledged")
                        or integer(status["revision"],1)<call.get("revision",0)):
                    unavailable()
                call["discard_requested"]=True
                self._update(saved)
                if not status.get("stop"):
                    status=self.send("discard", **key)
                if not status.get("stop"):
                    unavailable()
            if call.get("discard_requested"):
                if status.get("stop"):
                    call["discarded"]=True
                elif verb=="refresh":
                    # A missing discard reply does not establish a stop. Lookup
                    # has now confirmed the attempt is still available.
                    call.pop("discard_requested",None)
            if any(status[k]!=v for k,v in key.items()):
                unavailable()
            if integer(status["revision"],1) < call.get("revision",0):
                unavailable()
            message = saved["messages"][-1]
            total = integer(status["parts"])
            if total > dto.MAX_PARTS or total < call["seq"]:
                unavailable()
            report = status.get("terminal")
            if report:
                dto.terminal(report,dto.envelope(req["limits"]))
                if report["attempt"]!=key["attempt"] or report["parts"]!=total:
                    unavailable()
            if call.get("terminal") and report != call["terminal"]:
                unavailable()
            if bool(report) != (status["state"]=="ended"):
                unavailable()
            if (type(status["acknowledged"]) is not bool or type(status["stop"]) is not bool
                    or (status["acknowledged"] and not report) or (report and status.get("usage_pending"))
                    or (call.get("stopped") and not status["stop"])):
                unavailable()
            stopped = status["stop"]
            unavailable_text = status.get("delivery") == "unavailable" or stopped or bool(
                report and report.get("delivery"))
            call.update(revision=status["revision"], state=status["state"], terminal=report, stopped=stopped,
                        usage_pending=status.get("usage_pending") is True)
            if not unavailable_text and (not report or report["outcome"] == "succeeded"):
                while call["seq"] < total:
                    seq = call["seq"]+1
                    try:
                        part = dto.fragment(self.send("read", **key, seq=seq))
                    except FleetError as error:
                        if error.code not in ("content_unavailable", "pool_changed", "grant_expired"):
                            call["delivery"] = "pending"
                            self._update(saved)
                            raise
                        # A read failure alone cannot prove irrevocable loss. Require
                        # an authoritative status before unlocking deletion.
                        call["delivery"]="pending"
                        self._update(saved)
                        raise
                    if part["attempt"] != key["attempt"] or part["seq"] != seq:
                        unavailable()
                    content = message["content"]+part["text"]
                    if len(content.encode()) > dto.MAX_TOTAL:
                        unavailable()
                    message["content"] = content
                    call["seq"] = seq
                    call["delivery"] = "partial"
                    self._update(saved)
            # Stop fences further reads, not the bytes already committed on A.
            full=bool(report and report["outcome"]=="succeeded" and total and
                      call["seq"]==total and not report.get("delivery"))
            invalid=full and (unusable(message["content"]) or call.get("discarded") or
                              (call.get("delivery")=="invalid" and call.get("delivery_closed")) or
                              (call.get("delivery")=="pending" and unavailable_text))
            complete=full and not invalid
            message.update(state="succeeded" if complete else "incomplete", end_confirmed=bool(report))
            call["delivery"]=("received" if complete else "invalid" if invalid else
                              "unavailable" if unavailable_text else "none" if report else
                              "partial" if call["seq"] else "pending")
            if not report:
                self._update(saved)
                return saved
            # END can survive the response window. Never acknowledge a successful
            # answer which was not durably received by this installation.
            call["ack_pending"] = not status["acknowledged"] and (complete or report["outcome"] != "succeeded")
            call["delivery_closed"]=bool(not call["ack_pending"] and
                (status["acknowledged"] or unavailable_text))
            with self.chats.lock, self.store.transaction() as db:
                db.execute("""UPDATE inference_steps SET phase='ended',seq=?,attempt=?,terminal=?
                    WHERE side='origin' AND authority=? AND step=? AND local_id=?""",
                    (call["seq"],key["attempt"],wire(report).decode(),self.authority,operation,entity))
                self._persist(db, saved)
            if call["ack_pending"]:
                ack = self.send("ack", **key)
                if (any(ack.get(k) != v for k,v in key.items()) or ack.get("acknowledged") is not True
                        or ack.get("terminal") != report or integer(ack["revision"],1) < call["revision"]):
                    unavailable()
                call.update(ack_pending=False,delivery_closed=True,revision=ack["revision"])
                self._update(saved)
            return saved


def local(service, verb, data, entity=None):
    channel = getattr(service,"fleet_chat",None)
    if not channel:
        unavailable()
    try:
        if verb=="catalog":
            return channel.catalog()[0]
        if verb=="prepare":
            return channel.prepare(data)
        saved=channel.command(entity,verb,data)
        return dict(saved,fleet_actions=actions(saved["fleet"]))
    except FleetError as exc:
        raise PythonFailure("fleet_incomplete",409,"Fleet has not confirmed this action. Check the original request and its recipient.") from exc

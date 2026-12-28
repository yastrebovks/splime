"""The owner explicitly opens a short receive window for a resident model."""
from datetime import datetime, timedelta, timezone

from spl.fleet import FleetError, closed
from spl.fleet.inference import envelope
from .fleet_chat import unavailable
from .fleet_inference import pin
from .local_python.service import PythonFailure


LIMITS = dict(input_tokens=256, output_tokens=96, active_ms=60000)


def available(receiver):
    result = []
    if receiver:
        for runtime in receiver.service.local_ai._members():
            current = runtime.loaded
            if current and current.get("state")=="loaded" and not any(s["busy"] for s in runtime.slots):
                try:
                    result.append(pin(runtime,current["profile_id"]))
                except FleetError:
                    continue
    return result


def access(service, verb, data):
    channel = getattr(service,"fleet_chat",None)
    receiver = getattr(service,"fleet_receiver",None)
    if channel is None:
        unavailable()
    try:
        subject = channel.binding()
        if receiver and (channel.transport is not receiver.transport or channel.user_token!=receiver.user_token):
            unavailable()
        if verb == "view":
            closed(data,set())
            identity = channel.send("binding")
            saved = receiver.send("receiver") if receiver else {}
            invites = channel.send("invitations")
            live = bool(receiver and receiver.pool and saved and saved["state"]=="open" and not saved["expired"]
                        and not receiver.draining.is_set() and all(receiver.pool[k]==saved[k] for k in
                            ("pool_id","pool_revision","target","authority","models","limits")))
            return dict(owner=identity["owner"],subject=subject,authority=channel.transport.authority,
                        machine=identity["peer"]["machine_id"],ready=available(receiver),limits=LIMITS,
                        pool=saved or None, accepting=live, sharing=invites["sharing"], invites=invites["items"])
        if verb in ("open","accept_invite","invite","wait"):
            service.local_python._mutation()
        if verb in ("decline","leave","withdraw","accept_invite"):
            return channel.send(verb,**data)
        if receiver is None:
            unavailable()
        if verb == "open":
            closed(data,{"model","subject","expected_revision"})
            model = data["model"]
            if data["subject"]!=subject or model not in available(receiver):
                unavailable()
            expiry = (datetime.now(timezone.utc)+timedelta(minutes=15)).isoformat()
            return receiver.receive([model["profile"]],LIMITS,envelope(LIMITS),expiry,
                                    data["expected_revision"])
        pool = receiver.send("receiver")
        if not pool:
            unavailable()
        extra = {"recipient","model"} if verb=="invite" else set()
        closed(data,{"pool_id","pool_revision","subject"} | extra)
        if data["subject"]!=subject or any(data[k]!=pool[k] for k in ("pool_id","pool_revision")):
            unavailable()
        if verb=="check":
            if pool["latest"] is None:
                unavailable()
            return receiver.reconcile({k:pool["latest"][k] for k in ("run_id","attempt")})
        current = receiver.pool and all(receiver.pool[k]==pool[k] for k in ("pool_id","pool_revision"))
        if verb in ("revoke","pause"):
            if current:
                return receiver.drain(immediate=verb=="revoke")
            return receiver.send(verb,pool_id=pool["pool_id"],pool_revision=pool["pool_revision"])
        if not current or receiver.draining.is_set() or pool["expired"] or pool["state"]!="open":
            unavailable()
        if verb=="wait":
            return receiver.wait() or {}
        if verb=="invite" and data["model"] in pool["models"]:
            return receiver.send("invite",pool_id=pool["pool_id"],pool_revision=pool["pool_revision"],
                terms=dict(models=[data["model"]],limits=pool["limits"],ceilings=envelope(pool["limits"])),
                recipient=data["recipient"],expires_at=pool["expires_at"])
        unavailable()
    except FleetError as exc:
        if exc.code == "unread_result":
            raise PythonFailure("fleet_unread_result",409,"An answer is still awaiting delivery.") from exc
        raise PythonFailure("fleet_access_changed",409,"The connection or access changed. Read current terms again.") from exc

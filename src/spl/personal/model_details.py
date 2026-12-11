"""Read-only references for the selected model detail; no runtime polling."""

from .database import decode


def access_matches(access, profile):
    if profile in access.get("profiles", []):
        return "Approved chat profile"
    tasks = [task for task, rule in access.get("tasks", {}).items() if profile in rule.get("profiles", [])]
    return "Approved task profile: " + ", ".join(tasks) if tasks else None


def details(service, profile):
    uses = []
    functions = {}
    with service.store.transaction() as conn:
        for row in conn.execute("SELECT id FROM function_versions WHERE json_extract(body,'$.state')='approved'"):
            saved = service.local_python.functions.get(row[0], conn)
            if saved["state"] != "approved":
                continue
            reason = access_matches(saved.get("model_access", {}), profile["id"])
            functions[saved["function_ref"]["version_id"]] = reason
            if reason:
                uses.append(
                    {
                        "kind": "Function",
                        "title": saved["name"],
                        "version": saved["version"],
                        "url": "#function/" + saved["id"],
                        "reason": reason,
                    }
                )
        for agent in service.agents.list(all_versions=True, connection=conn):
            if agent["state"] != "approved":
                continue
            definition = agent["definition"]
            reasons = []
            if definition["model_profile"] == profile["id"]:
                reasons.append("Agent model")
            for tool in definition["tools"]:
                if tool.get("task_profile") == profile["id"]:
                    reasons.append("Selected task-tool profile")
                elif tool.get("task_profile", "auto") == "auto" and functions.get(
                    tool.get("function_ref", {}).get("version_id")
                ):
                    reasons.append("Approved on-demand tool profile; Auto pins at run start")
            if reasons:
                uses.append(
                    {
                        "kind": "Agent",
                        "title": agent["name"],
                        "version": agent["version"],
                        "url": "#agent/" + agent["id"],
                        "reason": "; ".join(dict.fromkeys(reasons)),
                    }
                )
        for row in conn.execute("SELECT body FROM chats"):
            chat = decode(row[0])
            if chat.get("backend") == "local" and chat.get("model") == profile["id"]:
                uses.append(
                    {
                        "kind": "Chat",
                        "title": chat.get("title") or "Conversation",
                        "url": "#chat/" + chat["id"],
                        "reason": "Selected model",
                    }
                )
    profile = {**profile, "used_by": uses}
    all_profiles = service.local_ai.all_profiles()
    profile["components"] = [
        {
            **component,
            "shared_with": [
                {"id": p["id"], "title": p["title"]}
                for p in all_profiles
                if p["id"] != profile["id"]
                and not p.get("deleted")
                and any(c["sha256"] == component["sha256"] for c in p["components"])
            ],
        }
        for component in profile["components"]
    ]
    return profile

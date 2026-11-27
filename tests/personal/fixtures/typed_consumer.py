from spl.personal import PersonalStore


def use_store(store: PersonalStore) -> None:
    with store as opened:
        opened.task("019a0000-0000-7000-8000-000000000001")
        opened.pending_intent("019a0000-0000-7000-8000-000000000002", "admit")

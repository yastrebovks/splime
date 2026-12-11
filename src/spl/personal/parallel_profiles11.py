"""Authenticated service facade over the existing Host qualification/selection."""

from spl.daemon import parallel_profiles11 as h


class ParallelProfiles:
    def __init__(self, service):
        self.service = service
        h.install(service.host)

    @property
    def actor(self):
        s = self.service.store
        return dict(
            home=str(s.home),
            installation_id=s.installation_id,
            project_id=s.project_id,
            owner_id=s.owner_id,
            task_profile_digest=getattr(self.service.engine, "profile_digest", None),
        )

    def view(self):
        return h.view(self.service.host, self.actor)

    def preview(self, body):
        return h.preview(self.service.host, self.actor, body)

    def commit(self, body):
        return h.commit(self.service.host, self.actor, body)

    def operation(self, op):
        return h.operation(self.service.host, self.actor, op)

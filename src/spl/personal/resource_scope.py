"""Inherited policy/cancellation for existing execution owners, not an executor.

No reservations live here. Callers pass their actual owner's reservation and
positive END into child(); Personal/Host remain the only resource accounting.
"""
from dataclasses import dataclass
from .local_python.service import PythonFailure


@dataclass(frozen=True)
class ResourceScope:
    owner_id: str
    limits: tuple = ()
    ancestry: tuple = ()
    cancelled: tuple = ()

    def __deepcopy__(self,memo):return self

    def snapshot(self):
        return {'owner_id':self.owner_id,'parent_id':self.ancestry[-1] if self.ancestry else None,
                'ancestry':list(self.ancestry),'limits':dict(self.limits)}

    def guard(self,demand=None):
        if any(check() for check in self.cancelled):
            raise PythonFailure('resource_scope_cancelled',409,'The parent or this work was cancelled. No new child work can start.')
        caps=dict(self.limits)
        for key,value in (demand or {}).items():
            if key in caps and type(value) is int and value>caps[key]:
                error=PythonFailure('resource_scope_limit',409,'This step exceeds its inherited '+key.replace('_',' ')+' budget. Review the parent process budget.')
                error.details={'reason_code':'inherited_budget','owner_id':self.owner_id,'resource':key,'limit':caps[key],'requested':value}
                raise error

    def child(self,owner_id,*,limits=None,cancelled=None,parent_hold=None,child_demand=None,parent_end_confirmed=False):
        self.guard()
        # A coordinator must yield a permit needed by its child. A predicted
        # release or socket close is not authority to hand it over.
        overlap=[key for key,value in (parent_hold or {}).items()
                 if type(value) is int and value>0 and (child_demand or {}).get(key,0)>0]
        if overlap and not parent_end_confirmed:
            error=PythonFailure('parent_resource_yield_required',409,'Confirm release of the parent resource before waiting for its child.')
            error.details={'reason_code':'parent_resource_yield','owner_id':self.owner_id,'resources':overlap}
            raise error
        caps=dict(self.limits)
        for key,value in (limits or {}).items():
            if type(value) is not int or value<0:raise ValueError('Resource budgets must be nonnegative integer amounts.')
            caps[key]=min(caps[key],value) if key in caps else value
        return ResourceScope(owner_id,tuple(sorted(caps.items())),(*self.ancestry,self.owner_id),
                             (*self.cancelled,*((cancelled,) if cancelled else ())))

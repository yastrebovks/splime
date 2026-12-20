"""Reviewed Agent proposals over existing Home, Agent and calendar owners.

These tools never approve code/Agents, change owner policy or execute work at
save time. Persistent automation always needs an exact owner proposal review.
"""
from copy import deepcopy
from datetime import datetime
from itertools import islice

from .local_python.service import PythonFailure
from .errors import PersonalError
from .validation import digest
from .calendar10 import calendar, instants, describe
from . import home_actions


def tool(name, description, properties, required):
    return {'type':'function','function':{'name':name,'description':description,
            'parameters':{'type':'object','additionalProperties':False,'properties':properties,'required':required}}}


ID={'type':'string','minLength':1}
INTEGER={'type':'integer','minimum':1}
TOOLS=[
    tool('spl_propose_agent','Propose a new ordinary saved Agent draft or a new draft of an allowed Agent. Owner review is required. This never approves or runs the draft; active Agent families cannot be changed.',
         {'agent_id':{'type':['string','null']},'expected_definition_digest':{'type':['string','null']},'definition':{'type':'object'}},
         ['agent_id','expected_definition_digest','definition']),
    tool('spl_pin_home','Propose adding or removing a shortcut to an exact saved process version on Home. Owner review is required; this does not run the process or grant permissions.',
         {'process_id':ID,'version':INTEGER,'expected_revision':{'type':'integer','minimum':0},'action':{'enum':['pin','unpin']}},
         ['process_id','version','expected_revision','action']),
    tool('spl_schedules','Read allowed process schedules and the current Home revision. Metadata only; no work is executed.',{},[]),
    tool('spl_schedule_create','Propose a finite recurring schedule for an allowed exact saved process version and durable static inputs. The owner reviews the timezone, future starts, code, rights, inputs and expiry before enabling it. No immediate run.',
         {'process_id':ID,'version':INTEGER,'inputs':{'type':'object'},'timeout':{'type':'number','exclusiveMinimum':0},
          'calendar':{'type':'object'},'expires_at':{'type':'string'}},
         ['process_id','version','inputs','timeout','calendar','expires_at']),
    tool('spl_schedule_change','Propose pausing, resuming, revoking or editing the calendar of an allowed process schedule. The exact target, input bindings and permission expiry stay pinned. Owner review is required; editing never starts missed work.',
         {'schedule_id':ID,'revision':INTEGER,'action':{'enum':['pause','resume','revoke','cancel','edit']},'calendar':{'type':'object'}},
         ['schedule_id','revision','action']),
]
TOOL_NAMES=frozenset(item['function']['name'] for item in TOOLS)


def fail(code,message,status=403):raise PythonFailure(code,status,message)


def checked_calendar(value):
    try:return calendar(value)
    except PersonalError:
        error=PythonFailure('schedule_calendar_invalid',422,'Choose a valid once/daily calendar with a timezone and a finite end for daily repetition.')
        error.field='calendar'
        raise error from None


class AgentAutomation:
    def __init__(self,manager):
        self.manager=manager
        self.agents=manager.agents
        self.service=self.agents.service

    def operation(self,run,call):
        # Stable controller-owned idempotency key across approval, reconnect and
        # a lost tool response. Model text cannot choose somebody else's key.
        return self.manager.operation(run,call)

    def right(self,entity,flag):
        run=self.agents._check(entity);config=self.manager.right(run)
        if not config.get(flag):fail('management_scope_denied','This Agent version does not permit '+('automation proposals.' if flag=='allow_automation' else 'saved Agent draft proposals.'))
        return run,config

    def review(self,entity,call,summary,callback):
        # A model's boolean or a phrase inside a document is not user intent.
        # The exact pending review establishes intent even in management Auto.
        descriptions={'propose_agent':'Save an ordinary unapproved Agent draft','pin_home':'Pin a saved process to Home','unpin_home':'Remove the saved process shortcut from Home','create_schedule':'Enable a finite process schedule','change_schedule':'Change an existing process schedule'}
        summary={'summary':descriptions[summary['action']],
                 'scope':'This exact action only. Saving or pinning never approves code, grants MCP access or starts work.',**summary}
        return self.manager.proposal(entity,call,summary,lambda:self.manager.project(callback(),self.agents._check(entity)),force_review=True)

    def _schedule(self,run,sid):
        saved=next((s for s in self.service.native_schedules.list() if s['id']==sid),None)
        if saved is None:fail('missing_entity','This schedule is unavailable.',404)
        snap=saved['snapshot']
        if snap['kind']!='process':fail('management_scope_denied','This tool manages only explicitly selected saved process schedules.')
        self.manager.process(run,snap['entity'],snap['version'])
        return saved

    def _source_inputs(self,run,config,inputs):
        from .task_models import TaskModels
        allowed={(ref['source_id'],ref['revision']) for ref in config['sources']}
        def check(value):
            if isinstance(value,dict):
                if set(value)=={'source_id','revision'}:
                    if (value['source_id'],value['revision']) not in allowed:fail('management_source_denied','Choose an exact saved source revision allowed by this Agent version.')
                    source=self.service.sources.get(value['source_id'],value['revision'])
                    if source['availability']['state']!='ready':fail('source_missing','This saved source is unavailable. Restore its exact input before scheduling.',409)
                    return
                for child in value.values():check(child)
            elif isinstance(value,list):
                for child in value:check(child)
        check(inputs)
        if list(TaskModels._refs(inputs)):fail('schedule_durable_source_required','Save temporary attachments as a durable Source and select its exact revision before recurring use.',422)

    def execute(self,entity,call):
        name=call['name'];args=deepcopy(call['arguments'])
        flag='allow_agent_drafts' if name=='spl_propose_agent' else 'allow_automation'
        run,config=self.right(entity,flag);operation=self.operation(run,call)
        if name=='spl_schedules':
            self.agents._reserve(entity,tool_calls=1)
            home=home_actions.home(self.service);values=[]
            for saved in self.service.native_schedules.list():
                snap=saved['snapshot']
                if snap['kind']!='process':continue
                try:self.manager.process(run,snap['entity'],snap['version'])
                except PythonFailure as error:
                    if error.code!='management_scope_denied':raise
                    continue
                values.append({key:deepcopy(saved[key]) for key in ('id','revision','status','calendar','expires_at','preview','paused','revoked')})
                values[-1]['target']={key:deepcopy(snap[key]) for key in ('kind','entity','name','version','source_inputs','budgets','timeout')}
            return self.manager.project({'schedules':values,'home_revision':home['revision']},run)
        if name=='spl_propose_agent':
            target=args['agent_id'];definition=self.agents._definition(args['definition'])
            with self.agents.transaction() as c:
                accepted=self.agents._prior(c,{'operation_id':operation,'agent_id':target,'definition':definition})
            if target is None:
                if args['expected_definition_digest'] is not None:fail('agent_draft_conflict','A new Agent has no previous definition digest.',422)
            else:
                if target not in config['agents']:fail('management_scope_denied','Choose an exact Agent version allowed by this Agent.')
                original=self.agents.get(target)
                if original['definition_digest']!=args['expected_definition_digest']:fail('agent_draft_conflict','The Agent definition changed. Review the exact current version.',409)
                ancestor=run
                while ancestor:
                    active=self.agents.get(ancestor['pinned']['id'])
                    if active['agent_id']==original['agent_id']:fail('agent_self_edit_denied','An active Agent or its delegate cannot rewrite its own active family. Create a separate draft for owner review.')
                    ancestor=self.agents._read(ancestor['parent_run_id']) if ancestor.get('parent_run_id') else None
                latest=next(a for a in self.agents.list(all_versions=True) if a['agent_id']==original['agent_id'])
                if latest['id']!=target and not accepted:fail('agent_draft_conflict','Another draft or version already exists. Review the latest Agent before proposing another change.',409)
            if accepted:
                existing=self.agents.get(accepted)
                return self.manager.project({'kind':'AgentDraft','id':existing['id'],'version':existing['version'],'name':existing['name'],'state':existing['state'],'definition_digest':existing['definition_digest'],'approval_required':True,'executed':False},run)
            def publish():
                self.right(entity,'allow_agent_drafts')
                body={'operation_id':operation,'agent_id':target,'definition':definition}
                with self.agents.transaction() as c:prior=self.agents._prior(c,body)
                if target is not None:
                    latest=next(a for a in self.agents.list(all_versions=True) if a['agent_id']==original['agent_id'])
                    if latest['id']!=target and not prior:fail('agent_draft_conflict','The Agent changed while this proposal waited. Your proposed definition is kept in the trace.',409)
                saved=self.agents.publish(body)
                return {'kind':'AgentDraft','id':saved['id'],'version':saved['version'],'name':saved['name'],'state':saved['state'],'definition_digest':saved['definition_digest'],'approval_required':True,'executed':False}
            return self.review(entity,call,{'action':'propose_agent','target':target,'definition':definition,'definition_digest':digest(definition),'approval':'separate ordinary Agent version approval; this proposal never approves or runs it'},publish)
        if name=='spl_pin_home':
            self.manager.process(run,args['process_id'],args['version'])
            prior=self.service.studio.read('home-command/'+operation)
            if prior:return self.manager.project(prior['result'],run)
            command={'operation_id':operation,'action':args['action']+'_process','expected_revision':args['expected_revision'],'process_id':args['process_id'],'version':args['version']}
            def pin():
                current,_=self.right(entity,'allow_automation');self.manager.process(current,args['process_id'],args['version'])
                return home_actions.home(self.service,command)
            return self.review(entity,call,{'action':args['action']+'_home','process_id':args['process_id'],'version':args['version'],'expected_revision':args['expected_revision'],'execution':'none; presentation only'},pin)
        if name=='spl_schedule_create':
            if not config['allow_run']:fail('management_scope_denied','Recurring execution also requires the saved process execution grant.')
            item=self.manager.process(run,args['process_id'],args['version']);self.manager.graph_right(run,item['graph'])
            prior=self.service.studio.read('native-schedule-command/'+operation)
            if prior:return self.manager.project(prior['result'],run)
            self._source_inputs(run,config,args['inputs'])
            snapshot=self.service.native_schedules.snapshot('process',args['process_id'],args['inputs'],args['timeout'],process_version=args['version'])
            cal=checked_calendar(args['calendar']);now=self.service.scheduler.clock()
            try:
                expiry=datetime.fromisoformat(args['expires_at'].replace('Z','+00:00'))
                if expiry.utcoffset() is None or not 0<(expiry-now).total_seconds()<=30*86400:raise ValueError()
            except (ValueError,TypeError,AttributeError):fail('schedule_expiry','Choose a timezone-aware permission expiry within 30 days.',422)
            preview=[describe(slot,cal['timezone']) for slot in islice((slot for slot in instants(cal,after=now.isoformat().replace('+00:00','Z')) if datetime.fromisoformat(slot.replace('Z','+00:00'))<expiry),3)]
            if not preview:fail('schedule_no_future_start','Choose a future start before this permission expires.',422)
            body={'operation_id':operation,'kind':'process','entity':args['process_id'],'process_version':args['version'],'inputs':args['inputs'],'timeout':args['timeout'],'calendar':cal,'expires_at':args['expires_at'],'consent':True}
            def save():
                current,right=self.right(entity,'allow_automation');actual_process=self.manager.process(current,args['process_id'],args['version']);self.manager.graph_right(current,actual_process['graph']);self._source_inputs(current,right,args['inputs'])
                actual=self.service.native_schedules.snapshot('process',args['process_id'],args['inputs'],args['timeout'],process_version=args['version'])
                if digest(actual)!=digest(snapshot):fail('schedule_pin_changed','The exact process requirements changed during review. Review a new proposal.',409)
                return self.service.native_schedules.save(body)
            review={'action':'create_schedule','target':{key:deepcopy(snapshot[key]) for key in ('kind','entity','name','version','source_inputs','budgets','timeout')},'calendar':cal,'preview':preview,'expires_at':args['expires_at'],'plan':snapshot['plan'],'permissions':'reusable approved exact versions only; owner can pause or revoke; no immediate run'}
            return self.review(entity,call,review,save)
        if name=='spl_schedule_change':
            saved=self._schedule(run,args['schedule_id'])
            if args['action'] in {'resume','edit'}:
                if not config['allow_run']:fail('management_scope_denied','Enabling or moving future executions requires the saved process execution grant.')
                self._source_inputs(run,config,saved['snapshot']['source_inputs'])
                self.manager.graph_right(run,self.manager.process(run,saved['snapshot']['entity'],saved['snapshot']['version'])['graph'])
            prior=self.service.studio.read('native-schedule-command/'+operation)
            if prior:return self.manager.project(prior['result'],run)
            if saved['revision']!=args['revision']:fail('revision_conflict','Refresh the schedule before proposing a change.',409)
            body={'operation_id':operation,'revision':args['revision'],'action':args['action']}
            if args['action']=='edit':body.update(calendar=checked_calendar(args.get('calendar')),consent=True)
            elif 'calendar' in args:fail('invalid_schema','Provide a calendar only for an edit.',422)
            def change():
                current,right=self.right(entity,'allow_automation');actual=self._schedule(current,args['schedule_id'])
                if args['action'] in {'resume','edit'}:
                    if not right['allow_run']:fail('management_scope_denied','Recurring execution is no longer allowed.')
                    self._source_inputs(current,right,actual['snapshot']['source_inputs'])
                    self.manager.graph_right(current,self.manager.process(current,actual['snapshot']['entity'],actual['snapshot']['version'])['graph'])
                return self.service.native_schedules.change(args['schedule_id'],body)
            return self.review(entity,call,{'action':'change_schedule','schedule_id':saved['id'],'revision':saved['revision'],'change':body,'target':saved['snapshot'],'expires_at':saved['expires_at'],'calendar':body.get('calendar',saved['calendar']),'execution':'none; cancelling stops only exact existing occurrences'},change)
        fail('management_tool_missing','This automation tool is unavailable.',422)

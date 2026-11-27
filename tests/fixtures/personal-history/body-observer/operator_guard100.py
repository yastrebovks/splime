"""Exact stage16 operator boundary. Pure helpers have no runtime side effects."""
from pathlib import Path
import ast,fcntl,hashlib,io,json,os,sqlite3,stat,tarfile,time

TERMINAL={'succeeded','failed','cancelled','expired'}

def require(ok,code,**details):
    if not ok:raise RuntimeError(code+':'+json.dumps(details,ensure_ascii=False,default=str))

def read_bytes(path,maximum=8<<20):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,'rb')as f:
        st=os.fstat(f.fileno())
        require(stat.S_ISREG(st.st_mode)and st.st_uid==os.getuid()and st.st_nlink==1 and st.st_size<=maximum,'unsafe_operator_input')
        body=f.read(maximum+1);require(len(body)<=maximum,'operator_input_bound');return body

def read(path):return json.loads(read_bytes(path))
def sha(path):
    h=hashlib.sha256();size=0
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    with os.fdopen(fd,'rb')as f:
        st=os.fstat(f.fileno());require(stat.S_ISREG(st.st_mode)and st.st_uid==os.getuid(),'unsafe_pinned_input')
        while b:=f.read(1<<20):h.update(b);size+=len(b)
    return dict(bytes=size,sha256=h.hexdigest())

def durable(path,value):
    body=(json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)+'\n').encode()
    path=Path(path);fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'wb')as f:f.write(body);f.flush();os.fsync(f.fileno())
    fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:os.fsync(fd)
    finally:os.close(fd)

def owner_output(suite,args):
    raw=lambda x:json.dumps(x,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)
    matches=[c['expected']['output']for c in suite['cases']if c['expected']['kind']=='success'and raw(c['input'])==raw(args)]
    require(matches and all(raw(x)==raw(matches[0])for x in matches),'explicit_owner_output_criterion_required')
    return matches[0]

def planned_outputs(suites,calls):
    # This is invoked by the actual preflight, before any preparation Task.
    return [dict(name=c['name'],caller=c['caller_id'],arguments=c['arguments'],expected_output=owner_output(suites[c['owner_home']],c['arguments']))for c in calls if c['kind']=='ordinary']

def body_archive(raw,*,n,nonce):
    """Read one bounded regular member as DATA. Never extract or follow links."""
    require(type(raw)is bytes and len(raw)<=32768,'body_archive_bound')
    try:
        with tarfile.open(fileobj=io.BytesIO(raw),mode='r:')as archive:
            members=archive.getmembers()
            require(len(members)==1,'body_archive_members')
            member=members[0]
            require(member.name=='splime-body96-'+str(n)+'.json'and member.isfile()and 0<member.size<=2048,'body_archive_member')
            value=json.loads(archive.extractfile(member).read(2049))
    except (tarfile.TarError,ValueError,TypeError,UnicodeError)as e:raise RuntimeError('body_archive_invalid')from e
    require(type(value)is dict and set(value)=={'kind','n','nonce','pid','entered_mono_ns'}and value['kind']=='SPLIME_CORE_BODY96'and value['n']==n and type(value['n'])is int and value['nonce']==nonce and type(value['pid'])is int and value['pid']>0 and type(value['entered_mono_ns'])is int and value['entered_mono_ns']>0,'body_identity_changed')
    return value

def observe_body(*args,**kwargs):
    from observer100 import observe_body as observe
    return observe(*args,**kwargs)

def construct_service(ctx,key,constructor,*args,**kwargs):
    """Keep the ORIGINAL partial service if constructor cleanup was incomplete."""
    def keep(value):
        if isinstance(ctx,dict):ctx[key]=value
        else:setattr(ctx,key,value)
    try:value=constructor(*args,**kwargs)
    except BaseException as exc:
        value=getattr(exc,'incomplete_service',None)
        if value is not None:
            keep(value)
            failures=ctx.setdefault('_constructor_failures95',{})if isinstance(ctx,dict)else getattr(ctx,'_constructor_failures95',None)
            if failures is None:failures={};setattr(ctx,'_constructor_failures95',failures)
            failures[key]=value
        raise
    keep(value);return value

def incomplete_cleanup(ctx):
    """Address retained constructor objects once; no replacement controller."""
    failures=ctx.get('_constructor_failures95',{})if isinstance(ctx,dict)else getattr(ctx,'_constructor_failures95',{})
    errors=[]
    for key,value in failures.items():
        if getattr(value,'_closed',False):continue
        try:value.close()
        except BaseException as exc:errors.append(dict(owner=key,type=type(exc).__name__,unknown=True))
    return errors

def serial_snapshot(s):
    if s is None:return dict(open=False,holds=False,uncertainty=False,live_children=[])
    if getattr(s,'_closed',False):return absent_controller_snapshot(s.store.home,s.host.root)
    try:
        with s.host.transaction()as c:
            uncertain=bool(c.execute("SELECT 1 FROM allocations WHERE uncertainty IS NOT NULL OR state='quarantined'").fetchone()or c.execute("SELECT 1 FROM file_io WHERE state IS NOT 'ended'").fetchone())
            children=[dict(r)for r in c.execute("SELECT key,state,scope,no_start_proven FROM allocations WHERE state NOT IN('released','cancelled','expired','queued')AND (key LIKE 'sandbox12:%'OR scope LIKE 'personal07:%'OR scope LIKE 'context09:%'OR scope LIKE 'personal:%')")]
        return dict(open=True,uncertainty=uncertain,live_children=children,holds=any(t['effect_hold_refs']for t in s.tasks()))
    except BaseException as exc:
        return dict(open=True,holds=True,uncertainty=True,live_children=[],readback_error=type(exc).__name__)

def phase_deadline(activation,definition,*,now_wall,now_mono,cleanup_reserve):
    # The original wall bound includes cleanup. GO is cut off earlier; END
    # observation can use its reserved interval without extending activation.
    wall=activation['operator_deadline']-(0 if definition.get('cleanup')else cleanup_reserve)
    return min(now_mono+definition['max_wall_seconds'],now_mono+max(0,wall-now_wall))

def bounded_measurement(value,maximum):
    raw=(json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)+'\n').encode()
    if len(raw)<=maximum:return value
    return dict(measurement='NOT_OBSERVED',reason='bounded_sample_frame_exceeded',original_bytes=len(raw),original_sha256=hashlib.sha256(raw).hexdigest(),hard_peak_claim=False)

def absent_controller_snapshot(home,host_root,identity=None):
    """Missing Python handle never proves the ORIGINAL effects/owner ended."""
    try:
        with sqlite3.connect((Path(host_root)/'host.sqlite3').as_uri()+'?mode=ro',uri=True)as c:
            if identity is not None:require(c.execute('SELECT authority_id FROM authority WHERE id=1').fetchone()[0]==identity['authority_id'],'absent_authority_identity_changed')
            uncertain=bool(c.execute("SELECT 1 FROM allocations WHERE state NOT IN('released','cancelled','expired','queued')OR uncertainty IS NOT NULL").fetchone()or c.execute("SELECT 1 FROM allocations WHERE state IN('cancelled','expired','queued')AND(no_start_proven<>1 OR process IS NOT NULL OR prep IS NOT NULL)").fetchone()or c.execute("SELECT 1 FROM file_io WHERE state IS NOT 'ended'").fetchone()or c.execute('SELECT 1 FROM authority WHERE active<>0').fetchone())
        from spl.personal.accounting_readback97 import terminal_snapshot
        canonical=terminal_snapshot(home,host_root,identity)
        holds=bool(any(h['resolved']!=1 for h in canonical['holds']))
        fd=os.open(Path(home)/'controller11.lock',os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        try:
            info=os.fstat(fd);require(stat.S_ISREG(info.st_mode)and info.st_uid==os.getuid()and info.st_nlink==1,'controller_lock_identity')
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB);fcntl.flock(fd,fcntl.LOCK_UN)
        finally:os.close(fd)
        return dict(open=False,holds=holds,uncertainty=uncertain,live_children=[],scope='read-only retained canonical effects; not a positive END authority')
    except BaseException as exc:return dict(open=False,holds=True,uncertainty=True,live_children=[],readback_error=type(exc).__name__)

class PhaseDAG:
    """A known pre-effect refusal blocks dependents, not independent phases.

    Intent is single-use even after a lost acknowledgement. Cleanup never
    depends on PASS. Only END/readback may resume an unknown original phase.
    """
    def __init__(self,definitions,history=None):
        self.definitions=definitions;self.history=dict(history or{})
        require(set(self.history)<=set(definitions),'foreign_phase')
        for key,value in definitions.items():require(set(value['depends'])<=(set(definitions)-{key}),'phase_dependencies')
    def eligible(self,name):
        require(name in self.definitions,'closed_phase_set')
        if name in self.history:return False
        row=self.definitions[name]
        return row.get('cleanup',False)and not row.get('requires_pass',False)or all(self.history.get(x,{}).get('state')=='PASS'for x in row['depends'])
    def intent(self,name):
        require(self.eligible(name),'phase_order_or_consumed_no_new_key')
        self.history[name]=dict(state='INTENT_NOT_END')
    def finish(self,name,state,receipt):
        require(self.history.get(name,{}).get('state')=='INTENT_NOT_END'and state in{'PASS','KNOWN_REFUSAL_NO_EFFECT','FAIL_ENDED','UNKNOWN_HELD'},'phase_result')
        self.history[name]=dict(state=state,receipt=receipt)

def paid_potential(tasks,ledger,limits):
    # Potential stays at original reservation caps after unknown/positive END.
    require(len(tasks)<=limits['tasks']and len(ledger)<=limits['actions'],'canonical_slots')
    require(sum(r['active_ms']for r in ledger)<=limits['canonical_ms'],'canonical_time_cap')
    require(sum(r['tokens']for r in ledger)<=limits['charged_tokens'],'canonical_token_cap')
    require(all(r['state']in{'reserved','charged','unknown','not_accepted'}for r in ledger),'unknown_ledger_state')
    return dict(tasks=len(tasks),actions=len(ledger),reserved_ceiling_ms=sum(r['active_ms']for r in ledger),reserved_ceiling_tokens=sum(r['tokens']for r in ledger),actual_ms=sum(r.get('actual_ms')or 0 for r in ledger),unknown_rows=sum(r['state']=='unknown'or r['state']=='charged'and(r.get('actual_ms')is None or r.get('actual_tokens')is None)for r in ledger))

def authorization(root):
    root=Path(root);grant=read(root/'GRANT_PROPOSAL.json');auth=read(root/'AUTHORIZATION.json');entry=effective_entrypoints(root);gate=read(entry['current_gate'])
    require(auth['grant_sha256']==sha(root/'GRANT_PROPOSAL.json')['sha256'],'exact_durable_authorization_required')
    require(gate['status']=='PASS_PRE_ACTUAL_OPERATOR'and gate['grant']==sha(root/'GRANT_PROPOSAL.json'),'independent_same_candidate_gate_required')
    for name,pin in entry['files'].items():require(sha(root/name)==pin,'operator_changed',path=name)
    for name,pin in gate['files'].items():require(sha(root/name)==pin,'preflight_pin_changed',path=name)
    require(grant['candidate']==sha(Path(read(root/'CANDIDATE.json')['path'])/'bindings.json'),'candidate_changed')
    from party100 import check
    check(root,grant)
    return grant


def coordinator_static_sha(path):
    tree=ast.parse(read_bytes(path).decode())
    tree.body=[n for n in tree.body if not(isinstance(n,ast.ClassDef)and n.name in {'WorkerSession','CoordinatorSession'})]
    return hashlib.sha256(ast.dump(tree,include_attributes=False).encode()).hexdigest()


def effective_entrypoints(root):
    """At most2 independently gated operator repairs, same installed product.

    This narrow lane changes no SDK, grant, model, authorities, keys, plan,
    Task budget, effects, activation or deadline. A consumed phase is never
    made runnable again. Each replacement is durably bound before the next call.
    """
    root=Path(root);entry=read(root/'ENTRYPOINTS.json');grant=read(root/'GRANT_PROPOSAL.json');lane=grant['operator_repair_lane']
    require(sha(root/'ENTRYPOINTS.json')=={k:grant['entrypoints'][k]for k in ('bytes','sha256')},'initial_entrypoint_binding_changed')
    require(all(p.name in {'OPERATOR_REPAIR_BINDING_'+str(n).zfill(2)+'.json'for n in range(1,lane['max_bindings']+1)}for p in root.glob('OPERATOR_REPAIR_BINDING_*.json')),'extra_repair_binding_ordinal')
    expected=entry['files'];gate_path=root/'independent-review/PRE_ACTUAL.json'
    for ordinal in range(1,lane['max_bindings']+1):
        path=root/('OPERATOR_REPAIR_BINDING_'+str(ordinal).zfill(2)+'.json')
        if not path.exists():
            require(not any((root/('OPERATOR_REPAIR_BINDING_'+str(n).zfill(2)+'.json')).exists()for n in range(ordinal+1,lane['max_bindings']+1)),'repair_binding_gap')
            break
        value=read(path);require(value['ordinal']==ordinal and value['grant_sha256']==sha(root/'GRANT_PROPOSAL.json')['sha256']and value['candidate']==grant['candidate'],'repair_grant_or_candidate_changed')
        require(value['previous_files']==expected and set(value['files'])==set(expected),'repair_lineage_changed')
        changed={n for n in expected if value['files'][n]!=expected[n]};require(bool(changed)and changed<=set(lane['allowed_operator_files']),'repair_scope_changed')
        if 'coordinator100.py'in changed:require(coordinator_static_sha(root/'coordinator100.py')==lane['coordinator_outside_classes_sha256'],'live_transport_bootstrap_not_mutable')
        require(value['new_keys']==value['new_effects']==value['new_Tasks']==value['new_POSTs']==0 and value['activation']==sha(root/'ACTIVATION.json'),'repair_expands_effects_or_activation')
        require(set(value['affected_phases'])<=set(grant['phases'])and value['reason']in lane['allowed_reasons'],'repair_not_related')
        relative=Path(value['independent_gate']['path']);require(not relative.is_absolute()and '..'not in relative.parts,'repair_gate_path_denied')
        gate_path=root/relative;require(gate_path==gate_path.resolve()and gate_path.is_relative_to(root/'independent-review')and sha(gate_path)=={k:value['independent_gate'][k]for k in ('bytes','sha256')},'repair_independent_gate_changed')
        gate=read(gate_path);require(gate['status']=='PASS_PRE_ACTUAL_OPERATOR'and gate['grant']==sha(root/'GRANT_PROPOSAL.json')and gate['files']==value['files']and gate['source_installed_targeted_PASS']is True and gate['same_candidate_and_finite_caps']is True,'repair_gate_incomplete')
        expected=value['files']
    for name,pin in expected.items():require(sha(root/name)==pin,'current_operator_changed',path=name)
    return dict(entry,files=expected,current_gate=str(gate_path))

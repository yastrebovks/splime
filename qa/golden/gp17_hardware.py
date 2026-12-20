#!/usr/bin/env python3
"""Real host readings and public SDK/CLI agree with the Personal profile."""
import json, subprocess, sys, gzip, os
from pathlib import Path
import psutil
from support import Personal, main


def assessment_constraints(m):
    """Check the numeric assessment even when placement overrides its labels."""
    memory=m['fit'].get('memory_assessment');constraints=[]
    if not memory:return constraints
    demand=memory['memory_bytes'];limits=memory['limits'];hard=memory['hard_exceeded']
    minimum=memory['physical_minimum_bytes']
    assert type(demand) is int and demand>=0 and isinstance(hard,list),m['id']
    assert all(value is None or type(value) is int and value>=0 for value in limits.values()),m['id']
    assert type(limits['Personal memory limit']) is int,m['id']
    assert minimum is None or type(minimum) is int and minimum>=0,m['id']
    assert memory['known_lower_bound_bytes']==minimum,m['id']
    assert memory['planned_reservation_bytes']==memory['reserved_bytes']==demand,m['id']
    assert memory['reservation_confirmed'] is False,m['id']
    # A planned reservation exceeding a configured budget is a hard policy
    # limit. Only a verified lower bound proves physical impossibility; an
    # estimate alone must not be relabelled as hardware capacity.
    expected=set()
    if demand>limits['Personal memory limit']:expected.add('Personal memory limit')
    physical=limits['physical memory after the OS reserve']
    if minimum is not None and physical is not None and minimum>physical:expected.add('physical memory after the OS reserve')
    vm=limits.get('Docker VM memory')
    if vm is not None and demand>vm:expected.add('Docker VM memory')
    assert set(hard)==expected and len(hard)==len(expected),m['id']
    assert type(memory['physical_memory_bytes']) is int and memory['physical_memory_bytes']>0,m['id']
    if 'Personal memory limit' in hard:constraints.append('configured_budget')
    if 'physical memory after the OS reserve' in hard:constraints.append('hardware_capacity')
    if 'Docker VM memory' in hard:constraints.append('docker_allocation')
    return constraints


def validate_fit(m):
    """Assert resource facts, then their presentation; a budget is not hardware."""
    fit=m['fit'];capacity=fit['capacity']['status'];available=fit['availability']['status']
    required=fit['terms']['resident_bytes'];memory=fit.get('memory_assessment')
    constraints=assessment_constraints(m)
    assert required is None or type(required) is int and required>=0,m['id']
    assert type(fit['capacity']['bytes']) is int and fit['capacity']['bytes']>=0, m['id']
    docker=fit['estimate_placement']=='docker'
    if docker and capacity=='Not assessed: Docker is unavailable':
        assert fit['status']=='Unknown' and fit['capacity']['bytes']==0,m['id']
        assert available=='Waiting for Docker' and fit['availability']['hint'],m['id']
        return {'blocking_constraints':constraints+['runtime_unavailable']}
    if required is None:
        assert fit['status']=='Unknown' and fit['terms']['unknown_memory_terms'],m['id']
        assert fit['terms']['physical_minimum_bytes'] is None,m['id']
        assert capacity=='Not assessed: incomplete GGUF memory geometry',m['id']
        assert available=='Not assessed: incomplete GGUF memory geometry',m['id']
        return {'blocking_constraints':constraints+['estimate_incomplete']}
    if docker:
        assert type(fit['memory_class_bytes']) is int and fit['memory_class_bytes']>0,m['id']
        assert memory,m['id']
        personal=memory['limits']['Personal memory limit'];vm=fit['memory_class_bytes'];limit=min(vm,personal)
        if required>limit:
            assert fit['capacity']['bytes']==limit and capacity=='Reservation exceeds this placement limit',m['id']
            assert fit['status']=="Won't fit",m['id']
            assert fit['terms']['reserved_bytes']==memory['planned_reservation_bytes']==required,m['id']
            assert available=='Reserves '+str(round(required/2**30,2))+' GiB; Docker can allocate '+str(round(vm/2**30,2))+' GiB',m['id']
            assert 'not a verified physical minimum' in fit['availability']['hint'],m['id']
            if required>vm and 'docker_allocation' not in constraints:constraints.append('docker_allocation')
            if required>personal and 'configured_budget' not in constraints:constraints.append('configured_budget')
            return {'blocking_constraints':constraints}
    if memory:
        demand=memory['memory_bytes'];limits=memory['limits'];hard=memory['hard_exceeded']
        if memory['blocked']:
            assert available==memory['message'] and memory['actions'],m['id']
            assert fit['capacity']['bytes']==min(n for n in limits.values() if type(n) is int),m['id']
            if 'Personal memory limit' in hard:
                assert fit['status']=="Won't fit" and capacity=='Exceeds configured memory budget' and demand>limits['Personal memory limit'],m['id']
            elif hard:
                assert fit['status']=="Won't fit" and capacity=="Won't fit on this computer",m['id']
            else:
                reason=memory.get('reason_code');classification=memory.get('classification')
                current=limits['sustainably available memory']
                terms=memory.get('memory_terms',fit['terms'])
                allowance=terms.get('uncertainty_bytes') or 0
                core=max(0,demand-min(demand,allowance))
                assert memory.get('summary') and memory.get('title'),m['id']
                if reason=='memory_estimate_unknown':
                    assert classification=='soft_estimate' and fit['status']=='Unknown',m['id']
                    assert memory['unknown_memory_terms'] and memory['risk_required'] and not memory['risk_accepted'],m['id']
                    assert type(current) is int and core<=current,m['id']
                    assert capacity=='Not assessed: incomplete GGUF memory geometry',m['id']
                    constraints.append('estimate_incomplete')
                elif reason=='soft_memory_estimate':
                    assert classification=='soft_estimate' and fit['status']=='Tight',m['id']
                    assert memory['risk_required'] and not memory['risk_accepted'] and not memory.get('unknown_memory_terms'),m['id']
                    physical=limits['physical memory after the OS reserve']
                    assert type(current) is int and core<=current and (demand>current or physical is not None and demand>physical),m['id']
                    assert capacity=='Needs memory pressure review',m['id']
                    constraints.append('temporary_pressure')
                elif reason=='transient_memory_pressure':
                    assert classification=='transient' and fit['status']=='Tight' and not memory['risk_required'],m['id']
                    assert type(current) is int and core>current and capacity=='Waiting for available memory',m['id']
                    constraints.append('temporary_pressure')
                elif reason=='memory_measurement_unavailable':
                    assert classification=='measurement_unavailable' and fit['status']=='Unknown' and current is None,m['id']
                    assert capacity=='Not assessed: memory reading unavailable' and not memory['risk_required'],m['id']
                    constraints.append('measurement_unavailable')
                elif reason=='memory_measurement_stale':
                    assert classification=='measurement_stale' and fit['status']=='Unknown' and memory['measurement']['status']=='stale',m['id']
                    assert capacity=='Not assessed: memory reading stale' and not memory['risk_required'],m['id']
                    constraints.append('measurement_stale')
                else:raise AssertionError((m['id'],'Blocked memory needs a typed reason',reason,classification))
            return {'blocking_constraints':constraints}
        assert not hard and (demand<=limits['sustainably available memory'] or memory['risk_accepted']),m['id']
    if docker:
        assert capacity=='Fits in this Docker VM' and required<=fit['capacity']['bytes']<=fit['memory_class_bytes'],m['id']
        assert available==('Enough Docker memory now' if fit['status']=='Fits' else 'Waiting for Docker memory'),m['id']
        assert fit['status'] in {'Fits','Tight'},m['id']
    else:
        assert fit['estimate_placement']=='host' and fit['status'] in {'Fits','Tight',"Won't fit"},m['id']
        assert capacity in {"Won't fit on this computer",'Fits on this computer'},m['id']
        assert available in {'Not enough free memory now','Enough free memory now'},m['id']
    return {'blocking_constraints':constraints}

def check():
    from spl import SPLClient
    with Personal() as app:
        h = app.request('/local-ai/hardware')
        assert h['memory']['total_bytes'] == psutil.virtual_memory().total
        assert 0 < h['memory']['available_bytes'] <= h['memory']['total_bytes']
        assert h['cpu']['logical'] == psutil.cpu_count()
        if h['cpu']['tiers_known']:
            assert h['cpu']['performance'] > 0 and h['cpu']['efficiency'] >= 0
        else:
            assert h['cpu']['performance'] is None and h['cpu']['efficiency'] is None
            assert h['cpu']['recommended_model_threads'] > 0
        assert h['disk']['free_bytes'] > 0
        cli = json.loads(subprocess.check_output([sys.executable, '-m', 'spl.cli', 'hardware'], text=True))
        assert cli['memory']['total_bytes'] == h['memory']['total_bytes']
        assert SPLClient.hardware()['cpu']['logical'] == h['cpu']['logical']
        models = app.request('/local-ai/catalog')
        assert len(models['profiles']) >= 20
        output=Path(os.environ.get('SPL_GOLDEN_EVIDENCE',Path(__file__).resolve().parents[3]/'qa/evidence/runtime-r1'))
        output.mkdir(parents=True,exist_ok=True)
        # Write the complete typed wire response before any profile assertion;
        # terminal summaries never substitute for this diagnostic evidence.
        with gzip.open(output/'gp17-fit.json.gz','wt') as stream:
            json.dump({'schema':'spl.gp17.fit_evidence.v1','profiles':[{'profile_id':m['id'],'bytes':m['bytes'],'fit':m['fit']} for m in models['profiles']]},stream,allow_nan=False)
        for m in models['profiles']:
            validate_fit(m)
            assert m['fit']['reason'] and m['fit']['terms']['weights_bytes'] == m['bytes']
            qualification=m.get('qualification')
            if qualification and not qualification['stale']:
                assert qualification['shared_on_computer'] and qualification['state']=='succeeded' and qualification['end_confirmed'],qualification
                assert qualification['status'] in {'Runs well','Runs slowly'},qualification
                assert m['fit']['speed']==qualification['status']+' on this computer',m
            else:
                assert m['fit']['speed']=='Not measured on this computer',m

    from cluster_support import Services, http
    with Services() as cluster:
        cluster.central()
        identity=http(cluster.server+'/version')
        assert identity['declared']['schema_target']==identity['database_schema']['target']==identity['database_schema']['current'], identity
        cluster.connected('hardware-worker')
        machine = http(cluster.server + '/machines/hardware-worker', cluster.token)
        assert machine['capabilities']['spl.hardware.v1']['memory']['total_bytes'] == psutil.virtual_memory().total

if __name__ == '__main__': main(17, check)

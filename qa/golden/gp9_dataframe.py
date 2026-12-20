#!/usr/bin/env python3
"""Core transport must keep categorical strings stable across pandas 2/3."""
import pandas as pd
from spl.adapters import DATAFRAME_JSON_SPLIT, DATAFRAME_CSV_SEMICOLON, DATAFRAME_XLSX
from cluster_support import Services
from support import main
from pathlib import Path
import datetime,gzip,json,os,sys,time

YAML = '''- !DFunction
  name: cat_encoding
  inputs:
  - name: df
    type: pd.DataFrame
  outputs:
  - name: default
    type: pd.DataFrame
  body: |-
    return pd.get_dummies(df, columns=list(df.loc[:, df.dtypes == object].columns), dummy_na=True, sparse=False)
- !DImport
  module: pandas
  alias: pd
'''

def _phase_state(state):
    """Bounded diagnostic view of the public state already polled by collect."""
    env=state.get('environment') or {}
    nodes=(state.get('run_progress') or {}).get('nodes') or []
    return {
        'id':state.get('id'),'status':state.get('status'),
        'created_at':state.get('created_at'),'started_at':state.get('started_at'),
        'finished_at':state.get('finished_at'),'env_build_hash':state.get('env_build_hash'),
        'runtime_build_hash':state.get('runtime_build_hash'),
        'has_worker_command':bool(state.get('command')),
        'environment':{key:(str(env[key])[:1024] if key in {'error','log_tail'} else env[key])
                       for key in ('spec_hash','status','runtime_type','started_at','elapsed_seconds','error','log_tail')
                       if key in env},
        'nodes':[{'node_id':str(n.get('node_id',''))[:120],
                  'alias':str(n.get('alias',''))[:120],'status':str(n.get('status',''))[:80]}
                 for n in nodes[:16]],
        'error':str(state.get('error') or '')[:1024],
    }


def _save_phases(records):
    folder=Path(os.environ.get('SPL_GOLDEN_EVIDENCE',Path(__file__).parents[3]/'qa/evidence/runtime-r1'))
    folder.mkdir(parents=True,exist_ok=True)
    with gzip.open(folder/'gp9-dataframe-phases.json.gz','wt') as stream:
        json.dump({'schema':'spl.golden.gp9_phases.v1','poll_source':'Existing public progress callback; no extra HTTP',
                   'per_adapter_timeout_seconds':30,'adapters':records},stream)


def _observer(record,began):
    previous=None
    def observe(state):
        nonlocal previous
        phase=_phase_state(state)
        value={'elapsed_seconds':round(time.monotonic()-began,6),**phase}
        record['polls']+=1;record['last']=value
        signature=(phase['status'],phase['env_build_hash'],phase['runtime_build_hash'],
                   phase['environment'].get('status'),phase['has_worker_command'],
                   tuple((n['node_id'],n['status']) for n in phase['nodes']),phase['error'])
        if signature!=previous:
            if len(record['transitions'])<32:record['transitions'].append(value)
            else:record['transitions_omitted']+=1
            previous=signature
    return observe


def check():
    with Services() as cluster:
        author = cluster.local('author')
        author.publish_yaml(YAML, name='categorical_encoding', entrypoint='cat_encoding')
        frame = pd.DataFrame({'category':['a','b','a'], 'value':[1,2,3]})
        phases=[]
        for adapter in (DATAFRAME_JSON_SPLIT, DATAFRAME_CSV_SEMICOLON, DATAFRAME_XLSX):
            began=time.monotonic()
            record={'adapter':str(adapter),'started_at':datetime.datetime.now(datetime.timezone.utc).isoformat(),
                    'polls':0,'transitions':[],'transitions_omitted':0,'last':None}
            phases.append(record)
            try:
                output = author.call('categorical_encoding', kwargs={'df':frame},
                    adapters={'inputs':{'df':adapter}, 'outputs':{'default':DATAFRAME_JSON_SPLIT}},
                    timeout_seconds=30, progress=_observer(record,began)).output
            finally:
                record.update(call_seconds=round(time.monotonic()-began,6),
                              call_outcome=sys.exc_info()[0].__name__ if sys.exc_info()[0] else 'returned')
                _save_phases(phases)
            assert output.shape == (3,4), (pd.__version__,adapter,output.shape)
            assert output['category_a'].tolist() == [True,False,True]
            assert output['category_b'].tolist() == [False,True,False]

if __name__ == '__main__': main('9 DataFrame', check)

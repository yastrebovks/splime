#!/usr/bin/env python3
"""Real host readings and public SDK/CLI agree with the Personal profile."""
import json, subprocess, sys
import psutil
from support import Personal, main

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
        for m in models['profiles']:
            assert m['fit']['status'] in {'Fits', 'Tight', "Won't fit"}
            assert m['fit']['capacity']['status'] in {"Won't fit on this computer",'Fits on this computer'}
            assert m['fit']['availability']['status'] in {'Not enough free memory now','Enough free memory now'}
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

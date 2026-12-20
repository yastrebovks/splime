from copy import deepcopy
from spl.personal.catalog_fit import project
from spl.personal.task_catalog import recommendations
GIB=1<<30


def fit(gb):return {'status':'Fits','capacity':{'status':'Fits on this computer'},'availability':{'status':'Enough free memory now'},'terms':{'resident_bytes':gb*GIB}}


def test_small_docker_vm_never_inherits_large_mac_fit_or_recommendation_class():
    docker={'available':True,'memory_bytes':8*GIB};large=project(fit(12),'docker',docker,128*GIB,65*GIB)
    assert large['status']=="Won't fit" and large['capacity']['status']=='Reservation exceeds this placement limit' and large['memory_class_bytes']==8*GIB
    assert 'not a verified physical minimum' in large['availability']['hint']
    smaller=project(fit(3),'docker',docker,128*GIB,65*GIB)
    assert smaller['capacity']['status']=='Fits in this Docker VM' and smaller['memory_class_bytes']==8*GIB
    def model(id,rank):return {'id':id,'bytes':1,'tasks':{'chat':{}},'fit':deepcopy(smaller),'recommended_rank':rank}
    candidates=[model('small',{'8gb':1,'64gb+':2}),model('large',{'8gb':2,'64gb+':1})]
    assert recommendations(candidates,128*GIB)['chat']=='small'
    for p in candidates:p['fit']=project(fit(3),'host',docker,128*GIB,65*GIB)
    assert recommendations(candidates,128*GIB)['chat']=='large'


def test_unavailable_docker_and_existing_hold_have_actionable_honest_states():
    missing=project(fit(2),'docker',{'available':False},128*GIB,65*GIB)
    assert missing['status']=='Unknown' and missing['availability']['status']=='Waiting for Docker'
    assert 'Check again' in missing['availability']['hint']
    occupied=project(fit(3),'docker',{'available':True,'memory_bytes':8*GIB},128*GIB,65*GIB,committed=6*GIB)
    assert occupied['status']=='Tight' and occupied['availability']['status']=='Waiting for Docker memory'


def test_vm_capacity_has_no_hidden_percentage_and_checks_the_actual_reservation():
    result=project(fit(7.5),'docker',{'available':True,'memory_bytes':8*GIB},128*GIB,65*GIB)
    assert result['capacity']['bytes']==8*GIB and result['status']=='Fits'


def test_vm_fit_does_not_override_shared_host_memory_refusal():
    original=fit(3);original.update(status="Won't fit",memory_assessment={'blocked':True});original['capacity']['status']="Won't fit on this computer"
    result=project(original,'docker',{'available':True,'memory_bytes':8*GIB},128*GIB,65*GIB)
    assert result['status']=="Won't fit" and result['memory_assessment']['blocked']

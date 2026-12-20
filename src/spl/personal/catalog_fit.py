"""Placement-specific catalog planning; never changes execution placement."""
from copy import deepcopy


def project(fit,placement,docker,host_memory,personal_limit,*,committed=0):
    fit=deepcopy(fit);fit['estimate_placement']=placement
    fit['memory_class_bytes']=docker.get('memory_bytes') or 0 if placement=='docker' else host_memory
    if placement!='docker':return fit
    vm=docker.get('memory_bytes') or 0;capacity=vm;available=max(0,min(capacity,personal_limit)-committed)
    required=fit['terms'].get('resident_bytes');known=required is not None
    if not docker.get('available') or not vm:
        fit.update(status='Unknown',capacity={'status':'Not assessed: Docker is unavailable','bytes':0},availability={'status':'Waiting for Docker','hint':'Start Docker Desktop, then choose Check again in Model runtimes.'})
    elif known and required>min(capacity,personal_limit):
        fit.update(status="Won't fit",capacity={'status':"Reservation exceeds this placement limit",'bytes':min(capacity,personal_limit)},availability={'status':'Reserves '+str(round(required/2**30,2))+' GiB; Docker can allocate '+str(round(capacity/2**30,2))+' GiB','hint':'Review the reservation, choose an explicit On this computer placement or configure more Docker Desktop memory. This estimate is not a verified physical minimum.'})
    elif known:
        if fit.get('memory_assessment',{}).get('blocked'):return fit
        fit['capacity']={'status':'Fits in this Docker VM','bytes':min(capacity,personal_limit)}
        fit['availability']={'status':'Enough Docker memory now' if required<=available else 'Waiting for Docker memory','hint':'Memory is rechecked at launch; active tasks and unknown END keep their reservations.'}
        fit['status']='Fits' if required<=available else 'Tight'
    return fit

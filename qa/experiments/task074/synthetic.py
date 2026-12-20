"""Synthetic monthly applications and controls. No owner data or network."""
import csv
import io
import random
from datetime import date
from statistics import mean


def sample(month=1, omit=None):
    n=1200+month*120
    r=random.Random(645+month)
    rows=[]
    for i in range(n):
        v=r.random()
        group='train' if i<n*.6 else 'validation' if i<n*.8 else 'test'
        approved=int(r.random()<.94-.48*v)
        issued=int(approved and i%5!=0)
        amount=5000+100*(i%31)
        row=dict(application_id=f'{month}-{i}',client_id=str(i//2 if i%29 else 0),
                 applied=date(2025,month,1+int(i/n*25)).isoformat(),score_a=round(100*v) if i%59 else '',
                 score_b=round(100*(.55*v+.45*r.random())) if i%71 else '',
                 channel='small' if i%241==0 else 'app' if i%3 else 'web',sample=group,
                 approved=approved,issued=issued,principal=amount if issued else 0)
        for days in (1,5,30):
            mature=int(i%{1:19,5:11,30:4}[days]!=0)
            bad=r.random()<(v*v+.03)*{1:.9,5:.77,30:.51}[days]
            row['is_matured'+str(days)]=mature
            row['dpd'+str(days)]=int(bad) if issued and mature and i%43 else ''
            row['paid'+str(days)]=round(amount*(.35 if bad else 1.18)) if issued else 0
        rows.append(row)
    return as_csv(rows,month,omit),rows


def as_csv(rows,month,omit=None):
    fields=[k for k in rows[0] if k!=omit]
    if month!=1:fields.reverse()
    stream=io.StringIO()
    writer=csv.DictWriter(stream,fieldnames=fields,extrasaction='ignore')
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue().encode()


def control(rows,days):
    suffix=str(days)
    valid=[r for r in rows if r['issued']==1 and r['is_matured'+suffix]==1 and r['dpd'+suffix] in (0,1)]
    result=dict(total=len(rows),approved=sum(r['approved'] for r in rows),issued=sum(r['issued'] for r in rows),
        bad=sum(r['dpd'+suffix] for r in valid),observed=len(valid),excluded=len(rows)-len(valid),
        surplus=sum(r['paid'+suffix]-r['principal'] for r in valid))
    if any(r['channel']=='app' for r in rows):
        result['app_a50']=sum(r['channel']=='app' and r['score_a']!='' and r['score_a']<=50 for r in rows)
    return result


def verify_model(rows,model):
    d=str(model['days'])
    train={r['client_id'] for r in rows if r['sample']=='train'}
    past={r['client_id'] for r in rows if r['sample']!='test'}
    evaluation={r['application_id']:r for r in rows if r['sample']=='test' and r['client_id'] not in past
                and r['issued'] and r['is_matured'+d] and r['dpd'+d]!=''}
    pred=model['predictions']
    assert set(evaluation)==set(pred)
    base=mean(r['dpd'+d] for r in rows if r['sample']=='train' and r['issued'] and r['is_matured'+d] and r['dpd'+d]!='')
    assert abs(mean((r['dpd'+d]-base)**2 for r in evaluation.values())-model['baseline_brier'])<1e-10
    assert abs(mean((evaluation[k]['dpd'+d]-p)**2 for k,p in pred.items())-model['test_brier'])<1e-10
    assert not (train & {r['client_id'] for r in evaluation.values()})
    assert all(0<=p<=1 for p in pred.values())


if __name__=='__main__':
    import json
    print(json.dumps({f'{i}/{d}':control(sample(i)[1],d) for i in [1,2] for d in [30,5]},indent=2))

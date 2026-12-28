"""Optional lexical evidence only. Selection still belongs to task_discovery."""
import os
from decimal import Decimal
from .function_info import active_cards, enabled, project_function_info
from .search import SearchIndex
from typing import NamedTuple
from .task_terms import NEGATIVE, clauses, best_reading, overlap, parse
from .validation import canonical, digest


def available():
    return enabled() and os.environ.get('SPL_TASK_ENRICHMENT')=='1'


def fields(doc):
    if not doc:
        return (frozenset(),)*6
    ports,excluded=clauses(doc['aliases'])
    reading=parse(doc.get('assertion',doc['description']))
    return (*reading.meaning, ports|{'port:'+p for p in ports if ':' not in p},excluded,
            reading.unsure,relations(reading))


def intersection(conditions):
    """Closed endpoints sort before open ones at equal lower bounds."""
    lower=upper=None
    holes=set()
    for op,amount in conditions:
        n=Decimal(amount)
        if op in ('ge','gt','eq'):
            edge=(n,op=='gt')
            if lower is None or edge>lower:lower=edge
        if op in ('le','lt','eq'):
            edge=(n,op!='lt')
            if upper is None or edge<upper:upper=edge
        if op=='ne':holes.add(n)
    if lower and lower[0] in holes:lower=(lower[0],True)
    if upper and upper[0] in holes:upper=(upper[0],False)
    if lower and upper and lower[0]>=upper[0]:
        if lower[0]==upper[0] and not lower[1] and upper[1]:
            return [('eq',str(lower[0]))]
        return None
    bounds=[]
    if lower:bounds.append(('gt' if lower[1] else 'ge',str(lower[0])))
    if upper:bounds.append(('le' if upper[1] else 'lt',str(upper[0])))
    bounds.extend(('ne',str(x)) for x in holes
                  if (not lower or x>lower[0]) and (not upper or x<upper[0]))
    return bounds


def relations(reading):
    groups={}
    facts=set()
    for a in reading.attributes:
        if a.role=='quantity':
            groups.setdefault((a.subject,a.negative,a.unit),[]).append((a.operator,a.value))
        else:
            facts.add((a.subject,a.role,a.negative,(a.operator,a.value,a.unit)))
    for (subject,negative,unit),conditions in groups.items():
        bounds=intersection(conditions)
        if not bounds:
            facts.add((subject,'unknown',negative,('','',unit)))
            continue
        for op,amount in bounds:
            facts.add((subject,'quantity',negative,(op,amount,unit)))
    return frozenset(facts)


def mismatch(expected,offered):
    # The same equality checks apply after opaque projection. Conditions on
    # other objects cannot cover a missing bound or a different dimension.
    if any(role=='unknown' for _,role,_,_ in expected|offered):return True
    if not expected:return False
    numeric=lambda facts:{f for f in facts if f[1] in ('quantity','qualifier')}
    if numeric(expected)!=numeric(offered):return True
    if not offered:return False
    for subject,role,negative,value in expected:
        if (subject,role,not negative,value) in offered:return True
        if not negative and (subject,role,False,value) not in offered:return True
    return False


def assess(parts,criteria):
    # Applied both to live terms and to scoped opaque atoms on a later read.
    summary,without,ports,excluded,unsure,offered=parts
    wanted,omitted,ambiguous,expected=criteria
    if wanted & without or omitted & summary:
        return 'conflict'
    if (summary & without or unsure & (wanted|omitted) or
            (ambiguous|(wanted&omitted)) & (summary|without|ports) or mismatch(expected,offered)):
        return 'uncertain'
    if not wanted or without-omitted or omitted-without:
        return None
    common=wanted & (summary|ports)
    if len(common)<min(2,len(wanted)):
        return None
    if wanted & summary:
        return 'summary'
    if len(wanted & ports)>=2 and not (wanted & excluded):
        return 'ports'
    return None


def condition_issue(expected,offered):
    # Return a reason code, never values from an approved document.
    if not mismatch(expected,offered):return None
    by_role={}
    for subject,role,neg,condition in offered:
        by_role.setdefault((subject,role,neg),set()).add(condition)
    for subject,role,neg,condition in sorted(expected):
        values=by_role.get((subject,role,neg))
        if not values or condition in values:continue
        op,amount,unit=condition
        if not any(u==unit for _,_,u in values):return 'unit'
        if not any(other==op and u==unit for other,_,u in values):return 'boundary'
        if amount and not any(n.startswith('-')==amount.startswith('-') for _,n,u in values if u==unit):
            return 'sign'
    return 'quantity'


class Evaluation(NamedTuple):
    name:tuple
    criteria:tuple
    conflict:bool
    uncertain:bool
    reason:str|None
    issue:str|None=None


def evaluate(query, label, doc):
    labels=clauses(label.strip(),True)
    parts=fields(doc)
    assertion=parts[0]|parts[1]
    reading=best_reading(query,labels,assertion|parts[2])
    pos,neg=reading.names
    criteria=(*reading.meaning,reading.unsure,relations(reading))
    why=assess(parts,criteria)
    conflict=bool(why=='conflict' or neg & labels[0] or pos & labels[1])
    unsure=bool(why=='uncertain' or reading.unsure & labels[0] or
                (reading.meaning[0]&reading.meaning[1]) & labels[0])
    return Evaluation(overlap(reading,labels),criteria,conflict,unsure and not conflict,
                      None if conflict or unsure else why,
                      condition_issue(criteria[-1],parts[-1]) if unsure and not conflict else None)


def contradicts(doc,query):
    if not doc or not query:return False
    return evaluate(query,'',dict(aliases='',description=doc['description'])).conflict


def matches(index,query):
    if not query or not index:
        return {}
    ranked=index.search(query[:512],scope='functions',_ranked=True)
    result={}
    for key,_ in ranked:
        doc=index.documents[key]
        decision=evaluate(query,doc['title'],doc)
        if decision.reason:
            result[key.removeprefix('function:')]=(len(result),decision.reason,decision.criteria)
    return result


def generation(service):
    # Check on both sides of discovery. Include card withdrawals, code
    # revocations, reapprovals and concurrent commits from another process.
    from .task_discovery import PROOF_VERSION
    with service.store.transaction() as c:
        return (PROOF_VERSION,c.execute('PRAGMA data_version').fetchone()[0],
                c.execute('SELECT max(generation) FROM function_info_versions').fetchone()[0],
                tuple(c.execute("""SELECT h.entity,h.active,json_extract(f.body,'$.state'),
                           json_extract(f.body,'$.approved_at'),f.version_id
                     FROM function_info_heads h JOIN function_versions f ON f.id=h.entity
                     WHERE h.active IS NOT NULL ORDER BY h.entity""").fetchall()))


def snapshot(service, goal, query, version):
    owner=service.search
    cached=getattr(owner,'task_info',None)
    if cached is not None and cached[0]==version:
        _,stamp,index,pin_map=cached
    else:
        docs=[];pins=[]
        for entity,(f,card,number) in active_cards(service).items():
            doc=project_function_info(f,card,'lexical')
            if doc:
                # Lexical expansion of identifiers is useful for retrieval only.
                if doc['description']!=card['summary']:
                    doc['assertion']=card['summary']
                docs.append(doc)
                pins.append([entity,number,card['revision'],digest(doc)])
        pin_map={pin[0]:(digest(pin),pin[3]) for pin in pins}
        index=SearchIndex(docs) if docs else None
        stamp=digest(sorted(pins))
        # Bound retained lexical text, including port descriptions. Never
        # truncate the current result or change the separate vector budget.
        retain = len(docs)<=512 and sum(len(doc.get(k,'').encode()) for doc in docs
                                        for k in ('id','title','description','aliases','assertion')) <= 256*1024
        owner.task_info=(version,stamp,index,pin_map) if retain else None
    return stamp,matches(index,goal),matches(index,query),pin_map,index


def legacy_projection(service,entity,pin):
    """Compare v3 evidence against verified history, never trust a revision alone."""
    from .function_info import verified
    with service.store.transaction() as c:
        f=service.local_python.functions.get(entity,c)
        for revision,generation,body in c.execute(
                "SELECT revision,generation,body FROM function_info_versions WHERE entity=? ORDER BY revision DESC",
                (entity,)):
            card=verified(f,body,revision)
            doc=project_function_info(f,card,'lexical') if card else None
            if doc and digest([entity,generation,revision,digest(doc)])==pin:
                return digest(doc)
    return None


def features(scope,groups):
    # Bound to this plan and step. Never put descriptions or filter text here.
    def atom(value):
        return digest([scope,value])[:32]
    *groups,facts=groups
    # Seal a whole intersection at once. A masked reader never needs to
    # infer the order of bounds or to reconstruct individual magnitudes.
    sealed=[]
    intervals={}
    for subject,role,negative,value in facts:
        if role=='quantity':
            op,amount,unit=value
            intervals.setdefault((subject,negative,unit),[]).append([op,amount])
        else:
            sealed.append([atom(subject),role,negative,atom(list(value))])
    for (subject,negative,unit),conditions in intervals.items():
        sealed.append([atom(subject),'quantity',negative,atom([unit,sorted(conditions)])])
    return [*[sorted(atom(word) for word in group) for group in groups],sorted(sealed)]


def unpack(groups):
    *words,facts=groups
    return (*map(set,words),set(map(tuple,facts)))


MAX_REASONS=12
MAX_REASON_BYTES=16384


def reasons(scope, prior, fresh, doc, projection):
    """Union independent causes, not snapshots. Revocation wins over a former hit."""
    saved={}
    changed=prior.get('projection')!=projection
    parts=None
    for item in prior.get('reasons',()):
        source,criteria=item
        if changed:
            # A name may survive withdrawal only on its own merits. Missing
            # dimensions can no longer be vouched for by the former card.
            if parts is None:
                parts=unpack(features(scope,fields(doc)))
            why=assess(parts,unpack(criteria))
            if why in ('conflict','uncertain') or source!='name' and source!=why:
                continue
        saved[canonical(item)]=item
    for source,criteria in fresh:
        item=[source,features(scope,criteria)]
        saved[canonical(item)]=item
    if len(saved)>MAX_REASONS or sum(map(len,saved))>MAX_REASON_BYTES:
        return None
    return [saved[k] for k in sorted(saved)]

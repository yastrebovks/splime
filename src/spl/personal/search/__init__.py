"""Event-invalidated, in-memory BM25F search shared by catalog and palette."""
from collections import Counter, defaultdict
from copy import deepcopy
from importlib.resources import files
from functools import lru_cache
import json
import math
import re
from .normalize import normalize, tokens, variants, distance

WEIGHTS={'title':3.0,'aliases':2.5,'task_names':2.5,'publisher':1.0,'description':1.0,'languages':1.5}
SCOPES={'model_profile':'models','task':'actions','studio_action':'actions','recipe':'actions','function':'functions','agent':'agents','settings_page':'settings','recent_task':'tasks'}
LANGUAGES={'ru':('ru','russian','русский','русском','русская','русского'),'en':('en','english','английский','английском'),'zh':('zh','chinese','китайский'),'de':('de','german','немецкий'),'fr':('fr','french','французский'),'es':('es','spanish','испанский'),'ja':('ja','japanese','японский')}

@lru_cache(maxsize=1)
def synonyms():
    return json.loads(files(__package__).joinpath('search_synonyms.json').read_text())

def _strings(value):
    return ' '.join(map(str,value)) if isinstance(value,(list,tuple)) else str(value or '')

class SearchIndex:
    def __init__(self,documents=()):
        self.synonyms=synonyms()
        self.phrases={task:[tokens(s) for s in names] for task,names in self.synonyms.items()}
        self.rebuild(documents)

    def rebuild(self,documents):
        self.documents={d['id']:deepcopy(d) for d in documents}
        self.postings=defaultdict(dict);self.lengths={};self.averages={}
        counts=defaultdict(int)
        for entity,doc in self.documents.items():
            self.lengths[entity]={}
            for field in WEIGHTS:
                words=Counter(tokens(_strings(doc.get(field,''))))
                self.lengths[entity][field]=max(1,sum(words.values()));counts[field]+=sum(words.values())
                for token,count in words.items():self.postings[token].setdefault(entity,{})[field]=count
        self.averages={field:max(1,counts[field]/max(1,len(self.documents))) for field in WEIGHTS}
        self.vocabulary=tuple(self.postings)
        self.bigrams=defaultdict(set)
        for term in self.vocabulary:
            for gram in set(term[i:i+2] for i in range(len(term)-1)):self.bigrams[gram].add(term)

    def scoped_documents(self,scope):
        for key,doc in self.documents.items():
            if scope=='all' or SCOPES.get(doc['kind'])==scope:
                yield key,doc

    def parse(self,query):
        parsed={};alternatives=variants(query)
        words=set().union(*(set(tokens(v)) for v in alternatives))
        matches=[]
        for variant in alternatives:
            sequence=tokens(variant)
            for task,phrases in self.phrases.items():
                for phrase in phrases:
                    for start in range(len(sequence)-len(phrase)+1):
                        if phrase and sequence[start:start+len(phrase)]==phrase:matches.append((task,variant,start,start+len(phrase)))
        tasks=list(dict.fromkeys(task for task,variant,start,end in matches
            if not any(other!=task and v==variant and a<=start and end<=b and b-a>end-start for other,v,a,b in matches)))
        if tasks:parsed['task']=tasks
        for code,names in LANGUAGES.items():
            if any(set(tokens(n))<=words for n in names):parsed.setdefault('language',[]).append(code)
        original=normalize(query)
        exclusions=set(re.findall(r'(?:^|\s)-(cuda|metal|cpu|vulkan|nc)(?=\s|$)',query.casefold()))
        if any(w=='commercial' or w.startswith('коммерческ') for w in original.split()):parsed['license']=['commercial']
        if re.search(r'non[ -]commercial|некоммерческ|(?:^|\s)-nc(?:\s|$)',query.casefold()):parsed['license']=['commercial'] if 'nc' in exclusions else ['non-commercial']
        for name in ('apache','mit'):
            if name in original.split():parsed['license']=[name]
        for name in ('metal','cuda','cpu','vulkan'):
            if name in original.split() and name not in exclusions:parsed.setdefault('accelerator',[]).append(name)
        if 'metal' not in exclusions and any(w in original.split() for w in ('mac','macbook','apple')):parsed['accelerator']=['metal']
        if re.search(r'\b(installed|ready)\b|установлен',original):parsed['status']=['ready','downloaded','in_cache']
        if re.search(r'\b(fits|влезет|подходит|пойдет)\b',original):parsed['fit']=['fits']
        size=re.search(r'(?:<|до|under|below|less than|smaller than|не более)\s*(\d+(?:[.,]\d+)?)\s*(?:gb|гб)',query.casefold())
        if size:parsed['max_bytes']=int(float(size[1].replace(',','.'))*1_000_000_000)
        elif re.search(r'\bsmall\b|маленьк|легк',original):parsed['max_bytes']=5_000_000_000
        excluded=sorted(exclusions-{'nc'})
        if excluded:parsed['exclude_accelerator']=excluded
        return parsed

    @staticmethod
    def _values(doc,key):
        value=doc.get('facets',{}).get(key,[])
        return value if isinstance(value,list) else [value]

    def matches(self,doc,facets):
        for key,selected in facets.items():
            if key=='max_bytes':
                if doc.get('bytes',0)>selected:return False
            elif key=='exclude_accelerator':
                if set(selected)&set(self._values(doc,'accelerator')):return False
            elif selected:
                selected=selected if isinstance(selected,list) else [selected]
                values=self._values(doc,key)
                if key=='language' and 'multilingual' in values:continue
                if not set(selected)&set(values):return False
        return True

    def _near(self,word):
        if word in self.postings:return [(word,1.0)]
        if len(word)<3:return []
        if len(word)<4:return [(t,.8) for t in self.vocabulary if t.startswith(word)]
        possible=set()
        for i in range(len(word)-1):possible.update(self.bigrams.get(word[i:i+2],()))
        limit=2 if len(word)>=8 else 1
        return [(t,.7) for t in sorted(possible) if distance(word,t,limit)<=limit]

    def search(self,query='',*,scope='all',facets=None,limit=20,offset=0,sort='best_match',semantic_scores=None,ignore_parsed=(),query_counts=False,function_matches=(),_ranked=False):
        if scope not in {'all','models','actions','functions','agents','tasks','settings'}:raise ValueError('Unknown search scope.')
        query=str(query)[:512];limit=max(1,min(100,int(limit)));offset=max(0,int(offset))
        parsed={k:v for k,v in self.parse(query).items() if k not in ignore_parsed}
        if scope=='functions':parsed={}
        selected={**parsed,**(facets or {})}
        scores=defaultdict(float);matched=defaultdict(set)
        for variation in variants(query):
            local=defaultdict(float)
            for word in tokens(variation):
                for term,penalty in self._near(word):
                    posting=self.postings[term];idf=math.log(1+(len(self.documents)-len(posting)+.5)/(len(posting)+.5))
                    for entity,fields in posting.items():
                        tf=sum(WEIGHTS[f]*n/(.25+.75*self.lengths[entity][f]/self.averages[f]) for f,n in fields.items())
                        local[entity]+=penalty*idf*(tf*2.2)/(tf+1.2)
                        matched[entity].update(fields)
            for entity,score in local.items():scores[entity]=max(scores[entity],score)
        # An owner-selected facet limits the candidate set. It cannot
        # establish a text match. A facet parsed from the query itself can,
        # but only in a scope where it is actually applied.
        has_text=bool(query.strip())
        def supported(entity,applied):
            return (not has_text or scores.get(entity,0)>0 or
                    entity in (semantic_scores or {}) or
                    not parsed.keys().isdisjoint(applied))
        found=[]
        for entity,doc in self.scoped_documents(scope):
            # Global search also shows matching actions even if model-only facets were parsed.
            used=selected if doc['kind']=='model_profile' else {k:v for k,v in selected.items() if k=='task'}
            if doc['kind']=='function':
                used={k:v for k,v in (facets or {}).items() if k=='task'}
            if not self.matches(doc,used):continue
            score=scores[entity]
            if not supported(entity,used):continue
            if parsed.get('task') and set(parsed['task'])&set(self._values(doc,'task')):score+=4
            if normalize(query) and normalize(query) in normalize(doc.get('title','')):score+=8
            states=self._values(doc,'status');fits=self._values(doc,'fit')
            boost=1.25 if 'ready' in states else 1.1 if set(states)&{'downloaded','in_cache'} else 1
            if doc.get('recommended'):boost*=1.2
            if self._values(doc,'verified')==['qualified']:boost*=1.05
            if 'wont_fit' in fits:boost*=.6
            if doc['kind'] in {'task','studio_action'} and parsed.get('task'):boost*=1.3
            explanation=sorted(matched[entity])+[k+':'+str(v) for k,values in used.items() for v in (values if isinstance(values,list) else [values])]
            # Ranking reads immutable indexed metadata; isolate only the public
            # pages below, instead of copying every unreturned full profile.
            found.append({**doc,'score':score*boost,'matched':explanation})
        def order(doc):
            state=self._values(doc,'status');fit=self._values(doc,'fit')
            return (-doc['score'],0 if 'ready' in state else 1,0 if 'fits' in fit else 1,doc.get('bytes',0),doc['id'])
        found.sort(key=order)
        if semantic_scores is not None and sort=='best_match':
            lexical=[d for d in found if d['score'] or parsed or not query]
            vectors=sorted((d for d in found if d['id'] in semantic_scores),key=lambda d:(-semantic_scores[d['id']],d['id']))
            fused=defaultdict(float)
            for ranking in (lexical,vectors):
                for rank,doc in enumerate(ranking,1):fused[doc['id']]+=1/(60+rank)
            for doc in found:
                doc['score']=fused[doc['id']]
                if doc['id'] in semantic_scores:doc['matched'].append('semantic description')
            found.sort(key=lambda d:(-d['score'],d['id']))
        if _ranked:
            # Internal full lexical corpus. Only IDs, rank and reason codes
            # are needed by the consuming policies, never a public page.
            return [(d['id'], d['matched']) for d in found if d['score']]
        if function_matches and scope in ('all','functions') and not (facets or {}).get('task'):
            present={d['id'] for d in found}
            for entity,reason in function_matches:
                doc=self.documents.get(entity)
                if doc and doc['kind']=='function' and entity not in present:
                    found.append({**doc,'score':0,'matched':[reason]})
                    present.add(entity)
        if sort in {'smallest','largest'}:found.sort(key=lambda d:((-1 if sort=='largest' else 1)*d.get('bytes',0),d['id']))
        elif sort=='name':found.sort(key=lambda d:(normalize(d.get('title','')),d['id']))
        elif sort=='recommended':found.sort(key=lambda d:(not d.get('recommended',False),order(d)))
        elif sort=='recent':found.sort(key=lambda d:(-d.get('last_used',0),order(d)))
        counts={}
        for key in ('task','fit','placement','license','language','size','status','verified'):
            counter=Counter()
            relaxed={k:v for k,v in selected.items() if k!=key}
            for d in self.documents.values():
                if query_counts and not supported(d['id'],selected):continue
                if d['kind']=='model_profile' and self.matches(d,relaxed):counter.update(set(self._values(d,key)))
            counts[key]=dict(sorted(counter.items()))
        groups=[]
        for group in ('actions','models','functions','agents','tasks','settings'):
            rows=[d for d in found if SCOPES.get(d['kind'])==group]
            if rows:groups.append({'scope':group,'total':len(rows),'results':rows[offset:offset+limit]})
        # One response copy preserves shared row references between groups and
        # results while keeping both the index and later responses independent.
        return deepcopy({'query':query,'parsed_facets':parsed,'groups':groups,'total':len(found),'results':found[offset:offset+limit],'facet_counts':counts})

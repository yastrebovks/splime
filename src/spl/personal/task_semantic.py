"""Explicit local comparison only. Never part of a Task search proof or a grant."""
import os
import time
from dataclasses import dataclass
from .task_enrichment import available, generation, NEGATIVE
from .function_info import active_cards,project_function_info
from .search import SearchIndex
from .search.normalize import normalize
from .search.semantic import SemanticSearch


@dataclass(frozen=True)
class Comparison:
    snapshot: str
    profile: str
    limited: bool
    scores: tuple

    def hint(self, minimum, margin):
        if not self.scores or not 0 < minimum <= 1 or not 0 < margin <= 1:
            return None
        key,score=self.scores[0]
        runner_up=self.scores[1][1] if len(self.scores)>1 else 0
        return key if score>=minimum and score-runner_up>=margin else None


class Trial:
    """A short-lived run over operations already checked for this exact stage."""
    def __init__(self, service, permitted, lexical, snapshot):
        self.service=service
        self.snapshot=snapshot
        self.engine=SemanticSearch(service)
        self.index=None
        if not self.consent():return
        self.version=generation(service)
        self.profile=service.experience.preferences().get('semantic_profile')
        self.digest=service.local_ai.digest
        cards=active_cards(service)
        eligible=set(permitted).intersection(cards)
        self.limited=len(eligible)>128
        order=list(dict.fromkeys([key for key in lexical if key in eligible]+sorted(eligible)))[:128]
        docs=[]
        for key in order:
            f,card,_=cards[key]
            doc=project_function_info(f,card,'embedding')
            if doc:docs.append(doc)
        if docs:self.index=SearchIndex(docs)

    def consent(self):
        return (available() and os.environ.get('SPL_TASK_SEMANTIC')=='compare'
                and self.service.experience.preferences().get('semantic_search') is True)

    def current(self):
        return (self.consent() and self.digest==self.service.local_ai.digest
                and self.profile==self.service.experience.preferences().get('semantic_profile')
                and self.version==generation(self.service))

    def compare(self,query):
        deadline=time.monotonic()+.150
        if not self.index or not query.strip() or NEGATIVE.intersection(normalize(query).split()) or not self.current():
            return None
        prefs=dict(self.service.experience.preferences(),semantic_allow_load=False)
        scores=self.engine.scores(self.index,query,prefs,deadline=deadline)
        if not scores or not self.current() or time.monotonic()>=deadline:return None
        ordered=sorted(scores.items(),key=lambda pair:(-pair[1],pair[0]))
        return Comparison(self.snapshot,self.profile,self.limited,tuple((k.removeprefix('function:'),v) for k,v in ordered))

    def close(self):
        self.engine.close()
        self.index=None

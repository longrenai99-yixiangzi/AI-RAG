"""Reuse the main scope, window and answerability ranker for incremental documents."""
import hashlib,json
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from tokenizers import Tokenizer
from .focused_candidate import FocusedCandidate
from .section_scope import SectionTitleIndex

@lru_cache(maxsize=1)
def local_tokenizer():
    tokenizer=Tokenizer.from_file(str(Path(__file__).resolve().parents[2]/'models/bge-reranker-v2-m3/tokenizer.json'));tokenizer.no_truncation()
    class Adapter:
        def encode(self,text,add_special_tokens=True):return tokenizer.encode(text,add_special_tokens=add_special_tokens).ids
        def num_special_tokens_to_add(self,pair=False):return len(tokenizer.encode('',pair='' if pair else None).ids)
        def __call__(self,text,add_special_tokens=False,**_):return {'offset_mapping':tokenizer.encode(text,add_special_tokens=add_special_tokens).offsets}
    return Adapter()

def rank_incremental(existing,question,candidates,records,model_digest):
    signature=hashlib.sha256(json.dumps([model_digest,records],ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    policy=getattr(getattr(existing,'candidate',None),'retrieval_policy',{})
    previous=getattr(existing,'_incremental_rank_cache',None)
    if not previous or previous[0]!=signature:
        docs={r['source_path']:{**r,'document_id':r.get('document_id',r['source_id'])} for r in records}
        class Scorer:
            # shortcut: legacy feature adapters use BGE pairs <=512 tokens; add a capability contract before other providers.
            max_length=512
            model=SimpleNamespace(tokenizer=local_tokenizer())
            def load(self):pass
            def score(self,q,texts):
                result=existing.features(texts,q)
                if result['model_digest']!=model_digest:raise ValueError('Incremental ranking model changed')
                return result['scores']
        ranker=FocusedCandidate([],SectionTitleIndex([]),Scorer(),documents=docs,records=records,
            candidate_limit=policy.get('rerank_limit',24),window_limit=policy.get('window_limit',8))
        previous=(signature,ranker);existing._incremental_rank_cache=previous
    return previous[1].rank(question,candidates)['candidate_evidence']

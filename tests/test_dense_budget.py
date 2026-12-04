from types import SimpleNamespace
import pytest
from app.retrieval.dense_provider import BGEM3DenseProvider

def test_budget_violation_stops_before_encoder_instead_of_truncating(tmp_path):
 p=BGEM3DenseProvider(tmp_path);calls=[]
 p.model=SimpleNamespace(tokenizer=lambda texts,**kw:{'input_ids':[[1]*len(t) for t in texts]},
      encode=lambda texts,**kw:calls.append(texts) or {'dense_vecs':[[1.0]*1024 for _ in texts]})
 assert len(p.embed_documents(['short'])[0])==1024
 with pytest.raises(ValueError,match='never silently truncate'):p.embed_documents(['x'*1025])
 assert calls==[['short']]
 p.close()

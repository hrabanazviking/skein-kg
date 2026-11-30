
"""S-004 pure stage contract tests: no DB, no Ollama."""
from __future__ import annotations
import numpy as np, pytest
import skein.core as core
from skein.stages import (Chunk, Document, EdgesOutput, EmbeddingsOutput, GraphSnapshot,
 MentionsOutput, PredicatesOutput, VocabularyOutput, assemble_graph, run_pure_pipeline,
 stage_edges, stage_embeddings, stage_mentions, stage_predicates, stage_vocabulary,
 validate_edges_output, validate_embeddings_output, validate_mentions_output,
 validate_predicates_output, validate_vocabulary_output)

PREDICATES=["ruled","traveled_to","associated_with"]
CHUNKS=[
 Chunk(1,"Odin ruled Asgard.",(2.0,1.0,0.0)),
 Chunk(2,"Odin traveled to meet Thor.",(2.0,1.0,0.0)),
 Chunk(3,"Thor traveled to Asgard.",(2.0,1.0,0.0)),
 Chunk(4,"Odin alone ponders.",(2.0,1.0,0.0)),
 Chunk(5,"Thor alone waits.",(2.0,1.0,0.0)),
 Chunk(6,"Asgard alone shines.",(2.0,1.0,0.0)),
]
DOCS=[Document(1,"D1"),Document(2,"D2"),Document(3,"D3")]
def extractor(doc):
    if doc.id==1: return [{"name":"Odin","kind":"deity","aliases":[]},{"name":"Asgard","kind":"place","aliases":[]}]
    if doc.id==2: return [{"name":"Odin","kind":"deity","aliases":[]},{"name":"Thor","kind":"deity","aliases":[]}]
    return [{"name":"Thor","kind":"deity","aliases":[]},{"name":"Asgard","kind":"place","aliases":[]},{"name":5}]
def embedder(texts):
    out=[]
    for t in texts:
        low=t.lower()
        if "ruled" in low: out.append([1.0,0.0,0.0])
        elif "traveled" in low: out.append([0.0,1.0,0.0])
        else: out.append([0.0,0.0,1.0])
    return out
def pipeline(): return run_pure_pipeline(DOCS, CHUNKS, extractor, embedder, predicates=PREDICATES, top_k=2, min_sim=0.5)

def test_fixture_equality_with_core_helpers():
    snap=pipeline()
    # Independent composition via core helpers directly
    vocab={}; 
    for d in DOCS: core._merge_vocabulary(vocab, extractor(d))
    entities=list(vocab.values())
    patterns={core._normalize_name(e["name"]): [core._entity_regex(n) for n in [e["name"],*e["aliases"]]] for e in entities}
    mentions={}
    for k,pats in patterns.items():
        ids=sorted(c.id for c in CHUNKS if any(p.search(c.text) for p in pats))
        if ids: mentions[k]=ids
    assert mentions=={"odin":[1,2,4],"thor":[2,3,5],"asgard":[1,3,6]}
    # hand-computed entity embeddings mirroring core.compute_entity_embeddings arithmetic
    chunk_embs={}
    for c in CHUNKS:
        v=np.array(c.embedding,dtype=np.float32); n=np.linalg.norm(v.astype(np.float64)); chunk_embs[c.id]=v/n
    embs={}
    for k,ids in mentions.items():
        mean=np.mean([chunk_embs[i] for i in ids],axis=0); n=np.linalg.norm(mean.astype(np.float64)); embs[k]=(mean/n).astype(np.float32)
    keys=sorted(embs.keys())
    mat=np.stack([embs[k] for k in keys])
    edges=sorted(core.build_edges(keys, mat, top_k=2, min_sim=0.5))
    assert [(a,b) for a,b,_ in edges]==[(0,1),(0,2),(1,2)]
    sim_map={(a,b):float(s) for a,b,s in edges}
    by_key={core._normalize_name(e["name"]): e for e in entities}
    expected=GraphSnapshot(
        entities=[{"name":by_key[k]["name"],"kind":by_key[k]["kind"],"mentions":len(mentions[k])} for k in keys],
        entity_chunks={by_key[k]["name"]: mentions[k] for k in keys},
        relations=[
            {"subject":"Asgard","predicate":"ruled","object":"Odin","sim":sim_map[(0,1)],"evidence":[1]},
            {"subject":"Asgard","predicate":"traveled_to","object":"Thor","sim":sim_map[(0,2)],"evidence":[3]},
            {"subject":"Odin","predicate":"traveled_to","object":"Thor","sim":sim_map[(1,2)],"evidence":[2]},
        ])
    expected.validate()
    assert snap==expected
    assert snap.content_hash()==expected.content_hash()
    assert snap.canonical_json()==expected.canonical_json()

def test_determinism():
    a=pipeline(); b=pipeline(); assert a==b and a.content_hash()==b.content_hash() and len(a.content_hash())==64

def test_stage_functions_individually():
    v=stage_vocabulary(DOCS, extractor); assert v.total_documents==3 and v.failed_documents==0 and len(v.entities)==3
    m=stage_mentions(v, CHUNKS); assert m.mentions["odin"]==[1,2,4]
    e=stage_embeddings(m, CHUNKS); assert sorted(e.embeddings)==["asgard","odin","thor"]
    ed=stage_edges(e, top_k=2, min_sim=0.5); assert [(a,b) for a,b,_ in ed.edges]==[(0,1),(0,2),(1,2)]
    keys=sorted(e.embeddings); by={core._normalize_name(x["name"]):x for x in v.entities}; names=[by[k]["name"] for k in keys]
    p=stage_predicates(ed, keys, names, m, CHUNKS, embedder, predicates=PREDICATES)
    assert p.predicates[(0,1)][0]=="ruled"
    g=assemble_graph(v,m,e,ed,p); assert g==pipeline()

# contract rejections
def test_vocab_validation_rejects():
    with pytest.raises(ValueError): validate_vocabulary_output(VocabularyOutput(entities=[{"name":"Odin","kind":"deity","aliases":[]}], total_documents=0, failed_documents=1))
    with pytest.raises(ValueError): validate_vocabulary_output(VocabularyOutput(entities=[{"name":" Odin ","kind":"deity","aliases":[]}], total_documents=1, failed_documents=0))
    with pytest.raises(ValueError): validate_vocabulary_output("nope")
def test_mentions_validation_rejects_dangling_and_unsorted():
    v=VocabularyOutput(entities=[{"name":"Odin","kind":"deity","aliases":[]}], total_documents=1, failed_documents=0)
    with pytest.raises(ValueError): validate_mentions_output(MentionsOutput(mentions={"thor":[1]}), v)
    with pytest.raises(ValueError): validate_mentions_output(MentionsOutput(mentions={"odin":[2,1]}), v)
def test_embeddings_validation_rejects():
    with pytest.raises(ValueError): validate_embeddings_output(EmbeddingsOutput(embeddings={"odin":[2.0,0.0]}))
    with pytest.raises(ValueError): validate_embeddings_output(EmbeddingsOutput(embeddings={"odin":[0.0,0.0]}))
    with pytest.raises(ValueError): validate_embeddings_output(EmbeddingsOutput(embeddings={"odin":[1.0,0.0],"thor":[1.0,0.0,0.0]}))
    with pytest.raises(ValueError): validate_embeddings_output(EmbeddingsOutput(embeddings={"odin":[float("nan"),0.0]}))
def test_edges_validation_rejects():
    with pytest.raises(ValueError): validate_edges_output(EdgesOutput(edges=[(1,1,0.5)]))
    with pytest.raises(ValueError): validate_edges_output(EdgesOutput(edges=[(2,1,0.5)]))
    with pytest.raises(ValueError): validate_edges_output(EdgesOutput(edges=[(0,1,1.5)]))
def test_predicates_validation_rejects():
    with pytest.raises(ValueError): validate_predicates_output(PredicatesOutput(predicates={(0,1):("unknown_pred",[1])}), PREDICATES)
    with pytest.raises(ValueError): validate_predicates_output(PredicatesOutput(predicates={(0,1):("ruled",[])}), PREDICATES)
def test_empty_vocab_yields_empty_valid_snapshot():
    snap=run_pure_pipeline(DOCS, CHUNKS, lambda d: [], embedder, predicates=PREDICATES)
    assert snap.entities==[] and snap.relations==[] and snap.entity_chunks=={}; snap.validate()
    snap2=run_pure_pipeline(DOCS, CHUNKS, lambda d: (_ for _ in ()).throw(RuntimeError("boom")), embedder, predicates=PREDICATES)
    assert snap2.entities==[]; snap2.validate()

def test_stage_edges_clamps_float32_sim_overshoot():
    # Two near-parallel float32 embeddings whose float32 dot product is
    # 1.0000001192092896 — a true cosine of ~1.0 landing a float32
    # epsilon ABOVE 1. Before the clamp this raised "edge sim out of
    # range" in EdgesOutput.validate and killed real builds.
    v = [-0.23727521300315857, 0.15882250666618347, -0.4032704830169678,
         -0.6764271259307861, -0.24733299016952515, -0.48220402002334595,
         0.05273137986660004, 0.04266447573900223]
    w = [-0.23719601333141327, 0.15879255533218384, -0.4032245874404907,
         -0.6764535903930664, -0.2474420964717865, -0.4822115898132324,
         0.052790407091379166, 0.04243852198123932]
    e = EmbeddingsOutput(embeddings={"odin": v, "odin-near": w, "thor": [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]})
    ed = stage_edges(e, top_k=2, min_sim=0.5)
    sims = {(a, b): s for a, b, s in ed.edges}
    assert sims[(0, 1)] == 1.0
    assert all(-1.0 <= s <= 1.0 for s in sims.values())

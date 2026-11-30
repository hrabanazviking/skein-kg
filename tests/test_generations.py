"""S-007 staged generations + incremental update tests: no DB, no Ollama."""
from __future__ import annotations
import pytest
from skein.generations import (GenerationStore, build_per_doc_contributions,
 diff_generations, incremental_snapshot, snapshot_from_contributions)
from skein.stages import Chunk, Document, GraphSnapshot, run_pure_pipeline

PREDICATES=["ruled","traveled_to","associated_with"]
def embedder(texts):
    out=[]
    for t in texts:
        low=t.lower()
        if "ruled" in low: out.append([1.0,0.0,0.0])
        elif "traveled" in low: out.append([0.0,1.0,0.0])
        else: out.append([0.0,0.0,1.0])
    return out

# ---- main fixture: partitioned chunks, distinct embeddings ----
CHUNKS_V1=[
 Chunk(1,"Odin ruled Asgard.",(4.0,1.0,0.0,0.0)),
 Chunk(2,"Odin traveled to meet Thor.",(3.0,2.0,0.5,0.0)),
 Chunk(3,"Thor traveled to Asgard.",(1.0,3.5,0.0,0.5)),
 Chunk(4,"Odin alone ponders.",(4.5,0.5,0.2,0.0)),
 Chunk(5,"Thor alone waits.",(0.5,4.0,0.1,0.0)),
 Chunk(6,"Asgard alone shines.",(1.5,1.0,3.5,0.0)),
]
CHUNKS_V2=[Chunk(c.id, "Odin traveled to Asgard alone." if c.id==2 else c.text, c.embedding) for c in CHUNKS_V1]
DOCS=[Document(1,"D1","",(1,4)),Document(2,"D2","",(2,)),Document(3,"D3","",(3,5,6))]
def extractor_v1(doc):
    if doc.id==1: return [{"name":"Odin","kind":"deity","aliases":[]},{"name":"Asgard","kind":"place","aliases":[]}]
    if doc.id==2: return [{"name":"Odin","kind":"deity","aliases":[]},{"name":"Thor","kind":"deity","aliases":[]}]
    return [{"name":"Thor","kind":"deity","aliases":[]},{"name":"Asgard","kind":"place","aliases":[]}]
def extractor_v2(doc):
    if doc.id==2: return [{"name":"Odin","kind":"deity","aliases":[]},{"name":"Asgard","kind":"place","aliases":[]}]
    return extractor_v1(doc)
def full(chunks, extractor): return run_pure_pipeline(DOCS, chunks, extractor, embedder, predicates=PREDICATES, top_k=2, min_sim=0.5)

# ---- GenerationStore ----
def test_stage_publish_happy_path(tmp_path):
    store=GenerationStore(tmp_path/"store")
    s1=full(CHUNKS_V1, extractor_v1); s2=full(CHUNKS_V2, extractor_v2)
    assert store.current() is None
    r1=store.stage(s1, parent_id=None, manifest_fingerprint="mf1", model_versions={"embed":"m1"}, config={"top_k":2})
    assert r1["status"]=="staged" and r1["snapshot_hash"]==s1.content_hash() and r1["manifest_fingerprint"]=="mf1"
    assert store.current() is None  # staging never touches the pointer
    store.publish(r1["id"])
    assert store.current().content_hash()==s1.content_hash()
    r2=store.stage(s2, parent_id=r1["id"], manifest_fingerprint="mf2")
    store.publish(r2["id"])
    assert store.current().content_hash()==s2.content_hash()
    assert store.get(r1["id"]).content_hash()==s1.content_hash()  # previous generation remains readable
    rec=store.get_record(r2["id"]); assert rec["parent"]==r1["id"] and rec["status"]=="published" and rec["published_at"]
    q=store.validate_generation(r2["id"])
    assert q["valid"] and q["n_entities"]==3 and q["n_relations"]==len(s2.relations) and q["orphan_relations"]==0 and q["dangling_evidence"]==0

def test_failed_build_survival(tmp_path):
    store=GenerationStore(tmp_path/"store")
    s1=full(CHUNKS_V1, extractor_v1)
    r1=store.stage(s1); store.publish(r1["id"])
    before=store.current().content_hash(); before_id=store.current_id()
    bad=GraphSnapshot(entities=[{"name":"Odin","kind":"deity","mentions":1}], entity_chunks={"Odin":[1]},
        relations=[{"subject":"Odin","predicate":"ruled","object":"Missing","sim":0.9,"evidence":[1]}])
    rb=store.stage(bad, parent_id=r1["id"])
    q=store.validate_generation(rb["id"])
    assert not q["valid"] and q["orphan_relations"]==1
    with pytest.raises(ValueError): store.publish(rb["id"])
    assert store.current_id()==before_id and store.current().content_hash()==before

def test_rollback_restores_previous_hash(tmp_path):
    store=GenerationStore(tmp_path/"store")
    s1=full(CHUNKS_V1, extractor_v1); s2=full(CHUNKS_V2, extractor_v2)
    r1=store.stage(s1); store.publish(r1["id"])
    r2=store.stage(s2, parent_id=r1["id"]); store.publish(r2["id"])
    assert store.current().content_hash()==s2.content_hash()
    store.rollback()
    assert store.current_id()==r1["id"] and store.current().content_hash()==s1.content_hash()
    store.rollback(to_id=r2["id"])
    assert store.current().content_hash()==s2.content_hash()

def test_rollback_no_prior_fails_cleanly(tmp_path):
    store=GenerationStore(tmp_path/"store")
    with pytest.raises(ValueError): store.rollback()
    s1=full(CHUNKS_V1, extractor_v1)
    r1=store.stage(s1); store.publish(r1["id"])
    with pytest.raises(ValueError): store.rollback()
    assert store.current().content_hash()==s1.content_hash()

# ---- diff ----
def test_diff_correctness():
    old=GraphSnapshot(entities=[{"name":"Odin","kind":"deity","mentions":2},{"name":"Thor","kind":"deity","mentions":1}],
        entity_chunks={"Odin":[1,2],"Thor":[2]},
        relations=[{"subject":"Odin","predicate":"ruled","object":"Thor","sim":0.9,"evidence":[2]}])
    new=GraphSnapshot(entities=[{"name":"Odin","kind":"deity","mentions":3},{"name":"Freya","kind":"deity","mentions":1}],
        entity_chunks={"Odin":[1,2,3],"Freya":[3]},
        relations=[{"subject":"Freya","predicate":"ruled","object":"Odin","sim":0.8,"evidence":[3,1]}])
    d=diff_generations(old, new)
    assert d["entities_added"]==["Freya"] and d["entities_removed"]==["Thor"]
    assert [m["name"] for m in d["entities_modified"]]==["Odin"]
    assert d["counts"]["relations_added"]==1 and d["counts"]["relations_removed"]==1
    assert d["quality"]["old"]["mean_evidence_per_relation"]==1.0
    assert d["quality"]["new"]["mean_evidence_per_relation"]==2.0
    assert d["quality"]["mean_evidence_per_relation_delta"]==1.0
    assert d["quality"]["new"]["evidence_coverage"]==1.0

# ---- incremental == full ----
def test_incremental_equals_full():
    old_snap=full(CHUNKS_V1, extractor_v1); new_full=full(CHUNKS_V2, extractor_v2)
    old_pd=build_per_doc_contributions(DOCS, CHUNKS_V1, extractor_v1)
    new_pd=build_per_doc_contributions(DOCS, CHUNKS_V2, extractor_v2)
    snap, delta, report=incremental_snapshot(old_snap, old_pd, new_pd, chunks=CHUNKS_V2, embedder=embedder, predicates=PREDICATES, top_k=2, min_sim=0.5)
    assert snap==new_full and snap.content_hash()==new_full.content_hash()
    assert report["changed_docs"]==[2]
    assert report["n_predicates_reevaluated"]==1 and report["n_predicates_reevaluated"] < len(old_snap.relations)
    assert report["predicates_reevaluated"]==[["Asgard","Odin"]]
    assert set(report["entities_recomputed"])=={"Odin","Thor","Asgard"}
    assert delta["counts"]["relations_removed"]>=1  # Odin-Thor relation lost its evidence

# ---- bounded work on an untouched component ----
BCHUNKS_V1=[Chunk(11,"Alpha ruled Beta.",(4.0,1.0,0.0,0.0)), Chunk(12,"Beta ruled Alpha.",(3.0,2.0,0.0,0.0)),
 Chunk(21,"Gamma ruled Delta.",(0.0,0.0,4.0,1.0)), Chunk(22,"Delta ruled Gamma.",(0.0,0.0,3.0,2.0))]
BCHUNKS_V2=[Chunk(c.id, "Beta alone waits." if c.id==12 else c.text, c.embedding) for c in BCHUNKS_V1]
BDOCS=[Document(1,"A","",(11,12)), Document(2,"B","",(21,22))]
def bextractor(doc):
    if doc.id==1: return [{"name":"Alpha","kind":"person","aliases":[]},{"name":"Beta","kind":"person","aliases":[]}]
    return [{"name":"Gamma","kind":"person","aliases":[]},{"name":"Delta","kind":"person","aliases":[]}]
def bfull(chunks): return run_pure_pipeline(BDOCS, chunks, bextractor, embedder, predicates=PREDICATES, top_k=2, min_sim=0.5)
def test_incremental_bounded_work():
    old_snap=bfull(BCHUNKS_V1); new_full=bfull(BCHUNKS_V2)
    old_pd=build_per_doc_contributions(BDOCS, BCHUNKS_V1, bextractor)
    new_pd=build_per_doc_contributions(BDOCS, BCHUNKS_V2, bextractor)
    snap, delta, report=incremental_snapshot(old_snap, old_pd, new_pd, chunks=BCHUNKS_V2, embedder=embedder, predicates=PREDICATES, top_k=2, min_sim=0.5)
    assert snap==new_full and snap.content_hash()==new_full.content_hash()
    assert report["entities_recomputed"]==["Alpha","Beta"]
    assert report["entities_reused"]==["Delta","Gamma"]
    assert report["n_predicates_reevaluated"]==1 and report["n_predicates_carried"]==1
    assert report["n_predicates_reevaluated"] < len(old_snap.relations)

# ---- retraction / reference counting ----
RCHUNKS=[Chunk(21,"Gamma ruled Delta.",(0.0,0.0,4.0,1.0)), Chunk(22,"Delta ruled Gamma.",(0.0,0.0,3.0,2.0)),
 Chunk(23,"Gamma met Epsilon.",(0.0,1.0,4.0,0.0))]
RDOCS=[Document(2,"B","",(21,22)), Document(3,"C","",(23,))]
def rextractor(doc):
    if doc.id==2: return [{"name":"Gamma","kind":"person","aliases":[]},{"name":"Delta","kind":"person","aliases":[]}]
    return [{"name":"Gamma","kind":"person","aliases":[]},{"name":"Epsilon","kind":"person","aliases":[]}]
def test_retraction_refcounting():
    old_snap=run_pure_pipeline(RDOCS, RCHUNKS, rextractor, embedder, predicates=PREDICATES, top_k=2, min_sim=0.5)
    assert {e["name"] for e in old_snap.entities}=={"Gamma","Delta","Epsilon"}
    old_pd=build_per_doc_contributions(RDOCS, RCHUNKS, rextractor)
    new_pd={2: old_pd[2]}  # document 3 removed entirely
    remaining_chunks=RCHUNKS[:2]
    snap, delta, report=incremental_snapshot(old_snap, old_pd, new_pd, chunks=remaining_chunks, embedder=embedder, predicates=PREDICATES, top_k=2, min_sim=0.5)
    expected=run_pure_pipeline(RDOCS[:1], remaining_chunks, rextractor, embedder, predicates=PREDICATES, top_k=2, min_sim=0.5)
    assert snap==expected and snap.content_hash()==expected.content_hash()
    names={e["name"] for e in snap.entities}
    assert names=={"Gamma","Delta"}  # shared entity survives, sole-supported Epsilon retracted
    gamma=[e for e in snap.entities if e["name"]=="Gamma"][0]; assert gamma["mentions"]==2  # reduced evidence
    assert delta["entities_removed"]==["Epsilon"]
    assert any(r["object"]=="Epsilon" or r["subject"]=="Epsilon" for r in delta["relations_removed"])
    assert {(r["subject"],r["object"]) for r in snap.relations}=={("Delta","Gamma")}

# ---- reconciliation: explicit rules only ----
def _contrib(name, key, cid, text, emb, aliases=None):
    return {"entities":[{"name":name,"kind":"deity","aliases":aliases or []}], "mentions":{key:[cid]},
            "chunk_embeddings":{cid:list(emb)}, "chunk_texts":{cid:text}, "chunk_ids":[cid]}
def test_reconciliation_alias_vs_near_name():
    pd={1:_contrib("Odin","odin",1,"Odin speaks.",(1.0,0.0,0.0)), 2:_contrib("Odinson","odinson",2,"Odinson speaks.",(0.0,1.0,0.0))}
    snap=snapshot_from_contributions(pd, embedder=embedder, predicates=PREDICATES, top_k=2, min_sim=0.5)
    assert {e["name"] for e in snap.entities}=={"Odin","Odinson"}  # near-names NOT merged on similarity
    merged=snapshot_from_contributions(pd, embedder=embedder, predicates=PREDICATES, top_k=2, min_sim=0.5, alias_map={"Odinson":"Odin"})
    assert [e["name"] for e in merged.entities]==["Odin"] and merged.entity_chunks=={"Odin":[1,2]}
    pd2={1:_contrib("Odin","odin",1,"Odin speaks.",(1.0,0.0,0.0), aliases=["Odinson"]), 2:_contrib("Odinson","odinson",2,"Odinson speaks.",(0.0,1.0,0.0))}
    merged2=snapshot_from_contributions(pd2, embedder=embedder, predicates=PREDICATES, top_k=2, min_sim=0.5)
    assert [e["name"] for e in merged2.entities]==["Odin"]  # declared alias in vocabulary record merges

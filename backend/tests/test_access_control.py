import numpy as np
import pytest

from app import embeddings, pg, retriever
from app.retriever import retrieve_passages
from app.textproc import analyze

PKG2_QUESTION = "What is the borrow area compensation or 250 MT pile load test for PKG-2?"


def test_pkg1_engineer_cannot_retrieve_pkg2_minutes(pkg1_user):
    passages, _ = retrieve_passages(PKG2_QUESTION, pkg1_user)
    assert "MoM 02 - PKG-2 Bridge & Borrow Review" not in [p.doc_title for p in passages]
    assert all(p.package in ("all", "PKG-1") for p in passages)


def test_pkg2_engineer_cannot_retrieve_pkg1_minutes(pkg2_user):
    passages, _ = retrieve_passages("What is the 132kV tower shifting and Rs 42 lakh quarry royalty waiver in PKG-1?", pkg2_user)
    assert "MoM 01 - PKG-1 Land & Utility Review" not in [p.doc_title for p in passages]
    assert all(p.package in ("all", "PKG-2") for p in passages)


def test_pkg2_engineer_can_see_own_package_minutes(pkg2_user):
    passages, _ = retrieve_passages("What pile load test is required at chainage 28+400?", pkg2_user)
    assert any(p.doc_title == "MoM 02 - PKG-2 Bridge & Borrow Review" for p in passages)


def test_head_office_sees_both_packages(head_office_user):
    p1, _ = retrieve_passages("132kV tower shifting quarry royalty", head_office_user)
    p2, _ = retrieve_passages("250 MT kentledge pile load test borrow area", head_office_user)
    assert any(p.package == "PKG-1" for p in p1)
    assert any(p.package == "PKG-2" for p in p2)


def _pkg2_chunk_ids():
    with pg.worker_session() as conn:
        return {r["id"] for r in conn.execute(
            "SELECT c.id FROM chunks c JOIN documents d ON d.id = c.document_id WHERE d.package_code = 'PKG-2'"
        )}


def test_filter_is_inside_every_candidate_query(pkg1_user):
    """No PKG-2 chunk is scored by BM25, vector or clause search for a PKG-1 engineer, i.e.
    the filter runs in the search itself, before ranking and before the model."""
    hidden = _pkg2_chunk_ids()
    assert hidden
    params = {"uid": pkg1_user.id, "as_on": None}
    terms = list(dict.fromkeys(analyze(PKG2_QUESTION + " kentledge chainage 28+400")))
    with pg.session(pkg1_user.id) as conn:
        corpus = retriever._corpus_stats(conn, params, terms)
        bm25 = retriever._bm25(conn, params, corpus, terms)
        sem = retriever._semantic(conn, params, embeddings.embed_query(PKG2_QUESTION))
        direct, subtree, amending = retriever._clause_candidates(conn, params, ["4.12.3", "13.3"])
    assert not (set(bm25) | set(sem) | direct | subtree | amending) & hidden


def test_row_level_security_blocks_raw_reads(pkg1_user, pkg2_user):
    """Even a query with no filter at all returns no PKG-2 text to a PKG-1 engineer."""
    hidden = _pkg2_chunk_ids()
    with pg.session(pkg1_user.id) as conn:
        visible = {r["id"] for r in conn.execute("SELECT id FROM chunks")}
        terms = {r["chunk_id"] for r in conn.execute("SELECT chunk_id FROM chunk_terms")}
    assert not visible & hidden
    assert not terms & hidden
    with pg.session(pkg2_user.id) as conn:
        assert hidden <= {r["id"] for r in conn.execute("SELECT id FROM chunks")}
    with pg.session(None) as conn:  # no user set -> nothing
        assert conn.execute("SELECT count(*) AS n FROM chunks").fetchone()["n"] == 0


def test_api_role_cannot_write_the_index(pkg1_user):
    import psycopg

    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with pg.session(pkg1_user.id) as conn:
            conn.execute("DELETE FROM chunks")


def _doc_id(title):
    with pg.worker_session() as conn:
        return conn.execute("SELECT id FROM documents WHERE title = %s", [title]).fetchone()["id"]


def test_hidden_document_endpoints_return_404(make_client):
    eng1 = make_client("eng_pkg1")
    doc = _doc_id("MoM 02 - PKG-2 Bridge & Borrow Review")
    assert eng1.get(f"/api/documents/{doc}/page/1").status_code == 404
    assert eng1.get(f"/api/documents/{doc}/file").status_code == 404
    assert eng1.get(f"/api/documents/{doc}/events").status_code == 404
    titles = [d["title"] for d in eng1.get("/api/documents").json()["documents"]]
    assert "MoM 02 - PKG-2 Bridge & Borrow Review" not in titles
    assert "MoM 01 - PKG-1 Land & Utility Review" in titles

    eng2 = make_client("eng_pkg2")
    assert eng2.get(f"/api/documents/{doc}/page/1").status_code == 200


def test_grant_and_revoke_single_document(make_client, pkg1_user):
    admin = make_client("admin")
    doc = _doc_id("MoM 02 - PKG-2 Bridge & Borrow Review")

    before, _ = retrieve_passages("kentledge pile load test chainage 28+400", pkg1_user)
    assert all(p.doc_id != doc for p in before)

    assert admin.post(f"/api/documents/{doc}/grants", json={"user_id": pkg1_user.id}).status_code == 201
    try:
        after, _ = retrieve_passages("kentledge pile load test chainage 28+400", pkg1_user)
        assert any(p.doc_id == doc for p in after)
        readers = admin.get(f"/api/documents/{doc}/access").json()["readers"]
        assert {"username": "eng_pkg1", "reason": "grant"} in [
            {"username": r["username"], "reason": r["reason"]} for r in readers
        ]
        # Grant is per user: the other PKG-1-only user would still not see it
        assert "eng_pkg12" in [r["username"] for r in readers]  # via package PKG-2
    finally:
        assert admin.delete(f"/api/documents/{doc}/grants/{pkg1_user.id}").status_code == 200

    revoked, _ = retrieve_passages("kentledge pile load test chainage 28+400", pkg1_user)
    assert all(p.doc_id != doc for p in revoked)


def test_package_reassignment_takes_effect_immediately(make_client, db):
    admin = make_client("admin")
    eng = make_client("eng_pkg1")
    user = db["eng_pkg1"]
    doc = _doc_id("MoM 02 - PKG-2 Bridge & Borrow Review")
    try:
        r = admin.put(f"/api/admin/users/{user.id}/packages", json={"packages": ["PKG-2"]})
        assert r.status_code == 200 and r.json()["user"]["packages"] == ["PKG-2"]
        # Same session, next request: now sees PKG-2, no longer PKG-1
        titles = [d["title"] for d in eng.get("/api/documents").json()["documents"]]
        assert "MoM 02 - PKG-2 Bridge & Borrow Review" in titles
        assert "MoM 01 - PKG-1 Land & Utility Review" not in titles
        assert eng.get(f"/api/documents/{doc}/page/1").status_code == 200
    finally:
        admin.put(f"/api/admin/users/{user.id}/packages", json={"packages": ["PKG-1"]})


def test_engineer_cannot_use_admin_endpoints(make_client):
    eng = make_client("eng_pkg1")
    assert eng.get("/api/admin/users").status_code == 403
    assert eng.get("/api/admin/stats").status_code == 403
    assert eng.get("/api/admin/ingestion/events").status_code == 403
    assert eng.post("/api/documents/1/rollback", json={"version_id": 1, "note": "nope"}).status_code == 403
    assert eng.get("/api/documents/1/versions").status_code == 403

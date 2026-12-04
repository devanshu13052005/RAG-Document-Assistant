"""Version chains: replace, rollback, failed versions, stale writes, old citations."""

import pytest

from app import pg
from app.retriever import retrieve_passages

QUESTION = "What is the maximum bitumen storage time under clause 7.1?"


def _upload(admin, path, **data):
    with open(path, "rb") as f:
        return admin.post("/api/documents", files={"file": (path.name, f, "application/pdf")}, data={
            "doc_type": "specification", "date_of_issue": "2024-01-01", "effective_date": "2024-01-01",
            "package": "all", **data})


def _new_version(admin, doc_id, path, **data):
    with open(path, "rb") as f:
        return admin.post(f"/api/documents/{doc_id}/versions",
                          files={"file": (path.name, f, "application/pdf")}, data=data)


def _answers(user):
    passages, _ = retrieve_passages(QUESTION, user)
    return " ".join(p.content for p in passages if p.doc_title == "Storage Spec")


@pytest.fixture
def storage_spec(make_client, make_pdf, run_worker):
    admin = make_client("admin")
    v1 = make_pdf("storage-v1", ["Clause 7.1 Maximum bitumen storage time is 12 hours only."])
    r = _upload(admin, v1, title="Storage Spec")
    assert r.status_code == 201, r.text
    run_worker()
    admin.v1_path = v1
    yield admin, r.json()["document_id"]
    admin.delete(f"/api/documents/{r.json()['document_id']}")


def test_replace_rollback_and_version_chain(storage_spec, make_pdf, run_worker, head_office_user, make_client):
    admin, doc = storage_spec
    assert "12 hours" in _answers(head_office_user)

    v2 = make_pdf("storage-v2", ["Clause 7.1 Maximum bitumen storage time is 48 hours under heating."])
    r = _new_version(admin, doc, v2, change_note="corrected storage time")
    assert r.status_code == 201, r.text
    assert r.json()["version_no"] == 2

    # Queued but not indexed yet: answers still come from v1, never from a half-built v2
    assert "12 hours" in _answers(head_office_user)
    run_worker()

    text = _answers(head_office_user)
    assert "48 hours" in text and "12 hours" not in text

    versions = admin.get(f"/api/documents/{doc}/versions").json()
    v = {x["version_no"]: x for x in versions["versions"]}
    assert v[2]["is_current"] and not v[1]["is_current"]
    assert v[2]["parent_version_id"] == v[1]["id"]
    assert v[1]["status"] == v[2]["status"] == "ready"

    # Rollback to v1
    r = admin.post(f"/api/documents/{doc}/rollback", json={
        "version_id": v[1]["id"], "expected_current_version_id": v[2]["id"], "note": "v2 had a typo"})
    assert r.status_code == 200, r.text
    text = _answers(head_office_user)
    assert "12 hours" in text and "48 hours" not in text

    # Stale write: someone else's view still thinks v2 is current
    r = admin.post(f"/api/documents/{doc}/rollback", json={
        "version_id": v[2]["id"], "expected_current_version_id": v[2]["id"], "note": "roll forward"})
    assert r.status_code == 409

    # Roll forward with the right expectation
    r = admin.post(f"/api/documents/{doc}/rollback", json={
        "version_id": v[2]["id"], "expected_current_version_id": v[1]["id"], "note": "roll forward"})
    assert r.status_code == 200
    assert "48 hours" in _answers(head_office_user)

    events = [e["event_type"] for e in admin.get(f"/api/documents/{doc}/versions").json()["events"]]
    assert events[:2] == ["rolled_back", "rolled_back"]
    assert events.count("activated") == 2 and events.count("uploaded") == 2


def test_failed_version_never_becomes_current(storage_spec, tmp_path, run_worker, head_office_user):
    admin, doc = storage_spec
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"%PDF-1.4\nthis is not really a pdf\n%%EOF")
    r = _new_version(admin, doc, broken)
    assert r.status_code == 201
    run_worker()

    versions = admin.get(f"/api/documents/{doc}/versions").json()["versions"]
    failed = next(x for x in versions if x["version_no"] == 2)
    assert failed["status"] == "failed" and failed["error_reason"]
    assert failed["job_status"] == "failed"
    current = next(x for x in versions if x["is_current"])
    assert current["version_no"] == 1
    assert "12 hours" in _answers(head_office_user)

    listed = next(d for d in admin.get("/api/documents").json()["documents"] if d["id"] == doc)
    assert listed["status"] == "failed" and listed["latest_error"]
    assert listed["current_version_no"] == 1

    # A failed version cannot be made current
    r = admin.post(f"/api/documents/{doc}/rollback", json={"version_id": failed["id"], "note": "try it"})
    assert r.status_code == 409


def test_retry_failed_version(storage_spec, run_worker):
    admin, doc = storage_spec
    with pg.worker_session() as conn:
        v = conn.execute("SELECT current_version_id AS id FROM documents WHERE id = %s", [doc]).fetchone()
        # Simulate an infrastructure failure on a good version
        conn.execute("UPDATE document_versions SET status = 'failed', error_reason = 'boom' WHERE id = %s", [v["id"]])
        conn.execute("UPDATE ingestion_jobs SET status = 'failed', error = 'boom', finished_at = now() WHERE version_id = %s", [v["id"]])
    r = admin.post(f"/api/documents/{doc}/versions/{v['id']}/retry")
    assert r.status_code == 200 and r.json()["attempt"] == 2
    run_worker()
    with pg.worker_session() as conn:
        status = conn.execute("SELECT status FROM document_versions WHERE id = %s", [v["id"]]).fetchone()["status"]
    assert status == "ready"
    assert admin.post(f"/api/documents/{doc}/versions/{v['id']}/retry").status_code == 409


def test_duplicate_upload_rejected(storage_spec):
    admin, doc = storage_spec
    assert _new_version(admin, doc, admin.v1_path).status_code == 409


def test_rollback_is_admin_only_and_version_must_belong(storage_spec, make_client):
    admin, doc = storage_spec
    hd = make_client("headoffice")
    with pg.worker_session() as conn:
        cur = conn.execute("SELECT current_version_id AS id FROM documents WHERE id = %s", [doc]).fetchone()["id"]
        other = conn.execute(
            "SELECT current_version_id AS id FROM documents WHERE title = 'Contract Conditions'").fetchone()["id"]
    assert hd.post(f"/api/documents/{doc}/rollback", json={"version_id": cur, "note": "head office"}).status_code == 403
    assert admin.post(f"/api/documents/{doc}/rollback", json={"version_id": other, "note": "wrong doc"}).status_code == 404
    assert admin.post(f"/api/documents/{doc}/rollback", json={"version_id": cur, "note": "same"}).status_code == 409


def test_old_citation_still_opens_its_version(storage_spec, make_pdf, run_worker, make_client, head_office_user):
    admin, doc = storage_spec
    passages, _ = retrieve_passages(QUESTION, head_office_user)
    old = next(p for p in passages if p.doc_title == "Storage Spec")

    v2 = make_pdf("storage-v2b", ["Clause 7.1 Maximum bitumen storage time is 24 hours."])
    assert _new_version(admin, doc, v2).status_code == 201
    run_worker()

    reader = make_client("eng_pkg1")
    r = reader.get(f"/api/documents/{doc}/page/1", params={"chunk_id": old.chunk_id, "version_id": old.version_id})
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    f = reader.get(f"/api/documents/{doc}/file", params={"version_id": old.version_id})
    assert f.status_code == 200 and f.content.startswith(b"%PDF")
    assert reader.get(f"/api/documents/{doc}/file", params={"version_id": 999999}).status_code == 404


def test_new_upload_does_not_override_a_later_rollback(storage_spec, make_pdf, run_worker):
    """v2 uploaded, admin rolls back to... v1 is current; v3 queued, then admin rolls back
    to v1 again before v3 finishes: v3 must not silently become current."""
    admin, doc = storage_spec
    v2 = make_pdf("s2", ["Clause 7.1 Maximum bitumen storage time is 30 hours."])
    _new_version(admin, doc, v2)
    run_worker()
    v3 = make_pdf("s3", ["Clause 7.1 Maximum bitumen storage time is 36 hours."])
    _new_version(admin, doc, v3)  # queued, not yet indexed
    vs = {x["version_no"]: x for x in admin.get(f"/api/documents/{doc}/versions").json()["versions"]}
    assert admin.post(f"/api/documents/{doc}/rollback", json={"version_id": vs[1]["id"], "note": "back to v1"}).status_code == 200
    run_worker()
    vs = {x["version_no"]: x for x in admin.get(f"/api/documents/{doc}/versions").json()["versions"]}
    assert vs[3]["status"] == "ready" and not vs[3]["is_current"]
    assert vs[1]["is_current"]


def test_database_refuses_unready_current_version(storage_spec):
    import psycopg

    _, doc = storage_spec
    with pg.worker_session() as conn:
        v = conn.execute(
            """INSERT INTO document_versions (document_id, version_no, original_filename, storage_path, sha256,
                   size_bytes, date_of_issue, effective_date)
               VALUES (%s, 99, 'x.pdf', 'x/99.pdf', sha256('x'), 1, '2024-01-01', '2024-01-01') RETURNING id""",
            [doc],
        ).fetchone()["id"]
    with pytest.raises(psycopg.errors.CheckViolation):
        with pg.worker_session() as conn:
            conn.execute("UPDATE documents SET current_version_id = %s WHERE id = %s", [v, doc])
    with pg.worker_session() as conn:
        conn.execute("DELETE FROM document_versions WHERE id = %s", [v])

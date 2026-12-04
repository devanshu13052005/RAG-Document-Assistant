from app.retriever import retrieve_passages


def test_pkg1_engineer_cannot_retrieve_pkg2_minutes(seeded_db, pkg1_user):
    db_path, _ = seeded_db
    passages, _ = retrieve_passages(
        query="What is the borrow area compensation or 250 MT pile load test for PKG-2?",
        user=pkg1_user,
        top_k=5,
        db_path=db_path,
    )
    doc_titles = [p.doc_title for p in passages]
    packages = [p.package for p in passages]

    assert "MoM 02 - PKG-2 Bridge & Borrow Review" not in doc_titles
    assert all(pkg in ("all", "PKG-1") for pkg in packages)


def test_pkg2_engineer_cannot_retrieve_pkg1_minutes(seeded_db, pkg2_user):
    db_path, _ = seeded_db
    passages, _ = retrieve_passages(
        query="What is the 132kV tower shifting and Rs 42 lakh quarry royalty waiver in PKG-1?",
        user=pkg2_user,
        top_k=5,
        db_path=db_path,
    )
    doc_titles = [p.doc_title for p in passages]
    packages = [p.package for p in passages]

    assert "MoM 01 - PKG-1 Land & Utility Review" not in doc_titles
    assert all(pkg in ("all", "PKG-2") for pkg in packages)


def test_pkg2_engineer_can_see_own_package_minutes(seeded_db, pkg2_user):
    db_path, _ = seeded_db
    passages, _ = retrieve_passages(
        query="What pile load test is required at chainage 28+400?",
        user=pkg2_user,
        top_k=5,
        db_path=db_path,
    )
    assert any(p.doc_title == "MoM 02 - PKG-2 Bridge & Borrow Review" for p in passages)


def test_head_office_sees_both_packages(seeded_db, head_office_user):
    db_path, _ = seeded_db
    p1, _ = retrieve_passages("132kV tower shifting quarry royalty", head_office_user, db_path=db_path)
    p2, _ = retrieve_passages("250 MT kentledge pile load test borrow area", head_office_user, db_path=db_path)

    assert any(p.package == "PKG-1" for p in p1)
    assert any(p.package == "PKG-2" for p in p2)

"""End-to-end API flows on an imported copy of the real data."""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from hub import api


@pytest.fixture(scope="module")
def imported(tmp_path_factory):
    """Own DB: these tests mutate data, so they must not share the read-only import used by test_data."""
    from hub.db import connect
    from hub.ingestion import pipeline
    conn = connect(tmp_path_factory.mktemp("apidb") / "hub.sqlite")
    return conn, pipeline.run_all(conn)


@pytest.fixture(scope="module")
def client(imported):
    conn, _ = imported
    api.set_conn(conn)
    return TestClient(api.app)


def test_dashboard_reflects_real_counts(client):
    d = client.get("/api/stats/dashboard").json()
    assert sum(d["vocabulary_by_status"].values()) >= 1200      # user's 963 cards + verified N5 supplement
    assert d["vocabulary_by_status"].get("verified") == sum(d["vocabulary_by_status"].values())
    # official sample (29) awaits page comparison; generated bank + past papers with key = 2 AI are verified
    assert d["questions_by_status"]["needs_review"] >= 29
    assert d["questions_by_status"]["verified"] + d["questions_by_status"]["needs_review"] == d["exam"]["bank_questions"]
    assert d["exam"]["attempts_submitted"] == 0 and d["exam"]["last"] is None
    assert d["streak_days"] == 0 and d["reviews_today"] == 0


def test_vocabulary_search_filter(client):
    r = client.get("/api/vocabulary", params={"lesson": 1}).json()
    assert r["total"] > 0 and all(i["lesson_number"] == 1 for i in r["items"])
    r = client.get("/api/vocabulary", params={"q": "びょういん"}).json()
    assert any(i["word"] == "病院" for i in r["items"])


def test_vocab_detail_has_provenance(client):
    vid = client.get("/api/vocabulary", params={"q": "病院"}).json()["items"][0]["id"]
    d = client.get(f"/api/vocabulary/{vid}").json()
    assert d["raw"] and d["sources"][0]["source_id"].startswith("SRC_LOCAL_FC_")


def test_srs_session_and_dashboard(client):
    cards = client.get("/api/srs/due", params={"direction": "jp_vi", "new_limit": 5}).json()
    assert len(cards) == 5
    for c in cards:
        r = client.post(f"/api/srs/cards/{c['card_id']}/answer", json={"rating": "good"}).json()
        assert r["status"] == "reviewing" and r["interval_days"] == 1 and r["due_at"]
    assert client.post(f"/api/srs/cards/{cards[0]['card_id']}/answer", json={"rating": "meh"}).status_code == 422
    d = client.get("/api/stats/dashboard").json()
    assert d["reviews_today"] == 5 and d["streak_days"] == 1
    # new-card daily limit is respected
    assert client.get("/api/srs/due", params={"direction": "jp_vi", "new_limit": 5}).json() == []


def test_srs_grammar_and_kanji_cards(client, imported):
    conn, _ = imported
    d = client.get("/api/stats/dashboard").json()
    n_grammar = conn.execute("SELECT COUNT(*) FROM grammar WHERE verification_status!='rejected'").fetchone()[0]
    assert sum(d["cards_by_entity"]["grammar"].values()) == n_grammar
    assert sum(d["cards_by_entity"]["kanji"].values()) == 103
    vocab_new = len(client.get("/api/srs/due", params={"new_limit": 50}).json())

    g = client.get("/api/srs/due", params={"entity": "grammar", "new_limit": 3}).json()
    assert len(g) == 3 and all(c["pattern"] and c["examples"][0]["jp"] for c in g)
    for c in g:
        assert client.post(f"/api/srs/cards/{c['card_id']}/answer", json={"rating": "good"}).json()["status"] == "reviewing"
    assert client.get("/api/srs/due", params={"entity": "grammar", "new_limit": 3}).json() == []
    # grammar's new-card limit is separate from vocabulary's
    assert len(client.get("/api/srs/due", params={"new_limit": 50}).json()) == vocab_new

    k = client.get("/api/srs/due", params={"entity": "kanji", "new_limit": 2}).json()
    assert len(k) == 2 and isinstance(k[0]["onyomi"], list) and k[0]["kanji"] and k[0]["example_words"]
    d2 = client.get("/api/stats/dashboard").json()
    assert d2["cards_by_entity"]["grammar"].get("reviewing") == 3 and d2["cards_by_status"] == d["cards_by_status"]


def test_srs_intensive_mode(client, imported):
    """SRS cấp tốc (ADR-030): 10-min first step, exam date setting, long SM-2 gaps come back after 7 days."""
    conn, _ = imported
    assert client.put("/api/settings", json={"exam_date": "2099-12-06"}).json() == {"daily_goal": 30, "exam_date": "2099-12-06"}
    p = {"entity": "number", "new_limit": 1, "intensive": "true"}
    cid = client.get("/api/srs/due", params=p).json()[0]["card_id"]
    r = client.post(f"/api/srs/cards/{cid}/answer", params={"intensive": "true"}, json={"rating": "good"}).json()
    assert r["interval_days"] < 0.01 and r["status"] == "reviewing"
    # normal SM-2 booked it 8 days out after a 2-answer streak; the ladder says 1 day → due after 1 day, not before
    def seen(days_ago, reps=2):
        conn.execute("UPDATE srs_cards SET reps=?, due_at=?, last_studied=? WHERE card_id=?",
                     (reps, (api.repo.now() + timedelta(days=8)).isoformat(timespec="seconds"),
                      (api.repo.now() - timedelta(days=days_ago)).isoformat(timespec="seconds"), cid))
        conn.commit()
    p["new_limit"] = 0
    due = lambda q: [c["card_id"] for c in client.get("/api/srs/due", params=q).json()]
    seen(1.1)
    assert due(p) == [cid] and due({**p, "intensive": "false"}) == []
    seen(0.5)
    assert due(p) == []
    seen(3, reps=4)                                              # streak 4 → 4-day gap
    assert due(p) == []
    seen(7.5, reps=9)                                            # long streak → at most 7 days
    assert due(p) == [cid]
    assert client.put("/api/settings", json={"exam_date": None}).json()["exam_date"] is None


def test_srs_limits_lesson_range_shuffle_and_cram(client, imported):
    conn, _ = imported
    p = {"direction": "vi_jp"}                           # vi_jp is untouched by the other SRS tests
    assert client.get("/api/srs/due", params={**p, "new_limit": 501}).status_code == 422
    r = client.get("/api/srs/due", params={**p, "new_limit": 400, "lesson_from": 3, "lesson_to": 5}).json()
    assert r and {c["lesson_number"] for c in r} <= {3, 4, 5}
    s = client.get("/api/srs/due", params={**p, "new_limit": 400, "lesson_from": 3, "lesson_to": 5,
                                           "shuffle": True}).json()
    assert sorted(c["card_id"] for c in s) == sorted(c["card_id"] for c in r)

    assert client.get("/api/srs/cram", params=p).json() == []          # nothing studied in vi_jp yet
    ids = [c["card_id"] for c in r[:4]]
    for i in ids[:3]:
        client.post(f"/api/srs/cards/{i}/answer", json={"rating": "good"})
    for _ in range(2):                                                  # ids[0] forgotten twice
        client.post(f"/api/srs/cards/{ids[0]}/answer", json={"rating": "again"})
    client.post(f"/api/srs/cards/{ids[3]}/answer", json={"rating": "again"})
    due_before = dict(conn.execute("SELECT card_id, due_at FROM srs_cards WHERE direction='vi_jp'").fetchall())

    studied = client.get("/api/srs/cram", params={**p, "source": "studied"}).json()
    assert sorted(c["card_id"] for c in studied) == sorted(ids)
    weak = client.get("/api/srs/cram", params={**p, "source": "weak"}).json()
    assert [c["card_id"] for c in weak] == [ids[0], ids[3]]             # most-forgotten first
    assert len(client.get("/api/srs/cram", params={**p, "source": "all", "n": 7}).json()) == 7
    assert len(client.get("/api/srs/cram", params={**p, "source": "all", "lesson_from": 3, "lesson_to": 3}).json()) \
        and all(c["lesson_number"] == 3 for c in client.get(
            "/api/srs/cram", params={**p, "source": "all", "lesson_from": 3, "lesson_to": 3}).json())
    conn.execute("UPDATE review_log SET reviewed_at='2000-01-01' WHERE card_id=?", (ids[0],))  # miss was earlier
    assert client.post(f"/api/srs/cards/{ids[0]}/recalled").json() == {"ok": True}    # cram "Nhớ"
    assert [c["card_id"] for c in client.get("/api/srs/cram", params={**p, "source": "weak"}).json()] == [ids[3]]
    assert due_before == dict(conn.execute("SELECT card_id, due_at FROM srs_cards WHERE direction='vi_jp'").fetchall())
    client.post(f"/api/srs/cards/{ids[0]}/answer", json={"rating": "again"})              # forgotten again -> back
    assert ids[0] in [c["card_id"] for c in client.get("/api/srs/cram", params={**p, "source": "weak"}).json()]
    assert client.post("/api/srs/cards/999999/recalled").status_code == 404


def test_review_approve_reject_edit(client):
    v = client.get("/api/vocabulary", params={"q": "病院"}).json()["items"][0]
    assert v["verification_status"] == "verified" and v["verified_by"] == "ai"

    # a hand edit takes the item away from automation until the user approves it
    r = client.post(f"/api/review/vocabulary/{v['id']}",
                    json={"action": "edit", "note": "thử sửa", "edit": {"reading": "びょうinn"}}).json()
    assert r["verification_status"] == "needs_review" and r["verified_by"] == "pending_user"
    assert any(i["code"] == "reading_not_kana" for i in r["issues"])
    assert client.post(f"/api/review/vocabulary/{v['id']}", json={"action": "approve"}).status_code == 409
    q = client.get("/api/review/queue", params={"entity": "vocabulary"}).json()
    assert q["total"] >= 1 and q["items"][0]["id"] == v["id"]
    r = client.post(f"/api/review/vocabulary/{v['id']}",
                    json={"action": "edit", "edit": {"reading": "びょういん"}}).json()
    r = client.post(f"/api/review/vocabulary/{v['id']}", json={"action": "approve", "note": "ok"}).json()
    assert r["verification_status"] == "verified" and r["verified_by"] == "user"
    assert r["history"][0]["action"] == "approve"
    assert "病院" in r["raw"][0]["content"]

    other = client.get("/api/vocabulary", params={"q": "切手"}).json()["items"][0]
    rej = client.post(f"/api/review/vocabulary/{other['id']}", json={"action": "reject"}).json()
    assert rej["verification_status"] == "rejected" and rej["verified_by"] == "user"


def test_reextract_restores_from_raw(client):
    v = client.get("/api/vocabulary", params={"q": "病院"}).json()["items"][0]
    client.patch(f"/api/vocabulary/{v['id']}", json={"meaning_vi": "SAI"})
    r = client.post(f"/api/review/vocabulary/{v['id']}", json={"action": "reextract"}).json()
    assert r["meaning_vi"] == v["meaning_vi"]


def test_archive_toggle(client):
    v = client.get("/api/vocabulary", params={"lesson": 2}).json()["items"][0]
    assert client.post(f"/api/vocabulary/{v['id']}/archive").json()["archived"] is True
    assert all(i["id"] != v["id"] for i in client.get("/api/vocabulary", params={"lesson": 2, "limit": 1000}).json()["items"])
    assert client.post(f"/api/vocabulary/{v['id']}/archive").json()["archived"] is False


def test_question_review_detail(client):
    q = client.get("/api/questions/Q_N5S_L4_1").json()
    assert q["audio_asset_id"] == "AUD_N5S_001" and q["extra_json"]["options_audio_only"] is True
    assert q["page_asset_id"] and q["raw"][0]["extraction_method"] == "ai_vision_transcription"


def test_assets_and_audio_range(client):
    assert client.get("/api/assets/IMG_N5_MONDAI_P002").headers["content-type"] == "image/png"
    r = client.get("/api/assets/AUD_N5S_001", headers={"Range": "bytes=0-1023"})
    assert r.status_code == 206 and len(r.content) == 1024
    assert client.get("/api/assets/NOPE").status_code == 404


def test_sources(client):
    s = client.get("/api/sources").json()
    assert any(x["source_id"] == "SRC_NBLM_010" for x in s)
    assert client.post("/api/sources", json={"url": "ftp://x", "name": "x"}).status_code == 422
    r = client.post("/api/sources", json={"url": "https://example.org/n5", "name": "Ví dụ"})
    assert r.status_code == 201 and r.json()["processing_status"] == "registered"
    assert client.post("/api/sources", json={"url": "https://example.org/n5", "name": "dup"}).status_code == 409
    d = client.get("/api/sources/SRC_LOCAL_FC_BAI01").json()
    assert d["raw_count"] == 45 and d["vocabulary_count"] > 0


def test_reimport_keeps_user_decisions(client, imported):
    conn, _ = imported
    from hub.ingestion import pipeline
    vid = client.get("/api/vocabulary", params={"q": "放送"}).json()["items"][0]["id"]   # has AI issue
    client.post(f"/api/review/vocabulary/{vid}", json={"action": "approve", "force": True})
    client.post("/api/review/question/Q_N5S_V01", json={"action": "approve"})
    pipeline.run_all(conn)
    v = client.get(f"/api/vocabulary/{vid}").json()
    q = client.get("/api/questions/Q_N5S_V01").json()
    assert v["verification_status"] == "verified" and not [i for i in v["issues"] if not i["resolved"]]
    assert q["verification_status"] == "verified" and not [i for i in q["issues"] if not i["resolved"]]
    # SRS progress survives re-import
    assert client.get("/api/stats/dashboard").json()["reviews_today"] >= 5


def test_online_check_with_stub(imported):
    conn, _ = imported
    from hub.ingestion import pipeline
    seen = []

    def stub(url):
        seen.append(url)
        return ("requires_auth", "login") if "notebook.google.com/notebook" in url else ("accessible", "HTTP 200")
    res = pipeline.check_online(conn, checker=stub)
    by = {r["source_id"]: r["access_status"] for r in res}
    assert by["SRC_NBLM_001"] == "manual_export"            # loads, but content needs an export
    assert by["SRC_NOTEBOOK_001"] == "requires_auth"
    assert by["SRC_EXAM_001"] == "accessible" and by["SRC_LESSON_002"] == "accessible"
    assert any(u.endswith("/export?format=txt") for u in seen)   # Google Doc checked via its text export


def test_kaiwa_list_and_detail(client):
    items = client.get("/api/kaiwa").json()
    assert len(items) >= 18 and all(i["verification_status"] == "verified" for i in items)
    shop = client.get("/api/kaiwa", params={"topic": "shopping"}).json()
    assert shop and all(i["topic"] == "shopping" for i in shop)
    d = client.get(f"/api/kaiwa/{shop[0]['id']}").json()
    assert len(d["lines"]) == shop[0]["line_count"] >= 4
    assert all(ln["jp"] and ln["hiragana"] and ln["vi"] for ln in d["lines"])
    assert d["vocab"] and d["grammar"] and d["grammar"][0]["pattern"]
    assert client.get("/api/kaiwa/KAI_000").status_code == 404


def test_backup_and_restore_roundtrip(client, imported):
    conn, _ = imported
    client.put("/api/settings", json={"daily_goal": 33})
    r = client.get("/api/backup")
    assert r.status_code == 200 and r.content.startswith(b"SQLite format 3\x00")
    client.put("/api/settings", json={"daily_goal": 77})
    res = client.post("/api/restore", content=r.content)
    assert res.status_code == 200, res.text
    assert res.json()["pre_restore_backup"].startswith("pre-restore-")
    assert client.get("/api/settings").json()["daily_goal"] == 33
    assert client.get("/api/kaiwa").status_code == 200                 # schema intact after restore


def test_restore_rejects_garbage(client):
    assert client.post("/api/restore", content=b"not a database").status_code == 400
    assert client.post("/api/restore", content=b"SQLite format 3\x00" + b"\x00" * 200).status_code == 400
    assert client.get("/api/settings").status_code == 200


def test_study_plan_roundtrip_and_tick(client):    # ADR-035
    plan = {"title": "Kế hoạch", "days": [
        {"date": "2026-12-03", "title": "Ngày 1", "tasks": [
            {"id": "d1-a", "text": "Nghe đề 2025-07", "minutes": 60, "link": "#/listening"},
            {"id": "d1-b", "text": "Ngữ pháp", "link": "#/grammar"}]}],
        "tips": [{"title": "Mẹo", "items": ["x"]}]}
    r = client.put("/api/plan", json=plan).json()
    assert r["days"][0]["tasks"][0]["done"] is False and r["tips"][0]["items"] == ["x"]
    r = client.patch("/api/plan/tasks/d1-b", json={"done": True}).json()
    assert [t["done"] for t in r["days"][0]["tasks"]] == [False, True]
    assert client.get("/api/plan").json()["days"][0]["tasks"][1]["done"] is True
    assert client.patch("/api/plan/tasks/nope", json={"done": True}).status_code == 404
    bad_link = {**plan, "days": [{**plan["days"][0], "tasks": [{"id": "x", "text": "t", "link": "https://evil"}]}]}
    assert client.put("/api/plan", json=bad_link).status_code == 422
    dup = {**plan, "days": [{**plan["days"][0], "tasks": [{"id": "x", "text": "t"}, {"id": "x", "text": "u"}]}]}
    assert client.put("/api/plan", json=dup).status_code == 422

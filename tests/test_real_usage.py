"""Gerçek kullanımda çıkan sorunların testleri (durum düğmeleri, öğrenim düzeyi, sertifika, kaynaklar,
ayrıştırma, sonuç uyarıları, Kariyer Kapısı aktarımı)."""

from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from backend import auth, clock, main
from backend.database import Base, SessionLocal, engine
from backend.matching import build_matches, invalidate_cache
from backend.models import Job, UserJobState


@pytest.fixture()
def db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    invalidate_cache()
    with SessionLocal() as session:
        yield session
    invalidate_cache()


@pytest.fixture()
def client(db, monkeypatch):
    monkeypatch.setenv("CAREERPILOT_PASSWORD", "dogru-sifre-123")
    monkeypatch.setenv("CAREERPILOT_SESSION_SECRET", "x" * 40)
    auth.login_limiter.reset()
    with TestClient(main.app) as test_client:
        assert test_client.post("/auth/login", json={"password": "dogru-sifre-123"}).status_code == 200
        yield test_client
    auth.login_limiter.reset()


def _job(db, **values) -> Job:
    now = clock.now()
    defaults = dict(
        title="Sözleşmeli Bilişim Personeli Alımı", organization="Örnek Kurumu Başkanlığı", sector="public",
        source_name="SBB Kamu İlanları", source_url="https://kamuilan.sbb.gov.tr/ilan/1", description="",
        application_deadline=clock.today() + timedelta(days=10), is_employment=True, created_at=now, updated_at=now,
    )
    job = Job(**{**defaults, **values})
    db.add(job)
    db.commit()
    return job


def _flags(client, job_id):
    detail = client.get(f"/jobs/{job_id}/detail").json()
    assert "saved" in detail, detail
    return detail["saved"], detail["applied"], detail["hidden"]


# ---------------------------------------------------------------------------
# Madde 1 — Kaydet / Başvurdum / İlgilenmiyorum birbirinden bağımsız
# ---------------------------------------------------------------------------

def test_saved_and_applied_are_independent_through_the_acceptance_sequence(client, db):
    job_id = _job(db).id
    patch = lambda **body: client.patch(f"/jobs/{job_id}/tracking", json=body).json()

    patch(saved=True)
    assert _flags(client, job_id) == (True, False, False)
    patch(applied=True)
    assert _flags(client, job_id) == (True, True, False)  # Başvurdum, Kaydet'i kaldırmadı
    patch(saved=False)
    assert _flags(client, job_id) == (False, True, False)  # Kaydet'i kapatmak başvuruyu silmedi
    patch(applied=False)
    assert _flags(client, job_id) == (False, False, False)
    patch(applied=True)
    patch(saved=True)
    assert _flags(client, job_id) == (True, True, False)

    listed = [item for item in client.get("/matches").json()["jobs"] if item["parent_job_id"] == job_id]
    assert listed and all(item["saved"] and item["applied"] and not item["hidden"] for item in listed)


def test_repeated_identical_requests_do_not_flip_the_state(client, db):
    job_id = _job(db).id
    for _ in range(5):  # art arda hızlı tıklama: istek istenen son değeri taşır
        assert client.patch(f"/jobs/{job_id}/tracking", json={"applied": True}).json()["applied"] is True
    for _ in range(3):
        assert client.patch(f"/jobs/{job_id}/tracking", json={"saved": True}).json()["saved"] is True
    assert _flags(client, job_id) == (True, True, False)


def test_notes_and_mute_updates_leave_the_flags_alone(client, db):
    job_id = _job(db).id
    client.patch(f"/jobs/{job_id}/tracking", json={"saved": True, "applied": True})
    body = client.patch(f"/jobs/{job_id}/tracking", json={"notes": "belgeler hazır", "muted": True}).json()
    assert (body["saved"], body["applied"], body["notes"], body["muted"]) == (True, True, "belgeler hazır", True)


def test_hidden_and_saved_exclude_each_other_but_an_application_is_never_dropped(client, db):
    job_id = _job(db).id
    patch = lambda **body: client.patch(f"/jobs/{job_id}/tracking", json=body).json()
    patch(saved=True, applied=True)
    body = patch(hidden=True)
    assert (body["saved"], body["applied"], body["hidden"]) == (False, True, True)
    assert body["tracking"] == "applied"  # sonuç ve sınav uyarıları sürer
    body = patch(saved=True)
    assert (body["saved"], body["applied"], body["hidden"]) == (True, True, False)


def test_stage_belongs_to_the_application(client, db):
    job_id = _job(db).id
    patch = lambda **body: client.patch(f"/jobs/{job_id}/tracking", json=body).json()
    assert patch(stage="awaiting")["applied"] is True
    assert patch(saved=True)["stage"] == "awaiting"
    assert patch(applied=False)["stage"] == ""


def test_flags_survive_a_new_session_and_a_scan_update(client, db):
    job = _job(db)
    client.patch(f"/jobs/{job.id}/tracking", json={"saved": True, "applied": True})
    with SessionLocal() as other:  # uygulamayı kapatıp açmak: yeni oturum, aynı veritabanı
        state = other.get(UserJobState, job.id)
        assert state.saved and state.applied and not state.hidden
        # Tarama ilanın kaynak alanlarını günceller; kullanıcı tablosuna dokunmaz.
        scanned = other.get(Job, job.id)
        scanned.description, scanned.updated_at = "Yeni taramada gelen metin", clock.now()
        other.commit()
    invalidate_cache()
    assert _flags(client, job.id) == (True, True, False)


def test_old_single_value_states_are_converted_without_loss(tmp_path):
    from backend.migrate import migrate

    old = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    Base.metadata.create_all(bind=old)
    with old.begin() as connection:
        for column in ("saved", "applied", "hidden", "stage", "saved_at", "applied_at"):
            connection.execute(text(f"ALTER TABLE user_job_state DROP COLUMN {column}"))
        for job_id, value in enumerate(("saved", "applied", "awaiting", "won", "lost", "hidden", ""), start=1):
            connection.execute(text(
                "INSERT INTO user_job_state (job_id, tracking, notes, muted, updated_at) VALUES (:id, :value, :note, 0, :now)"
            ), {"id": job_id, "value": value, "note": f"not {job_id}", "now": datetime(2026, 11, 1)})
    migrate(old)
    with old.connect() as connection:
        rows = {row.job_id: row for row in connection.execute(text("SELECT * FROM user_job_state"))}
    assert [(bool(r.saved), bool(r.applied), bool(r.hidden), r.stage) for r in (rows[i] for i in range(1, 8))] == [
        (True, False, False, ""), (False, True, False, ""), (False, True, False, "awaiting"), (False, True, False, "won"),
        (False, True, False, "lost"), (False, False, True, ""), (False, False, False, ""),
    ]
    assert [rows[i].notes for i in range(1, 8)] == [f"not {i}" for i in range(1, 8)]
    assert migrate(old)["changed"] is False  # ikinci çalıştırma hiçbir şeyi değiştirmez

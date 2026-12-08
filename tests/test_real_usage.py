"""Gerçek kullanımda çıkan sorunların testleri (durum düğmeleri, öğrenim düzeyi, sertifika, kaynaklar,
ayrıştırma, sonuç uyarıları, Kariyer Kapısı aktarımı)."""

from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text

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
        for column in ("saved", "applied", "hidden", "stage", "saved_at", "applied_at", "viewed", "viewed_at"):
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


# ---------------------------------------------------------------------------
# Madde 2 — Öğrenim düzeyi (yüksek lisans / doktora şartı)
# ---------------------------------------------------------------------------

from backend.eligibility import build_candidate_profile, classify_public_job, graduate_requirement, normalize_text  # noqa: E402

BACHELOR = build_candidate_profile({"degree": "Lisans", "department": "Bilgisayar Mühendisliği", "kpss_scores": {"P3": 85}})
MASTER = build_candidate_profile({"degree": "Yüksek Lisans", "department": "Bilgisayar Mühendisliği", "kpss_scores": {"P3": 85}})
FILL = "Başvurular elektronik ortamda alınacaktır. Sınav tarihi ayrıca duyurulacaktır. " * 4


def _education(result):
    return next(item for item in result["requirements"] if item["name"] == "Eğitim")


def _graduate(text):
    return graduate_requirement([(text, normalize_text(text))])[0]


@pytest.mark.parametrize("text, level", [
    ("Bilgisayar Mühendisliği lisans mezunu olup aynı alanda tezli yüksek lisans yapmış olmak.", 4),
    ("Alanında yüksek lisans veya doktora yapıyor olmak.", 4),
    ("Fen Fakültelerinin herhangi bir bölümünden lisans ve yüksek lisans mezunu olmak.", 4),
    ("İlgili alanda doktora eğitimini tamamlamış olmak.", 5),
    ("Bilgisayar Mühendisliği alanında lisansüstü eğitim yapıyor olmak.", 4),
    ("En az tezli yüksek lisans derecesine sahip olmak.", 4),
    # zorunlu olmayanlar
    ("Yüksek lisans yapmış olmak tercih sebebidir.", None),
    ("Yüksek lisans mezunlarına ek puan verilir.", None),
    ("Alanında yüksek lisans yapmış olmak avantajdır.", None),
    ("Lisans veya yüksek lisans mezunu olmak.", None),
    ("En az lisans düzeyinde mezun olmak.", None),
    ("Lisans ve lisansüstü diploma fotokopileri.", None),
    ("İstenilen tecrübelerin lisans öğreniminden sonra olması gerekir.", None),
])
def test_graduate_requirement_is_read_only_when_mandatory(text, level):
    assert _graduate(text) == level


def test_bachelor_is_not_eligible_when_a_master_degree_is_required_and_the_sentence_is_quoted():
    job = {
        "title": "1 ÖĞRETİM GÖREVLİSİ ALACAK — Öğr. Gör.", "position": "Öğr. Gör.", "position_specific": True,
        "education_requirement": "Bilgi İşlem",
        "row_conditions": "Bilgisayar Mühendisliği lisans mezunu olup aynı bölümde yüksek lisans yapmış olmak.",
        "description": "Bilgi İşlem\nBilgisayar Mühendisliği lisans mezunu olup aynı bölümde yüksek lisans yapmış olmak.",
    }
    result = classify_public_job(job, BACHELOR)
    assert result["category"] == "UYGUN DEĞİL"
    assert _education(result)["status"] == "not_met"
    assert "yüksek lisans yapmış olmak" in _education(result)["detail"]
    assert classify_public_job(job, MASTER)["category"] != "UYGUN DEĞİL"


def test_requirement_applies_to_every_listing_kind_not_only_lecturers():
    job = {
        "title": "Uzman Yardımcısı Alımı", "position": "Uzman Yardımcısı",
        "description": FILL + "Adayların bilgisayar mühendisliği lisans mezunu olması gerekir. Adayların alanında yüksek lisans yapmış olması zorunludur. "
                              "KPSS P3 puan türünden en az 70 puan almış olmak.",
    }
    assert classify_public_job(job, BACHELOR)["category"] == "UYGUN DEĞİL"


def test_preferred_master_degree_does_not_reject_and_preference_sections_are_recognised():
    inline = {
        "title": "Uzman Alımı", "position": "Uzman",
        "description": FILL + "Bilgisayar mühendisliği bölümünden lisans mezunu olmak. Yüksek lisans yapmış olmak tercih sebebidir. KPSS P3 puan türünden en az 70 puan almış olmak.",
    }
    assert _education(classify_public_job(inline, BACHELOR))["status"] == "met"
    section = {
        "title": "Uzman Personel Alımı", "position": "Uzman",
        "description": FILL + "2.1 Aranan Özel Şartlar\na) Bilgisayar mühendisliği bölümünden lisans mezunu olmak,\n"
                              "2.2 Uzman Personel Adayları İçin Tercih Nedenleri\na) Ajansın faaliyet alanlarında deneyim sahibi olmak,\n"
                              "b) İlgili alanda yüksek lisans veya doktora derecesine sahip olmak,\n3 SINAV\nSınav sözlü yapılacaktır.",
    }
    assert _education(classify_public_job(section, BACHELOR))["status"] == "met"


def test_each_position_of_a_multi_position_listing_is_judged_on_its_own_row():
    from backend.matching import decompose_job_positions
    from backend.models import DocumentPosition, JobDocument
    import json as _json

    job = Job(id=7, title="2 SÖZLEŞMELİ PERSONEL ALACAK", organization="Örnek Üniversitesi", description="", source_name="SBB")
    document = JobDocument(id=70, job_id=7, title="İlan", document_url="https://ornek.edu.tr/ilan.pdf", shared_requirements="", extracted_text="")
    rows = [
        DocumentPosition(document_id=70, row_index=1, position_title="Programcı", education_requirement="Bilgisayar Mühendisliği", requirements_text="Bilgisayar Mühendisliği",
                         quota="1", kpss_score_type="", city="", qualification_codes="", written_exam_invite_text="",
                         raw_cells=_json.dumps({"0": "Programcı", "1": "Bilgisayar Mühendisliği", "2": "Bilgisayar Mühendisliği bölümünden lisans mezunu olmak."})),
        DocumentPosition(document_id=70, row_index=2, position_title="Uzman", education_requirement="Bilgisayar Mühendisliği", requirements_text="Bilgisayar Mühendisliği",
                         quota="1", kpss_score_type="", city="", qualification_codes="", written_exam_invite_text="",
                         raw_cells=_json.dumps({"0": "Uzman", "1": "Bilgisayar Mühendisliği", "2": "Bilgisayar Mühendisliği lisans mezunu olup alanında tezli yüksek lisans yapmış olmak."})),
    ]
    positions = decompose_job_positions(job, [document], {70: rows})
    statuses = {item["position"]: _education(classify_public_job(item, BACHELOR))["status"] for item in positions}
    assert statuses == {"Programcı": "met", "Uzman": "not_met"}


def test_unclear_level_is_never_shown_as_eligible():
    job = {"title": "5 ÖĞRETİM ELEMANI ALACAK", "position": "Öğretim Görevlisi", "description": ""}
    # Metni hiç okunmamış ilan: ne "uygun" ne "doğrulanmalı"; değerlendirme tamamlanmamıştır.
    assert classify_public_job(job, BACHELOR)["category"] == "DEĞERLENDİRİLEMEDİ"
    mixed = {
        "title": "9 ADET ÖĞRETİM ELEMANI ALACAK", "position": "9 ADET ÖĞRETİM ELEMANI ALACAK",
        "description": FILL + "Bilgisayar Mühendisliği bölümü lisans mezunu olmak. Elektronik alanında tezli yüksek lisans veya doktora yapıyor olmak.",
    }
    result = classify_public_job(mixed, BACHELOR)
    assert result["category"] == "POTANSİYEL OLARAK UYGUN" and "kadro" in _education(result)["detail"]


def test_rank_rule_in_the_listing_binds_only_that_rank():
    rule = "Öğretim görevlisi kadrosuna başvuracak adaylarda en az tezli yüksek lisans derecesine sahip olmak şartı aranır."
    lecturer = {"title": "3 ÖĞRETİM ELEMANI ALACAK — Öğretim Görevlisi", "position": "Öğretim Görevlisi", "description": FILL + rule + " Bilgisayar mühendisliği lisans mezunu olmak."}
    assert classify_public_job(lecturer, BACHELOR)["category"] == "UYGUN DEĞİL"
    text = rule
    assert graduate_requirement([(text, normalize_text(text))], "arastirma gorevlisi")[0] is None


# ---------------------------------------------------------------------------
# Madde 3 — Zorunlu sertifika / meslek belgesi şartı
# ---------------------------------------------------------------------------

# Kullanıcının ilandan aktardığı cümle (madde işaretleri resmî ilandaki gibi ayrı satırlarda).
FROGMAN = (
    "(6) Kurbağa adam mesleki niteliği için; Tablo-2 ve Tablo-3'de belirtilen lisans veya ön lisans bölümlerinden mezun "
    "olanlardan belirlenen temel esaslara (KPSS taban puanını almış olmak) ilave olarak;\n"
    "(a) Birinci Sınıf Dalgıç Belgesi,\n(b) TSSF(CMAS) 3 Yıldız Dalıcı Belgesi,\n"
    "(c) En az 200 saat kayıtlı ve onaylı dalış kaydı (Okul/Liman Başkanlığı onaylı) belgelerine sahip olmaları ve bu belgeleri "
    "Personel Temin Sistemi üzerinden başvuru esnasında yüklemeleri gerekmektedir."
)


def _profile(**extra):
    return build_candidate_profile({"degree": "Lisans", "department": "Bilgisayar Mühendisliği", "kpss_scores": {"P3": 85}, **extra})


def _certificate(result):
    return next((item for item in result["requirements"] if item["name"] == "Sertifika" and item["status"] != "not_required"), None)


def _frogman_job(**extra):
    return {"title": "Devlet Memuru Alımı — Kurbağa Adam", "position": "Kurbağa Adam", "description": FILL + FROGMAN, **extra}


def test_frogman_listing_is_not_eligible_without_certificates_and_names_each_missing_document():
    result = classify_public_job(_frogman_job(), _profile(certificate_state="none"))
    certificate = _certificate(result)
    assert result["category"] == "UYGUN DEĞİL" and certificate["status"] == "not_met"
    for wanted in ("(a) Birinci Sınıf Dalgıç Belgesi", "(b) TSSF(CMAS) 3 Yıldız Dalıcı Belgesi", "(c) En az 200 saat kayıtlı ve onaylı dalış kaydı"):
        assert wanted in certificate["detail"]
    assert "Dalgıç Belgesi" in certificate["evidence"]


def test_frogman_listing_needs_verification_when_the_profile_says_nothing_about_certificates():
    result = classify_public_job(_frogman_job(), _profile())
    assert result["category"] == "POTANSİYEL OLARAK UYGUN"
    assert _certificate(result)["status"] == "unknown" and "Dalgıç Belgesi" in _certificate(result)["detail"]


def test_frogman_conditions_are_judged_separately():
    result = classify_public_job(_frogman_job(), _profile(certificate_state="none"))
    names = {item["name"]: item["status"] for item in result["requirements"]}
    assert names["Sertifika"] == "not_met"
    assert "Eğitim" in names and names["Eğitim"] != "met"  # bölüm tabloda: sertifika şartıyla karışmaz, ayrıca doğrulanır
    assert "KPSS" in names  # taban puan ayrı bir şart olarak görünür


def test_owned_certificates_are_matched_by_name():
    owned = _profile(certificates="Birinci Sınıf Dalgıç Belgesi, TSSF(CMAS) 3 Yıldız Dalıcı Belgesi, En az 200 saat kayıtlı ve onaylı dalış kaydı")
    assert _certificate(classify_public_job(_frogman_job(), owned))["status"] == "met"
    partial = _profile(certificates="Birinci Sınıf Dalgıç Belgesi")
    certificate = _certificate(classify_public_job(_frogman_job(), partial))
    assert certificate["status"] == "unknown" and "(b) TSSF" in certificate["detail"] and "(a) Birinci" not in certificate["detail"]


def test_certificate_of_another_qualification_does_not_bind_this_position_or_the_whole_listing():
    other_row = _frogman_job(title="Devlet Memuru Alımı — Büro Memuru", position="Büro Memuru", position_specific=True,
                             education_requirement="Herhangi bir lisans programından mezun olmak.")
    assert _certificate(classify_public_job(other_row, _profile(certificate_state="none"))) is None
    whole = {"title": "Devlet Memuru Alım İlanı", "position": "Devlet Memuru Alım İlanı", "description": FILL + FROGMAN}
    certificate = _certificate(classify_public_job(whole, _profile(certificate_state="none")))
    assert certificate["status"] == "unknown" and "Yalnızca" in certificate["detail"]


def test_preferred_certificates_and_ordinary_documents_are_not_mandatory_certificates():
    for sentence in (
        "Ağ güvenliği sertifikasına sahip olmak tercih sebebidir.",
        "Proje yönetimi sertifikası olanlara ek puan verilir.",
        "Mezuniyet belgesine sahip olmak.",
        "KPSS sonuç belgesine sahip olmak.",
        "Adayların öğrenim belgesi ile kimlik belgesini ibraz etmeleri zorunludur.",
    ):
        job = {"title": "Memur Alımı", "position": "Memur", "description": FILL + "Herhangi bir lisans programından mezun olmak. " + sentence}
        assert _certificate(classify_public_job(job, _profile(certificate_state="none"))) is None, sentence


def test_other_certificate_kinds_driver_licence_language_and_computer():
    base = FILL + "Herhangi bir lisans programından mezun olmak. "
    security = {"title": "Koruma ve Güvenlik Görevlisi Alımı", "position": "Koruma ve Güvenlik Görevlisi",
                "description": base + "Özel güvenlik görevlisi kimlik kartına sahip olmak."}
    assert _certificate(classify_public_job(security, _profile(certificate_state="none")))["status"] == "not_met"
    assert _certificate(classify_public_job(security, _profile()))["status"] == "unknown"
    assert _certificate(classify_public_job(security, _profile(certificates="Özel güvenlik görevlisi kimlik kartı")))["status"] == "met"

    driver = {"title": "Şoför Alımı", "position": "Şoför", "description": base + "B sınıfı sürücü belgesine sahip olmak zorunludur."}
    licence = lambda value: next(i for i in classify_public_job(driver, _profile(driver_license=value, certificate_state="none"))["requirements"] if i["name"] == "Sürücü belgesi")
    assert (licence(False)["status"], licence(True)["status"], licence(None)["status"]) == ("not_met", "met", "unknown")
    assert _certificate(classify_public_job(driver, _profile(certificate_state="none"))) is None  # ehliyet ayrı şart

    language = {"title": "Uzman Alımı", "position": "Uzman", "description": base + "YDS'den en az 70 puan almış olmak."}
    yds = lambda score: next(i for i in classify_public_job(language, _profile(yds_score=score))["requirements"] if i["name"] == "YDS")
    assert (yds(60)["status"], yds(80)["status"], yds(None)["status"]) == ("not_met", "met", "unknown")

    computer = {"title": "Büro Personeli Alımı", "position": "Büro Personeli",
                "description": base + "MEB onaylı bilgisayar işletmeni sertifikasına sahip olmak veya okulda bilgisayar dersi görmüş olmak."}
    result = classify_public_job(computer, _profile(certificate_state="none"))
    assert any(item["name"] == "Bilgisayar belgesi" and item["status"] == "met" for item in result["requirements"])
    assert _certificate(result) is None


def test_certificate_state_is_saved_with_the_profile(client):
    profile = client.get("/profile").json()
    assert profile["certificate_state"] == ""
    saved = client.put("/profile", json={**profile, "certificate_state": "none"}).json()
    assert saved["certificate_state"] == "none"
    assert client.put("/profile", json={**profile, "certificate_state": "bilinmiyor"}).status_code == 422


# ---------------------------------------------------------------------------
# Madde 4 — Aynı ilanın bütün kaynakları
# ---------------------------------------------------------------------------

def _source_job(db, source, organization, title, deadline=date(2026, 11, 30), start=date(2026, 11, 23), **extra):
    return _job(db, source_name=source, organization=organization, title=title, application_deadline=deadline,
                application_start=start, source_url=f"https://ornek.gov.tr/{source[:3]}/{abs(hash(title)) % 10_000}",
                description=extra.pop("description", "Herhangi bir lisans programından mezun olmak. " * 8), **extra)


def _groups(db):
    invalidate_cache()
    groups = {}
    for item in build_matches(db, full=False)["jobs"]:
        groups.setdefault(item["parent_job_id"], item)
    return list(groups.values())


def test_afad_listing_shows_every_source_and_keeps_two_positions_apart(db):
    AFAD = "AFET VE ACİL DURUM YÖNETİMİ BAŞKANLIĞI"
    _source_job(db, "Kariyer Kapısı", f"{AFAD} (AFAD)", f"{AFAD} (AFAD) - Afet ve Acil Durum Yönetimi Denetçi Yardımcısı Giriş Sınavı İlanı (2026) - Bilgisayar Mühendisliği Grubu", description="Denetçi yardımcısı. " * 80)
    _source_job(db, "Kariyer Kapısı", f"{AFAD} (AFAD)", f"{AFAD} (AFAD) - Afet ve Acil Durum Yönetimi Uzman Yardımcısı Giriş Sınavı İlanı (2026)", description="Uzman yardımcısı. " * 70)
    _source_job(db, "SBB Kamu İlanları", AFAD, "13 AFET VE ACİL DURUM YÖNETİMİ UZMAN YARDIMCISI ALACAK")
    _source_job(db, "SBB Kamu İlanları", AFAD, "7 AFET VE ACİL DURUM YÖNETİMİ DENETÇİ YARDIMCISI ALACAK")
    _source_job(db, "İlan.gov.tr", f"T.C. İÇİŞLERİ BAKANLIĞI {AFAD}", "Afet ve Acil Durum Yönetimi Başkanlığı Denetçi Yardımcısı Giriş Sınavı İlanı", deadline=None, start=None)
    iskur_title = "AFAD Afet ve Acil Durum Yönetimi Uzman Yardımcısı Sınav İlanı"
    _source_job(db, "İŞKUR Kamu Memur Alım İlanları", iskur_title, iskur_title, start=None)

    groups = _groups(db)
    assert len(groups) == 2  # iki ayrı ilan; altı kaynak kaydı

    def titles(group):
        return " | ".join(db.get(Job, source["job_id"]).title for source in group["sources"]).upper()

    denetci = next(group for group in groups if "DENETÇİ" in titles(group))
    uzman = next(group for group in groups if "UZMAN" in titles(group))
    assert "UZMAN" not in titles(denetci) and "DENETÇİ" not in titles(uzman)  # pozisyonlar karışmadı
    assert sorted(s["source_name"] for s in denetci["sources"]) == ["Kariyer Kapısı", "SBB Kamu İlanları", "İlan.gov.tr"]
    assert sorted(s["source_name"] for s in uzman["sources"]) == ["Kariyer Kapısı", "SBB Kamu İlanları", "İŞKUR Kamu Memur Alım İlanları"]
    for group in (denetci, uzman):  # başvuru kaynağı en başta ve her kaynağın bağlantısı var
        assert group["sources"][0]["source_name"] == "Kariyer Kapısı" and group["sources"][0]["application"] is True
        assert all(source["source_url"] for source in group["sources"])


def test_primary_source_is_listed_too_and_single_source_listing_has_one_entry(db):
    job = _source_job(db, "Kariyer Kapısı", "NÜKLEER DÜZENLEME KURUMU BAŞKANLIĞI", "NÜKLEER DÜZENLEME KURUMU BAŞKANLIĞI - SÖZLEŞMELİ BİLİŞİM PERSONELİ GİRİŞ SINAVI İLANI", description="Bilişim personeli. " * 60)
    _source_job(db, "SBB Kamu İlanları", "NÜKLEER DÜZENLEME KURUMU", "8 SÖZLEŞMELİ BİLİŞİM PERSONELİ ALACAK")
    _source_job(db, "İlan.gov.tr", "BAŞKA BİR KURUM", "Tek kaynaklı memur alım ilanı", deadline=date(2026, 12, 20))
    groups = {g["parent_job_id"]: g for g in _groups(db)}
    nuclear = groups[job.id]
    assert [(s["source_name"], s["primary"]) for s in nuclear["sources"]] == [("Kariyer Kapısı", True), ("SBB Kamu İlanları", False)]
    single = next(g for g in groups.values() if g["organization"] == "BAŞKA BİR KURUM")
    assert len(single["sources"]) == 1 and single["sources"][0]["primary"] is True


def test_similar_listings_of_different_organizations_are_not_merged(db):
    _source_job(db, "Kariyer Kapısı", "ANKARA ÜNİVERSİTESİ REKTÖRLÜĞÜ", "ANKARA ÜNİVERSİTESİ - Sözleşmeli Bilişim Personeli Alımı")
    _source_job(db, "SBB Kamu İlanları", "HACETTEPE ÜNİVERSİTESİ REKTÖRLÜĞÜ", "5 SÖZLEŞMELİ BİLİŞİM PERSONELİ ALACAK", deadline=date(2026, 12, 1), start=date(2026, 11, 20))
    assert all(len(group["sources"]) == 1 for group in _groups(db))


# ---------------------------------------------------------------------------
# Madde 7 — Kariyer Kapısı başvuru aktarımı
# ---------------------------------------------------------------------------

from backend import kk_account  # noqa: E402
from backend.models import AccountApplication, UserVerification  # noqa: E402

# Kullanıcının kendi hesabından aktardığı üç gerçek kayıt (Kurum Bilgisi | Durum | Değerlendirme Sonuçları).
EXAMPLE_A = ("TÜRKİYE ŞEKER FABRİKALARI A.Ş. GENEL MÜDÜRLÜĞÜ / PERSONEL DAİRE BAŞKANLIĞI – TÜRKİYE ŞEKER FABRİKALARI A.Ş. GENEL MÜDÜRLÜĞÜ "
             "TAŞRA TEŞKİLATINDA İSTİHDAM EDİLMEK ÜZERE SÖZLEŞMELİ MÜHENDİS VE TEKNİKER GİRİŞ SINAV İLANI – BİLGİSAYAR MÜHENDİSİ | "
             "Aday KPSS Puan Sıralamasına Giremedi | Değerlendirme Aşaması Yoktur")
EXAMPLE_B = ("AFET VE ACİL DURUM YÖNETİMİ BAŞKANLIĞI (AFAD) / YÖNETİM HİZMETLERİ GENEL MÜDÜRLÜĞÜ – Afet ve Acil Durum Yönetimi Denetçi Yardımcısı "
             "Giriş Sınavı İlanı (2026) – Bilgisayar Mühendisliği, Yazılım Mühendisliği, Endüstri Mühendisliği, Matematik Mühendisliği Grubu | "
             "Başvuru Bekliyor – Başvuru tamamlanmıştır. Kurum yetkililerinin başvuruyu incelemesi ve başvuruya ilişkin işlem yapması beklenmektedir.")
EXAMPLE_C = ("NÜKLEER DÜZENLEME KURUMU BAŞKANLIĞI / İNSAN KAYNAKLARI GRUP BAŞKANLIĞI – SÖZLEŞMELİ BİLİŞİM PERSONELİ GİRİŞ SINAVI İLANI – "
             "YAZILIM UZMANI (Tam Zamanlı, Aylık Brüt Sözleşme Ücret Tavanının 2 Katına Kadar) | "
             "Başvuru Bekliyor – Başvuru tamamlanmıştır. Kurum yetkililerinin başvuruyu incelemesi beklenmektedir.")
EXAMPLES = "\n".join((EXAMPLE_A, EXAMPLE_B, EXAMPLE_C))


def test_the_three_real_account_rows_are_parsed_field_by_field():
    seker, afad, nuclear = kk_account.parse_pasted("applications", EXAMPLES)
    assert seker["organization"] == "TÜRKİYE ŞEKER FABRİKALARI A.Ş. GENEL MÜDÜRLÜĞÜ" and seker["unit"] == "PERSONEL DAİRE BAŞKANLIĞI"
    assert seker["title"].endswith("SÖZLEŞMELİ MÜHENDİS VE TEKNİKER GİRİŞ SINAV İLANI") and seker["position"] == "BİLGİSAYAR MÜHENDİSİ"
    assert (seker["status"], seker["status_detail"], seker["result"]) == ("Aday KPSS Puan Sıralamasına Giremedi", "", "Değerlendirme Aşaması Yoktur")

    assert afad["organization"] == "AFET VE ACİL DURUM YÖNETİMİ BAŞKANLIĞI (AFAD)" and afad["unit"] == "YÖNETİM HİZMETLERİ GENEL MÜDÜRLÜĞÜ"
    assert afad["title"] == "Afet ve Acil Durum Yönetimi Denetçi Yardımcısı Giriş Sınavı İlanı (2026)"
    assert afad["position"].startswith("Bilgisayar Mühendisliği, Yazılım Mühendisliği") and afad["position"].endswith("Grubu")
    assert afad["status"] == "Başvuru Bekliyor" and afad["status_detail"].startswith("Başvuru tamamlanmıştır.")

    assert nuclear["organization"] == "NÜKLEER DÜZENLEME KURUMU BAŞKANLIĞI" and nuclear["title"] == "SÖZLEŞMELİ BİLİŞİM PERSONELİ GİRİŞ SINAVI İLANI"
    assert nuclear["position"] == "YAZILIM UZMANI (Tam Zamanlı, Aylık Brüt Sözleşme Ücret Tavanının 2 Katına Kadar)"
    assert nuclear["status"] == "Başvuru Bekliyor"


def test_site_table_with_multiline_info_cell_and_site_headers():
    headers = ["Kurum Bilgisi", "Durum", "Değerlendirme Sonuçları"]
    cell = "NÜKLEER DÜZENLEME KURUMU BAŞKANLIĞI / İNSAN KAYNAKLARI GRUP BAŞKANLIĞI\nSÖZLEŞMELİ BİLİŞİM PERSONELİ GİRİŞ SINAVI İLANI\nYAZILIM UZMANI"
    record, = kk_account.normalize_rows("applications", headers, [[cell, "Başvuru Bekliyor\nBaşvuru tamamlanmıştır.", ""]])
    assert (record["organization"], record["title"], record["position"]) == (
        "NÜKLEER DÜZENLEME KURUMU BAŞKANLIĞI", "SÖZLEŞMELİ BİLİŞİM PERSONELİ GİRİŞ SINAVI İLANI", "YAZILIM UZMANI")
    assert (record["status"], record["status_detail"]) == ("Başvuru Bekliyor", "Başvuru tamamlanmıştır.")


def test_menu_labels_of_the_real_site_are_recognised():
    links = [{"text": text, "href": href} for text, href in (
        ("İptal Edilen Başvurularım", "IptalEdilen"), ("Başvurularım", "Basvurularim"), ("Sınavlarım", "Sinavlarim"), ("Çıkış", "/Logout"))]
    found = kk_account._section_links(links)
    assert {key: value["href"] for key, value in found.items()} == {"applications": "Basvurularim", "cancelled": "IptalEdilen", "exams": "Sinavlarim"}


def _pool(db):
    """İlan havuzu: AFAD ve Nükleer ilanları var; Türk Şeker ilanı havuzda YOK."""
    afad = _source_job(db, "Kariyer Kapısı", "AFET VE ACİL DURUM YÖNETİMİ BAŞKANLIĞI (AFAD)",
                       "AFET VE ACİL DURUM YÖNETİMİ BAŞKANLIĞI (AFAD) - Afet ve Acil Durum Yönetimi Denetçi Yardımcısı Giriş Sınavı İlanı (2026) - Bilgisayar Mühendisliği Grubu")
    _source_job(db, "Kariyer Kapısı", "AFET VE ACİL DURUM YÖNETİMİ BAŞKANLIĞI (AFAD)",
                "AFET VE ACİL DURUM YÖNETİMİ BAŞKANLIĞI (AFAD) - Afet ve Acil Durum Yönetimi Uzman Yardımcısı Giriş Sınavı İlanı (2026)")
    nuclear = _source_job(db, "Kariyer Kapısı", "NÜKLEER DÜZENLEME KURUMU BAŞKANLIĞI",
                          "NÜKLEER DÜZENLEME KURUMU BAŞKANLIĞI - SÖZLEŞMELİ BİLİŞİM PERSONELİ GİRİŞ SINAVI İLANI", deadline=date(2026, 11, 23), start=date(2026, 11, 9))
    return afad, nuclear


def test_imported_applications_appear_link_to_listings_and_unmatched_ones_are_kept(client, db):
    afad, nuclear = _pool(db)
    summary = client.post("/account/kariyer-kapisi/paste", json={"section": "applications", "text": EXAMPLES}).json()
    assert summary["stored"]["new"] == 3
    items = {item["organization"]: item for item in client.get("/account/kariyer-kapisi").json()["items"]}
    assert len(items) == 3
    seker = items["TÜRKİYE ŞEKER FABRİKALARI A.Ş. GENEL MÜDÜRLÜĞÜ"]
    assert seker["job_id"] is None and seker["match_status"] == "unmatched"  # havuzda yok ama kayıt kaybolmadı
    assert seker["status"] == "Aday KPSS Puan Sıralamasına Giremedi" and seker["is_new"] is True
    assert items["AFET VE ACİL DURUM YÖNETİMİ BAŞKANLIĞI (AFAD)"]["job_id"] == afad.id  # denetçi yardımcısı; uzman yardımcısı değil
    assert items["NÜKLEER DÜZENLEME KURUMU BAŞKANLIĞI"]["job_id"] == nuclear.id
    for job in (afad, nuclear):
        assert _flags(client, job.id)[1] is True  # Başvurduklarım'a girdi


def test_second_import_creates_no_duplicates_and_reports_status_changes(client, db):
    _pool(db)
    post = lambda text: client.post("/account/kariyer-kapisi/paste", json={"section": "applications", "text": text}).json()["stored"]
    assert post(EXAMPLES) == {"new": 3, "updated": 0, "changed": 0, "matched": 2, "needs_review": 0, "unmatched": 1}
    assert client.post("/account/applications/acknowledge").json()["acknowledged"] == 3
    again = post(EXAMPLES)
    assert (again["new"], again["updated"], again["changed"]) == (0, 3, 0)
    with SessionLocal() as other:
        assert len(other.scalars(select(AccountApplication)).all()) == 3
    assert not any(item["unseen"] for item in client.get("/account/kariyer-kapisi").json()["items"])

    changed = post(EXAMPLE_B.replace("Başvuru Bekliyor – Başvuru tamamlanmıştır. Kurum yetkililerinin başvuruyu incelemesi ve başvuruya ilişkin işlem yapması beklenmektedir.",
                                     "Sınava Girmeye Hak Kazandı"))
    assert (changed["new"], changed["changed"]) == (0, 1)
    record = next(item for item in client.get("/account/kariyer-kapisi").json()["items"] if "AFAD" in item["organization"])
    assert record["unseen"] and record["change"] == "Başvuru Bekliyor → Sınava Girmeye Hak Kazandı" and record["changed_at"]
    alert = next(item for item in client.get("/alerts").json()["alerts"] if item["kind"] == "account_change")
    assert "durum değişti" in alert["title"] and "Başvuru Bekliyor → Sınava Girmeye Hak Kazandı" in alert["detail"]
    client.post(f"/account/applications/acknowledge?record_id={record['id']}")
    assert not any(item["kind"] == "account_change" for item in client.get("/alerts").json()["alerts"])


def test_first_import_highlights_existing_results_as_new(client, db):
    client.post("/account/kariyer-kapisi/paste", json={"section": "applications", "text": EXAMPLE_A})
    alert = next(item for item in client.get("/alerts").json()["alerts"] if item["kind"] == "account_change")
    assert alert["title"].startswith("Kariyer Kapısı'ndan aktarıldı: TÜRKİYE ŞEKER FABRİKALARI")
    assert "Aday KPSS Puan Sıralamasına Giremedi" in alert["detail"]


def test_imported_account_results_and_changes_appear_on_calendar(client, db):
    client.post("/account/kariyer-kapisi/paste", json={"section": "applications", "text": EXAMPLE_A})
    record = next(item for item in client.get("/account/kariyer-kapisi").json()["items"] if "TÜRKİYE ŞEKER" in item["organization"])
    day = record["changed_at"][:10]

    def account_events():
        return [
            event for event in client.get(f"/calendar?start={day}&end={day}").json()["events"]
            if event["source"] == "account" and event["kind"] == "account_update"
        ]

    event, = account_events()
    assert event["date"] == day
    assert "Kariyer Kapısı sonucu aktarıldı" in event["label"]
    assert "Aday KPSS Puan Sıralamasına Giremedi" in event["evidence"]
    assert "Değerlendirme Aşaması Yoktur" in event["evidence"]

    updated = EXAMPLE_A.replace("Değerlendirme Aşaması Yoktur", "Yedek listede 1. sırada")
    client.post("/account/kariyer-kapisi/paste", json={"section": "applications", "text": updated})
    event, = account_events()
    assert "Kariyer Kapısı sonucu güncellendi" in event["label"]
    assert "Önceki sonuç: Değerlendirme Aşaması Yoktur" in event["evidence"]
    assert "Sonuç: Yedek listede 1. sırada" in event["evidence"]


def test_import_never_overwrites_manual_decisions_notes_or_saved_state(client, db):
    afad, _ = _pool(db)
    client.patch(f"/jobs/{afad.id}/tracking", json={"saved": True, "notes": "belgeleri hazırla", "stage": "awaiting"})
    client.put(f"/jobs/{afad.id}/verification", json={"decision": "not_eligible", "note": "elle karar"})
    client.post("/account/kariyer-kapisi/paste", json={"section": "applications", "text": EXAMPLE_B})
    detail = client.get(f"/jobs/{afad.id}/detail").json()
    assert (detail["saved"], detail["applied"], detail["stage"], detail["notes"]) == (True, True, "awaiting", "belgeleri hazırla")
    assert detail["job_verification"]["decision"] == "not_eligible"
    with SessionLocal() as other:
        assert other.scalar(select(UserVerification).where(UserVerification.job_id == afad.id)).note == "elle karar"


def test_cancelled_and_exam_sections_are_imported_and_exam_reaches_the_calendar_once(client, db):
    client.post("/account/kariyer-kapisi/paste", json={"section": "cancelled", "text": EXAMPLE_C.replace("Başvuru Bekliyor – Başvuru tamamlanmıştır. Kurum yetkililerinin başvuruyu incelemesi beklenmektedir.", "İptal Edildi")})
    exam = "AFET VE ACİL DURUM YÖNETİMİ BAŞKANLIĞI (AFAD) – Denetçi Yardımcısı Giriş Sınavı | 12.12.2026 10:00 | Ankara AFAD Kampüsü | Sınava Çağrıldı"
    for _ in range(2):
        client.post("/account/kariyer-kapisi/paste", json={"section": "exams", "text": exam})
    items = client.get("/account/kariyer-kapisi").json()["items"]
    assert sorted(item["section"] for item in items) == ["cancelled", "exams"]
    events = [e for e in client.get("/calendar?start=2026-12-01&end=2026-12-31").json()["events"] if e["source"] == "account"]
    exams = [event for event in events if event["kind"] == "exam"]
    updates = [event for event in events if event["kind"] == "account_update"]
    assert len(exams) == 1 and (exams[0]["date"], exams[0]["time"]) == ("2026-12-12", "10:00")
    assert len(updates) == 1 and "Durum: İptal Edildi" in updates[0]["evidence"]


def test_stale_import_is_reported(client, db, monkeypatch):
    client.post("/account/kariyer-kapisi/paste", json={"section": "applications", "text": EXAMPLE_A})
    assert client.get("/account/kariyer-kapisi").json()["stale"] is False
    real_today = clock.today()
    monkeypatch.setattr(clock, "today", lambda: real_today + timedelta(days=9))
    overview = client.get("/account/kariyer-kapisi").json()
    assert overview["stale"] is True and overview["days_since_import"] == 9
    assert any(item["kind"] == "import_stale" and "9 gün" in item["title"] for item in client.get("/alerts").json()["alerts"])


def test_empty_paste_is_rejected_with_an_explanation(client):
    response = client.post("/account/kariyer-kapisi/paste", json={"section": "applications", "text": "Kurum Bilgisi | Durum | Değerlendirme Sonuçları"})
    assert response.status_code == 422 and "Kurum Bilgisi" in response.json()["detail"]


# ---------------------------------------------------------------------------
# Madde 5 — Ayrıştırılamayan ilanlar
# ---------------------------------------------------------------------------

from backend.models import JobDocument, JobDocumentScan, JobEvent, ResultAnnouncement, SourceListing  # noqa: E402

LISANS = "Herhangi bir lisans programından mezun olmak. KPSS P3 puan türünden en az 60 puan almış olmak. "


def _eligible_profile(client):
    profile = client.get("/profile").json()
    client.put("/profile", json={**profile, "degree": "Lisans", "department": "Bilgisayar Mühendisliği", "kpss_scores": {"P3": 85},
                                 "educations": [{"level": "Lisans", "department": "Bilgisayar Mühendisliği", "school": ""}]})


def _item(client, job_id):
    return next(item for item in client.get("/matches").json()["jobs"] if item["parent_job_id"] == job_id)


def test_listing_with_an_unread_attachment_is_never_eligible_and_says_why(client, db):
    _eligible_profile(client)
    job = _job(db, title="Memur Alımı", description=LISANS * 6)
    assert _item(client, job.id)["category"] == "UYGUN" and _item(client, job.id)["parse_status"] == "ok"
    db.add(JobDocument(job_id=job.id, document_url="https://webdosya.csb.gov.tr/ek.pdf", title="Kadro tablosu", status="unavailable",
                       error="Resmî belge alınamadı: HTTPSConnectionPool(host='webdosya.csb.gov.tr', port=443): Max retries exceeded", checked_at=clock.now()))
    db.commit()
    invalidate_cache()
    item = _item(client, job.id)
    # Okunamayan ilan "Doğrulanmalı" altında gizlenmez: değerlendirme tamamlanmamıştır.
    assert item["category"] == "DEĞERLENDİRİLEMEDİ" and item["parse_status"] == "partial" and item["evaluation"] == "incomplete"
    assert item["parse_reasons"] == ["Kadro tablosu: Belge/sayfa indirilemedi (kaynak yanıt vermedi)"]
    assert item["manual_links"] == [  # elle bakılacak yerler: ilanın kendisi ve okunamayan ek
        {"label": "SBB Kamu İlanları: ilanın kendisi", "url": "https://kamuilan.sbb.gov.tr/ilan/1"},
        {"label": "Kadro tablosu", "url": "https://webdosya.csb.gov.tr/ek.pdf"},
    ]
    assert any(req["name"] == "Belge okuma" and req["status"] == "unread" for req in item["match"]["requirements"])


def test_unreadable_listing_stays_visible_counted_and_independent_of_the_manual_decision(client, db):
    _eligible_profile(client)
    readable = _job(db, title="Memur Alımı", description=LISANS * 6)
    broken = _job(db, title="Uzman Alımı", source_url="https://kamuilan.sbb.gov.tr/ilan/2", description=LISANS * 6)
    db.add(JobDocument(job_id=broken.id, document_url="https://ornek.gov.tr/ek.pdf", title="Ek-1 Kadro tablosu", status="partially_read",
                       error="4 sayfanın 2 tanesinde metin yok (sayfa 2-3); bu sayfalar taranmış görüntü olabilir ve okunamadı",
                       parse_report='{"pages": 4, "empty_pages": [2, 3]}', checked_at=clock.now()))
    db.commit()
    invalidate_cache()
    data = client.get("/matches").json()
    counts = data["counts"]
    # İlan listeden ve toplamdan kaybolmaz; ayrı sayılır.
    assert counts["total"] == 2 and counts["UYGUN"] == 1 and counts["DEĞERLENDİRİLEMEDİ"] == 1 and counts["POTANSİYEL OLARAK UYGUN"] == 0
    assert counts["unreadable_jobs"] == 1
    item = _item(client, broken.id)
    assert item["parse_reasons"] == ["Ek-1 Kadro tablosu: yalnızca bir bölümü okunabildi — 4 sayfanın 2 tanesinde metin yok (sayfa 2-3); "
                                     "bu sayfalar taranmış görüntü olabilir ve okunamadı"]

    # Kullanıcı belgeyi elle okuyup karar verir: karar geçerlidir, okuma durumu ve sayısı ayrı kalır.
    assert client.put(f"/jobs/{broken.id}/verification", json={"decision": "eligible", "note": "PDF'i okudum"}).status_code == 200
    item = _item(client, broken.id)
    assert item["category"] == "UYGUN" and item["system_category"] == "DEĞERLENDİRİLEMEDİ"
    assert item["parse_status"] == "partial" and item["verification"]["note"] == "PDF'i okudum"
    counts = client.get("/matches").json()["counts"]
    assert counts["UYGUN"] == 2 and counts["DEĞERLENDİRİLEMEDİ"] == 0 and counts["unreadable_jobs"] == 1
    assert _item(client, readable.id)["parse_status"] == "ok"

    # Belge yeniden okunabildiğinde ilan normal değerlendirmeye döner.
    client.delete(f"/jobs/{broken.id}/verification")
    document = db.query(JobDocument).filter_by(job_id=broken.id).one()
    document.status, document.error, document.parse_report = "read", "", ""
    db.commit()
    invalidate_cache()
    item = _item(client, broken.id)
    assert item["category"] == "UYGUN" and item["parse_status"] == "ok" and item["evaluation"] == "complete"


def test_language_state_is_saved_with_the_profile_and_blank_is_not_a_no(client):
    profile = client.get("/profile").json()
    assert profile["language_state"] == "" and profile["yds_score"] is None  # boş alan = bilgi yok
    saved = client.put("/profile", json={**profile, "language_state": "none"}).json()
    assert saved["language_state"] == "none"
    assert client.put("/profile", json={**profile, "language_state": "belki"}).status_code == 422


def test_listing_whose_text_could_not_be_read_is_flagged_failed_with_the_cause(client, db):
    _eligible_profile(client)
    job = _job(db, title="Bilgisayar Mühendisi Alımı", description="")
    db.add(SourceListing(source_key="sbb", external_id="x1", official_url="https://kamuilan.sbb.gov.tr/x", status="unreadable", job_id=job.id,
                         raw_payload='{"error": "Taranmış PDF okunamadı: OCR hatası"}', last_checked_at=clock.now()))
    db.commit()
    invalidate_cache()
    item = _item(client, job.id)
    assert item["parse_status"] == "failed" and item["category"] != "UYGUN"
    assert item["parse_reasons"] == ["İlan ayrıntısı: Taranmış (görüntü) PDF: metin içermiyor, OCR ile de okunamadı"]


@pytest.mark.parametrize("error, expected", [
    ("Taranmış PDF okunamadı: OCR hatası", "Taranmış"),
    ("HTTPSConnectionPool(host='x', port=443): Read timed out.", "indirilemedi"),
    ("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed", "sertifika"),
    ("Ayrıştırılabilir ilan metni bulunamadı.", "okunabilir metin yok"),
    ("PDF metin ve tablo ayrıştırması başarısız: bad xref", "Dosya açılamadı"),
    ("Tercih kılavuzu otomatik ayrıştırılmıyor; kadroları kılavuzdan kontrol edin.", "ÖSYM tercih kılavuzu"),
])
def test_reading_failures_are_explained_in_plain_words(error, expected):
    from backend.matching import reading_problem

    assert expected in reading_problem(error)


def test_old_announcements_get_their_failed_attachments_retried(db, monkeypatch):
    from backend import documents, sync

    job = _job(db, source_name="Yerel Yönetimler Genel Müdürlüğü", title="Belediye Memur Alımı", application_deadline=None)
    closed = _job(db, source_name="Yerel Yönetimler Genel Müdürlüğü", title="Süresi geçmiş alım", application_deadline=clock.today() - timedelta(days=3))
    old = clock.now() - timedelta(days=2)
    for owner, url in ((job, "https://webdosya.csb.gov.tr/ek1.pdf"), (closed, "https://webdosya.csb.gov.tr/ek2.pdf")):
        db.add(JobDocument(job_id=owner.id, document_url=url, title="Resmî ilan metni (ek belge)", status="unavailable", error="Resmî belge alınamadı: zaman aşımı", checked_at=old))
    db.add(JobDocument(job_id=job.id, document_url="https://dokuman.osym.gov.tr/kilavuz.pdf", title="Kılavuz", status="unavailable",
                       error="Tercih kılavuzu otomatik ayrıştırılmıyor; kılavuzdan kontrol edin.", checked_at=old))
    db.commit()
    requested = []

    def fake_fetch(url, **_):
        requested.append(url)
        return {"body": b"%PDF-fake", "content_type": "application/pdf", "url": url}

    class Reader:
        def document_detail(self, url, body, content_type, title):
            return {"document": {"url": url, "title": title, "content_type": content_type, "body_hash": "h",
                                 "parsed": {"text": LISANS * 5, "shared_requirements": "", "positions": []}}}

    monkeypatch.setattr(documents, "fetch_url", fake_fetch)
    report = sync.retry_unavailable_documents(db, Reader())
    assert report == {"tried": 1, "read": 1, "failed": 0} and requested == ["https://webdosya.csb.gov.tr/ek1.pdf"]
    statuses = {doc.document_url.rsplit("/", 1)[1]: doc.status for doc in db.scalars(select(JobDocument)).all()}
    assert statuses == {"ek1.pdf": "read", "ek2.pdf": "unavailable", "kilavuz.pdf": "unavailable"}
    assert sync.retry_unavailable_documents(db, Reader())["tried"] == 0  # aynı gün yeniden denenmez


def test_setup_check_reports_missing_components_with_a_fix(monkeypatch):
    from backend import doctor

    results = {item["name"]: item for item in doctor.check_packages()}
    assert results["Paket: fastapi"]["ok"] and results["Paket: pdfplumber"]["ok"]
    real_import = doctor.importlib.import_module

    def broken(name, *args, **kwargs):
        if name == "rapidocr_onnxruntime":
            raise ImportError("DLL load failed")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(doctor.importlib, "import_module", broken)
    missing = {item["name"]: item for item in doctor.check_packages()}["Paket: rapidocr_onnxruntime"]
    assert missing["ok"] is False and missing["required"] is False and "pip install -r requirements.txt" in missing["fix"]
    text = doctor.report([missing, doctor._check("Chromium (tarayıcı)", False, "yok", "python -m playwright install chromium")])
    assert "[UYARI ] Paket: rapidocr_onnxruntime" in text and "[EKSİK ] Chromium" in text and "Çözüm: python -m playwright install chromium" in text


# ---------------------------------------------------------------------------
# Madde 6 — Sonuç tarihleri ve açılış uyarıları
# ---------------------------------------------------------------------------

def _event(db, job, kind, day, evidence="Sonuçlar 28.11.2026 tarihinde kurumun internet sitesinde ilan edilecektir."):
    db.add(JobEvent(job_id=job.id, kind=kind, event_date=day, evidence=evidence, source="auto", method="sentence", confidence="medium", updated_at=clock.now()))
    db.commit()
    invalidate_cache()


def _alerts(client, kind=None):
    alerts = client.get("/alerts").json()["alerts"]
    return [item for item in alerts if kind is None or item["kind"] == kind]


def test_result_due_today_is_announced_only_for_listings_i_applied_to(client, db):
    applied, other = _job(db, title="Başvurduğum ilan"), _job(db, title="Başvurmadığım ilan", organization="Diğer Kurum Müdürlüğü")
    client.patch(f"/jobs/{applied.id}/tracking", json={"applied": True})
    for job in (applied, other):
        _event(db, job, "result", clock.today())
    alerts = _alerts(client, "result_today")
    assert [item["job_id"] for item in alerts] == [applied.id]
    assert alerts[0]["title"].startswith("Sonuç bugün açıklanacak") and "ilan edilecektir" in alerts[0]["detail"]
    assert _alerts(client)[0]["kind"] == "result_today"  # en üstte


def test_passed_result_date_stays_until_i_mark_it_seen(client, db):
    job = _job(db, title="Sonucu bekleyen ilan")
    client.patch(f"/jobs/{job.id}/tracking", json={"applied": True, "saved": True})
    _event(db, job, "result", clock.today() - timedelta(days=4))
    alert, = _alerts(client, "result_overdue")
    assert alert["title"].startswith("Sonuç tarihi geçti, kontrol et") and "4 gün önce" in alert["detail"]
    client.post(f"/jobs/{job.id}/result-seen")
    assert _alerts(client, "result_overdue") == []
    assert _flags(client, job.id) == (True, True, False)  # "gördüm" takip işaretlerine dokunmaz
    client.post(f"/jobs/{job.id}/result-seen?seen=false")
    assert len(_alerts(client, "result_overdue")) == 1


def test_found_announcement_reports_when_it_was_published_and_when_it_was_noticed(client, db):
    job = _job(db, title="Sözleşmeli Personel Alımı")
    client.patch(f"/jobs/{job.id}/tracking", json={"applied": True})
    noticed = clock.now().replace(microsecond=0)
    db.add_all([
        ResultAnnouncement(job_id=job.id, url="https://ornek.gov.tr/sonuc", title="Sözleşmeli Personel Alımı Sonuçları", kind="final",
                           published_date=clock.today() - timedelta(days=2), match_status="matched", found_at=noticed),
        ResultAnnouncement(job_id=job.id, url="https://ornek.gov.tr/baska", title="Personel alımı sonuç duyurusu", kind="result",
                           published_date=None, match_status="needs_review", found_at=noticed),
    ])
    db.commit()
    sure, unsure = sorted(_alerts(client, "result_found"), key=lambda item: item["severity"] != "high")
    published = clock.today() - timedelta(days=2)
    assert sure["title"].startswith("Sonuç duyurusu yayımlandı") and f"Yayım tarihi: {published:%d.%m.%Y}" in sure["detail"]
    assert f"Fark edildi: {noticed:%d.%m.%Y %H:%M}" in sure["detail"] and sure["url"] == "https://ornek.gov.tr/sonuc"
    assert unsure["title"].startswith("Olası sonuç duyurusu — eşleşmeyi doğrula") and "Yayım tarihi sayfada yazmıyor" in unsure["detail"]


def test_exam_soon_and_application_opening_today(client, db):
    _eligible_profile(client)
    applied = _job(db, title="Sınavına gireceğim ilan")
    client.patch(f"/jobs/{applied.id}/tracking", json={"applied": True})
    _event(db, applied, "exam", clock.today() + timedelta(days=1), "Yazılı sınav yarın yapılacaktır.")
    opening = _job(db, title="Bugün açılan ilan", organization="Yeni Kurum Başkanlığı", description=LISANS * 6,
                   application_start=clock.today(), application_deadline=clock.today() + timedelta(days=10))
    invalidate_cache()
    exam, = _alerts(client, "exam_soon")
    assert "yarın" in exam["title"] and exam["severity"] == "high"
    assert [item["job_id"] for item in _alerts(client, "opening_today")] == [opening.id]


def test_result_dates_are_extracted_with_their_evidence_sentence():
    from backend.events import extract_events

    text = ("Yazılı sınav 12.12.2026 tarihinde Ankara'da yapılacaktır. Sözlü sınav 20 Ocak 2027 tarihinde yapılacaktır. "
            "Sınav sonuçları 05.02.2027 tarihinde Kurumun internet sitesinde ilan edilecektir.")
    found = {(event["kind"], event["date"].isoformat()): event for event in extract_events(text, today=date(2026, 11, 28))}
    assert ("exam", "2026-12-12") in found and ("result", "2027-02-05") in found
    assert "ilan edilecektir" in found[("result", "2027-02-05")]["evidence"]
    assert any(kind == "interview" and day == "2027-01-20" for kind, day in found)


def test_same_dated_listings_of_two_positions_stay_apart_when_every_copy_has_dates(db):
    # Tarama sonrası bütün kopyaların tarihi dolunca "aynı tarih" kuralı Denetçi ilanını Uzman ilanına bağlıyordu.
    AFAD = "AFET VE ACİL DURUM YÖNETİMİ BAŞKANLIĞI"
    _source_job(db, "Kariyer Kapısı", f"{AFAD} (AFAD)", f"{AFAD} (AFAD) - Afet ve Acil Durum Yönetimi Uzman Yardımcısı Giriş Sınavı İlanı (2026)", description="Uzman yardımcısı. " * 90)
    _source_job(db, "Kariyer Kapısı", f"{AFAD} (AFAD)", f"{AFAD} (AFAD) - Afet ve Acil Durum Yönetimi Denetçi Yardımcısı Giriş Sınavı İlanı (2026)", description="Denetçi yardımcısı. " * 70)
    _source_job(db, "SBB Kamu İlanları", AFAD, "13 AFET VE ACİL DURUM YÖNETİMİ UZMAN YARDIMCISI ALACAK")
    _source_job(db, "SBB Kamu İlanları", AFAD, "7 AFET VE ACİL DURUM YÖNETİMİ DENETÇİ YARDIMCISI ALACAK")
    _source_job(db, "İlan.gov.tr", f"T.C. İÇİŞLERİ BAKANLIĞI {AFAD}", "Afet ve Acil Durum Yönetimi Başkanlığı Denetçi Yardımcısı Giriş Sınavı İlanı")
    _source_job(db, "İlan.gov.tr", f"T.C. İÇİŞLERİ BAKANLIĞI {AFAD}", "Afet ve Acil Durum Yönetimi Başkanlığı Uzman Yardımcısı Giriş Sınavı İlanı")
    groups = _groups(db)
    assert len(groups) == 2
    for group in groups:
        titles = " | ".join(db.get(Job, source["job_id"]).title for source in group["sources"]).upper()
        assert ("DENETÇİ" in titles) != ("UZMAN" in titles), titles
        assert sorted(s["source_name"] for s in group["sources"]) == ["Kariyer Kapısı", "SBB Kamu İlanları", "İlan.gov.tr"]

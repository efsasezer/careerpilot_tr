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
    assert classify_public_job(job, BACHELOR)["category"] == "POTANSİYEL OLARAK UYGUN"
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

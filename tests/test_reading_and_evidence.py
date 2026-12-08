"""Aşama 1: okuma/ayrıştırma, kadro–şart ilişkisi, kanıt kaynağı, "bilgi yok ≠ yok" ve OKUNAMADI durumu.

İçişleri Bakanlığı (1170 sözleşmeli personel) ve Milli Saraylar (38 sözleşmeli personel; Restoratör) testleri
ilanların GERÇEK metniyle çalışır: `tests/fixtures/` altındaki dosyalar resmî ilan metninin kaynaktan okunmuş hâlidir.
"""

from contextlib import contextmanager
from datetime import date
from pathlib import Path

import pytest

from backend import documents
from backend.eligibility import build_candidate_profile, classify_public_job
from backend.matching import _tr_title, decompose_job_positions
from backend.models import Job

FIXTURES = Path(__file__).parent / "fixtures"
UYGUN, POTANSIYEL, OKUNAMADI, DEGIL = "UYGUN", "POTANSİYEL OLARAK UYGUN", "DEĞERLENDİRİLEMEDİ", "UYGUN DEĞİL"


def _profile(**overrides):
    data = {"degree": "Lisans", "department": "Bilgisayar Mühendisliği", "kpss_scores": '{"P3": 87.66}', "kpss_year": 2026,
            "birth_date": "2000-01-01"}
    data.update(overrides)
    return build_candidate_profile(data)


def _positions(fixture: str, title: str, organization: str, deadline: date) -> dict[str, dict]:
    job = Job(id=1, title=title, organization=organization, description=(FIXTURES / fixture).read_text(encoding="utf-8"),
              application_deadline=deadline)
    result = {}
    for position in decompose_job_positions(job, [], {}):
        position["reference_date"] = deadline
        result[position["position"]] = position
    return result


@pytest.fixture(scope="module")
def icisleri():
    return _positions("icisleri_1170_sozlesmeli.txt", "İçişleri Bakanlığı 1170 Sözleşmeli Personel Alım İlanı", "İÇİŞLERİ BAKANLIĞI", date(2026, 12, 11))


@pytest.fixture(scope="module")
def saraylar():
    return _positions("milli_saraylar_38_sozlesmeli.txt", "MİLLİ SARAYLAR İDARESİ BAŞKANLIĞI - 38 SÖZLEŞMELİ PERSONEL ALINMASINA İLİŞKİN SINAV DUYURUSU",
                      "MİLLİ SARAYLAR İDARESİ BAŞKANLIĞI", date(2026, 11, 17))


def _requirements(position, profile):
    result = classify_public_job(position, profile)
    return result, {item["name"]: item for item in result["requirements"] if item["status"] != "not_required"}


# ---- İçişleri Bakanlığı: kadro–şart ilişkisi ---------------------------------------------------

def test_icisleri_every_title_is_a_separate_position_including_the_mixed_case_heading(icisleri):
    names = list(icisleri)
    assert len(names) == 40
    # "13-KORUMA VE GÜVENLİK GÖREVLİSİ (Silahlı):" başlığı parantez içinde küçük harf içerir; eskiden başlık sayılmıyordu.
    assert "Koruma ve Güvenlik Görevlisi (Silahlı)" in names
    for expected in ("Arşiv Uzmanı", "Programcı", "Mimar", "Mühendis (Bilgisayar)", "Destek Personeli (Kaloriferci)"):
        assert expected in names  # Türkçe büyük/küçük harf: "Arşi̇v Uzmani" değil


def test_icisleri_security_guard_conditions_no_longer_leak_into_the_previous_position(icisleri):
    _, boiler = _requirements(icisleri["Destek Personeli (Kaloriferci)"], _profile())
    # 35 yaş sınırı ve özel güvenlik kimlik kartı, Koruma ve Güvenlik Görevlisi kadrosuna aittir.
    assert "Yaş" not in boiler
    # Kaloriferci için sertifika, alan mezunu olmayanların ikinci yoludur; tek başına zorunlu şart değildir.
    assert "Sertifika" not in boiler

    _, guard = _requirements(icisleri["Koruma ve Güvenlik Görevlisi (Silahlı)"], _profile())
    assert "35 yaşını doldurmamış" in guard["Yaş"]["evidence"]
    assert "kimlik kartına" in guard["Sertifika"]["evidence"]
    assert guard["Sertifika"]["source"] == "Kadroya özel şartlar: Koruma ve Güvenlik Görevlisi (Silahlı)"


def test_icisleri_language_requirement_belongs_to_programmer_only_and_has_three_states(icisleri):
    programmer = icisleri["Programcı"]
    result, found = _requirements(programmer, _profile())
    assert found["YDS"]["status"] == "unknown" and result["category"] == POTANSIYEL  # bilgi yok
    assert "(D) düzeyinde" in found["YDS"]["evidence"] and found["YDS"]["source"] == "Kadroya özel şartlar: Programcı"

    result, found = _requirements(programmer, _profile(language_state="none"))
    assert found["YDS"]["status"] == "not_met" and result["category"] == DEGIL  # açıkça yok

    result, found = _requirements(programmer, _profile(yds_score=65))
    assert found["YDS"]["status"] == "met" and result["category"] == UYGUN  # D düzeyi = 60

    _, found = _requirements(programmer, _profile(yds_score=50))
    assert found["YDS"]["status"] == "not_met"

    # Dil şartı başka kadroya taşmaz: "dil belgem yok" diyen aday Mühendis (Bilgisayar) için elenmez.
    result, found = _requirements(icisleri["Mühendis (Bilgisayar)"], _profile(language_state="none"))
    assert "YDS" not in found and result["category"] == UYGUN


def test_icisleri_general_conditions_are_labelled_as_general(icisleri):
    _, found = _requirements(icisleri["Mühendis (Bilgisayar)"], _profile())
    assert found["Eğitim"]["source"] == "Kadroya özel şartlar: Mühendis (Bilgisayar)"
    assert found["KPSS"]["source"] == "İlanın genel şartları (özel şartlardan önceki bölüm)"
    assert all(item["evidence"] for item in found.values())


# ---- Milli Saraylar: "Unvanı: … / Özel Şartları: …" blokları (Restoratör) ----------------------

def test_restorer_listing_is_split_into_its_four_groups(saraylar):
    assert list(saraylar) == ["Koruma ve Güvenlik Görevlisi", "Restoratör (Kalemkar)", "İtfaiyeci", "Destek Personeli (Şoför)"]
    assert saraylar["Restoratör (Kalemkar)"]["quota"] == "5"
    assert saraylar["Restoratör (Kalemkar)"]["kpss_score_type"] == "P93"


def test_restorer_gets_only_its_own_conditions(saraylar):
    graduate = _profile(degree="Ön Lisans", department="Mimari Restorasyon", kpss_scores='{"P93": 75}', birth_date="1998-05-01")
    result, found = _requirements(saraylar["Restoratör (Kalemkar)"], graduate)
    # Eskiden ilan tek kadro sayılıyor; güvenlik sertifikası, ehliyet, vardiya ve cinsiyet şartları Restoratör'e de yükleniyordu.
    assert set(found) == {"Eğitim", "KPSS", "KPSS yılı", "Yaş"}
    assert result["category"] == UYGUN
    assert "35 yaşını doldurmamış" in found["Yaş"]["evidence"]
    assert all(item["source"] == "Kadroya özel şartlar: Restoratör (Kalemkar)" for item in found.values())

    # Yaş sınırı kesin aşılmışsa uygun değil.
    result, _ = _requirements(saraylar["Restoratör (Kalemkar)"], {**graduate, "birth_date": "1985-01-01"})
    assert result["category"] == DEGIL


def test_other_groups_keep_their_own_conditions(saraylar):
    graduate = _profile(degree="Ön Lisans", department="Mimari Restorasyon", kpss_scores='{"P93": 75}', birth_date="1998-05-01")
    _, guard = _requirements(saraylar["Koruma ve Güvenlik Görevlisi"], graduate)
    assert guard["Sertifika"]["status"] == "unknown" and guard["Vardiya"]["status"] == "unknown"
    assert len([1 for item in classify_public_job(saraylar["Koruma ve Güvenlik Görevlisi"], graduate)["requirements"] if item["name"] == "Sertifika"]) == 1

    _, fire = _requirements(saraylar["İtfaiyeci"], {**graduate, "gender": "Kadın"})
    assert fire["Cinsiyet"]["status"] == "not_met" and "Erkek olmak" in fire["Cinsiyet"]["evidence"]

    # Şoför: "Sınav Usulü: Uygulamalı + Sözlü Sınav" — KPSS aranmaz; diğer grupların P93 şartı bu kadroya uygulanmaz.
    result, driver = _requirements(saraylar["Destek Personeli (Şoför)"], _profile(gender="Erkek", driver_license=True))
    assert driver["KPSS"]["status"] == "informational" and "KPSS yılı" not in driver
    assert result["category"] == UYGUN
    result, driver = _requirements(saraylar["Destek Personeli (Şoför)"], _profile(gender="Erkek", driver_license=False))
    assert driver["Sürücü belgesi"]["status"] == "not_met" and result["category"] == DEGIL


# ---- Bilgi yok ≠ yok ---------------------------------------------------------------------------

def _single(requirement: str, **profile):
    job = {"title": "Örnek Kurum — Uzman", "position": "Uzman", "position_specific": True,
           "description": "Herhangi bir lisans programından mezun olmak.\n" + requirement + "\n" + "Genel şartları taşımak. " * 12}
    return classify_public_job(job, _profile(kpss_scores="{}", **profile))


@pytest.mark.parametrize("requirement, name, unknown, missing, present", [
    ("YDS'den en az (D) düzeyinde belgeye sahip olmak.", "YDS", {}, {"language_state": "none"}, {"yds_score": 70}),
    ("Alanında en az 1 yıl mesleki deneyime sahip olmak.", "Deneyim", {}, {"experience_state": "none"}, {"experience_years": 3}),
    ("Kurbağa Adam Brövesine sahip olmak.", "Sertifika", {}, {"certificate_state": "none"}, {"certificates": "Kurbağa Adam Brövesi"}),
    ("En az B sınıfı sürücü belgesine sahip olmak.", "Sürücü belgesi", {}, {"driver_license": False}, {"driver_license": True}),
])
def test_missing_information_is_not_the_same_as_an_explicit_no(requirement, name, unknown, missing, present):
    def outcome(**profile):
        result = _single(requirement, **profile)
        return next(item["status"] for item in result["requirements"] if item["name"] == name), result["category"]

    assert outcome(**unknown) == ("unknown", POTANSIYEL)   # bilgi yok
    assert outcome(**missing) == ("not_met", DEGIL)        # açıkça yok
    assert outcome(**present) == ("met", UYGUN)            # var


def test_preferred_qualification_does_not_change_the_result():
    result = _single("YDS'den en az 70 puan almış olmak tercih sebebidir.", language_state="none")
    assert result["category"] == UYGUN and not any(item["name"] == "YDS" and item["status"] != "not_required" for item in result["requirements"])


def test_unknown_information_never_rescues_a_definite_mismatch():
    result = _single("YDS'den en az (D) düzeyinde belgeye sahip olmak.\nEn az B sınıfı sürücü belgesine sahip olmak.", driver_license=False)
    assert result["category"] == DEGIL  # ehliyet kesin yok; dil bilgisinin bilinmemesi sonucu yumuşatmaz


# ---- OKUNAMADI: değerlendirme tamamlanmadı ≠ doğrulanmalı ---------------------------------------

def _readable_job(**extra):
    return {"title": "Örnek Kurum — Mühendis", "position": "Mühendis", "position_specific": True,
            "description": "Bilgisayar Mühendisliği lisans programından mezun olmak.\nKPSS P3 puan türünden en az 70 puan almış olmak.\n" + "Genel şartları taşımak. " * 12,
            **extra}


def test_unread_attachment_makes_the_evaluation_incomplete_not_potential():
    complete = classify_public_job(_readable_job(), _profile())
    assert complete["category"] == UYGUN and complete["evaluation"] == "complete"

    partial = classify_public_job(_readable_job(unread_documents=1), _profile())
    assert partial["category"] == OKUNAMADI and partial["evaluation"] == "incomplete"
    assert partial["unknown_conditions"] == []  # okunamayan belge "bilinmeyen şart" olarak gizlenmez
    assert [item["status"] for item in partial["requirements"] if item["name"] == "Belge okuma"] == ["unread"]


def test_definite_mismatch_wins_over_an_unread_attachment():
    result = classify_public_job(_readable_job(unread_documents=2), _profile(kpss_scores='{"P3": 50}'))
    assert result["category"] == DEGIL and result["evaluation"] == "incomplete"


def test_listing_without_readable_text_is_incomplete():
    result = classify_public_job({"title": "Örnek Belediyesi Memur Alım İlanı", "description": ""}, _profile())
    assert result["category"] == OKUNAMADI and result["data_quality"] == "listing_only"


# ---- PDF okuma raporu --------------------------------------------------------------------------

class _FakeTable:
    def __init__(self, rows):
        self._rows, self.bbox = rows, (0, 0, 10, 10)

    def extract(self):
        return self._rows


class _FakePage:
    width, height = 100, 100

    def __init__(self, text, tables=()):
        self._text, self._tables = text, list(tables)

    def extract_text(self):
        return self._text

    def find_tables(self):
        return self._tables

    def crop(self, _box):
        return self

    def outside_bbox(self, _box):
        return self


@contextmanager
def _fake_pdf(pages):
    class _Pdf:
        def __init__(self):
            self.pages = pages
    yield _Pdf()


def _parse(monkeypatch, pages):
    monkeypatch.setattr(documents.pdfplumber, "open", lambda _body: _fake_pdf(pages))
    monkeypatch.setattr(documents, "_pdf_table_positions", lambda page: ([], None))
    return documents._parse_pdf(b"%PDF-")


def test_pdf_with_a_scanned_page_is_partially_read_and_names_the_page(monkeypatch):
    text = "Sözleşmeli personel alım ilanı. Aranan şartlar aşağıdadır. " * 3
    parsed = _parse(monkeypatch, [_FakePage(text), _FakePage(""), _FakePage("   "), _FakePage(text)])
    # Eskiden: herhangi bir sayfada metin varsa belge "okundu" sayılıyor, boş (taranmış) sayfalar fark edilmiyordu.
    assert parsed["partially_read"] is True
    assert parsed["report"]["pages"] == 4 and parsed["report"]["empty_pages"] == [2, 3]
    assert documents.describe_parse_report(parsed["report"])[0].startswith("4 sayfanın 2 tanesinde metin yok (sayfa 2-3)")


def test_pdf_table_that_cannot_be_parsed_is_reported_with_its_page(monkeypatch):
    text = "Kadro dağılım tablosu aşağıdadır. Unvan, adet ve aranan nitelikler. " * 3
    table = _FakeTable([["A", "B", "C"], ["1", "2", "3"], ["4", "5", "6"], ["7", "8", "9"]])
    parsed = _parse(monkeypatch, [_FakePage(text), _FakePage(text, [table])])
    assert parsed["partially_read"] is False  # metin okundu; tablo düz metin olarak değerlendirilir
    assert parsed["report"]["unparsed_tables"] == [{"page": 2, "rows": 4}]
    assert "sayfa 2 (4 satır)" in documents.describe_parse_report(parsed["report"])[0]


def test_fully_read_pdf_has_a_clean_report(monkeypatch):
    parsed = _parse(monkeypatch, [_FakePage("Resmî ilan metni, birinci sayfa. " * 4), _FakePage("İkinci sayfa metni. " * 4)])
    assert parsed["partially_read"] is False and documents.describe_parse_report(parsed["report"]) == []


def test_page_ranges_and_turkish_title_case():
    assert documents._page_ranges([7, 2, 3, 4]) == "2-4, 7"
    assert _tr_title("ARŞİV UZMANI") == "Arşiv Uzmanı"
    assert _tr_title("KORUMA VE GÜVENLİK GÖREVLİSİ (Silahlı)") == "Koruma ve Güvenlik Görevlisi (Silahlı)"
    assert _tr_title("DİĞER TEKNİK HİZMET PERSONELİ") == "Diğer Teknik Hizmet Personeli"


# ---- Eski okuyucuyla okunmuş belgeler bir kez yeniden okunur -------------------------------------

def test_document_read_by_the_old_parser_is_reparsed_once_and_then_left_alone(monkeypatch):
    from hashlib import sha256
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from backend import document_sync
    from backend.database import Base
    from backend.models import JobDocument

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    body, url, calls = b"%PDF-same-bytes", "https://www.ornek.gov.tr/ilan.pdf", []

    def fetch(url, **kwargs):
        calls.append(kwargs)
        return {"not_modified": False, "url": url, "etag": '"e1"', "last_modified": None, "content_type": "application/pdf", "body": body}

    monkeypatch.setattr(document_sync, "fetch_url", fetch)
    monkeypatch.setattr(document_sync, "parse_document", lambda *args: {
        "text": "İlan metni " * 10, "shared_requirements": "", "positions": [], "links": [], "partially_read": True,
        "report": {"kind": "pdf", "pages": 3, "empty_pages": [2], "garbled_pages": [], "unparsed_tables": [], "truncated": False},
    })
    with Session(engine) as db:
        job = Job(sector="public", title="Kamu ilanı", source_name="SBB Kamu İlanları")
        db.add(job)
        db.flush()
        digest = sha256(body).hexdigest()
        document = JobDocument(job_id=job.id, document_url=url, content_hash=digest, parsed_content_hash=digest, etag='"e1"',
                               status="read", extracted_text="Eski okuyucunun çıkardığı metin")
        db.add(document)
        db.flush()
        report = {"read": 0, "unchanged": 0, "positions": 0, "errors": 0, "details": []}

        document_sync._sync_document(db, job, {"url": url}, set(), report)
        # Rapor yoktu: koşulsuz indirildi ve içerik aynı olsa da yeniden ayrıştırıldı; boş sayfa artık görülüyor.
        assert calls[0]["etag"] is None and report["read"] == 1
        assert document.status == "partially_read" and "sayfa 2" in document.error and '"empty_pages": [2]' in document.parse_report

        document_sync._sync_document(db, job, {"url": url}, set(), report)
        # Rapor artık var: normal koşullu istek; içerik aynıysa yeniden ayrıştırılmaz.
        assert calls[1]["etag"] == '"e1"' and report["read"] == 1 and report["unchanged"] == 1
        # Yarım okunmuş belge, içerik değişmedi diye "okundu"ya dönmez (eskiden dönüyordu).
        assert document.status == "partially_read" and "sayfa 2" in document.error

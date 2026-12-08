"""Aşama 2 denetiminde gerçek ilanlarda bulunan yanlış sınıflandırmaların testleri.

Her test, veritabanı kopyasındaki gerçek bir ilanda görülen hatanın küçültülmüş örneğidir
(ilan adı test adının yanında yorumda yazar).
"""

from __future__ import annotations

import json

from backend.eligibility import build_candidate_profile, classify_public_job
from backend.matching import decompose_job_positions
from backend.models import DocumentPosition, Job, JobDocument

UYGUN, POTANSIYEL, OKUNAMADI, DEGIL = "UYGUN", "POTANSİYEL OLARAK UYGUN", "DEĞERLENDİRİLEMEDİ", "UYGUN DEĞİL"
FILL = "Başvurular elektronik ortamda alınacaktır. Sınav tarihi ayrıca duyurulacaktır. " * 4


def _profile(**overrides):
    data = {"degree": "Lisans", "department": "Bilgisayar Mühendisliği", "kpss_scores": '{"P3": 87.66}', "kpss_year": 2026,
            "birth_date": "2000-01-01"}
    data.update(overrides)
    return build_candidate_profile(data)


def _found(result):
    return {item["name"]: item for item in result["requirements"]}


def _row(index, title, education="", kpss="", cells=(), requirements_text=None):
    return DocumentPosition(
        document_id=70, row_index=index, position_title=title, education_requirement=education,
        requirements_text=education if requirements_text is None else requirements_text, quota="1", kpss_score_type=kpss,
        city="", qualification_codes="", written_exam_invite_text="",
        raw_cells=json.dumps({str(i): value for i, value in enumerate(cells)}),
    )


def _decompose(rows, shared=""):
    job = Job(id=7, title="SÖZLEŞMELİ PERSONEL ALIM İLANI", organization="Örnek Kurum", description="", source_name="SBB")
    document = JobDocument(id=70, job_id=7, title="İlan", document_url="https://ornek.gov.tr/ilan.pdf",
                           shared_requirements=shared, extracted_text="")
    return {item["position"]: item for item in decompose_job_positions(job, [document], {70: rows})}


# ---- Zorunlu olmayan şartlar ------------------------------------------------

def test_items_listed_under_a_preference_sentence_are_not_mandatory():  # Orta Karadeniz Kalkınma Ajansı
    job = {"title": "Örnek Ajans — Uzman", "position": "Uzman", "position_specific": True, "description": (
        "Bilgisayar Mühendisliği lisans programından mezun olmak.\nKPSS P3 puan türünden en az 70 puan almış olmak.\n" + FILL +
        "Aşağıdaki alanlarda bilgi ve deneyim sahibi olmak sözlü sınavda tercih sebebi olarak değerlendirilebilir.\n"
        "a) Ajansın faaliyet alanlarıyla ilgili konularda tecrübe sahibi olmak,\nb) En az B sınıfı sürücü belgesine sahip olmak,\n"
        "c) En az 5 yıl fiilen çalışmış olmak.\n4. BAŞVURU ŞEKLİ\nBaşvurular Kariyer Kapısı üzerinden yapılır."
    )}
    result = classify_public_job(job, _profile())
    assert result["category"] == UYGUN
    assert _found(result)["Sürücü belgesi"]["status"] == "not_required"
    assert _found(result)["Deneyim"]["status"] == "not_required"


def test_experience_of_the_route_without_kpss_is_not_applied_to_a_kpss_applicant():  # Orta Karadeniz Kalkınma Ajansı
    job = {"title": "Örnek Ajans — Uzman", "position": "Uzman", "position_specific": True, "description": (
        "Bilgisayar Mühendisliği lisans programından mezun olmak.\nKPSS P3 puan türünden en az 70 puan almış olmak.\n" + FILL +
        "KPSS Puanı Aranmaksızın İş Tecrübesiyle Başvuracak Adaylar Bakımından a) Lisans düzeyinde mezun olmaları, "
        "b) Kamu kesimi veya özel kesimde en az 5 (beş) yıl fiilen başarılı olarak çalışmış olmaları şarttır."
    )}
    result = classify_public_job(job, _profile())
    found = _found(result)
    assert result["category"] == UYGUN and found["Deneyim"]["status"] == "not_required"
    assert found["Alternatif başvuru yolu"]["status"] == "informational"


def test_language_score_is_read_from_the_language_item_not_from_the_kpss_item():  # Orta Karadeniz Kalkınma Ajansı
    job = {"title": "Örnek Ajans — Uzman", "position": "Uzman", "position_specific": True, "description": (
        "Bilgisayar Mühendisliği lisans programından mezun olmak.\n" + FILL +
        "Adayların a) KPSS P3 puan türünden en az 80 (seksen) puan almış olmak, "
        "b) İngilizce dilinden Yabancı Dil Bilgisi Seviye Tespit Sınavından (C) düzeyinde belgeye sahip olmak şarttır."
    )}
    assert _found(classify_public_job(job, _profile(yds_score=72)))["YDS"]["status"] == "met"  # C = 70; 80 KPSS tabanıdır
    assert _found(classify_public_job(job, _profile(yds_score=65)))["YDS"]["status"] == "not_met"


# ---- Okunmamış içerik "doğrulanmalı" sayılmaz -------------------------------

def test_listing_that_leaves_positions_to_an_unread_guide_is_incomplete():  # Sahil Güvenlik Komutanlığı
    job = {"title": "2026 Yılı Açıktan Devlet Memuru Alım İlanı", "description": (
        "Komutanlığımıza; bilgilendirme kılavuzunda belirtilen kadrolar için 10 açıktan devlet memuru temin edilecektir.\n" + FILL +
        "Bilgilendirme Kılavuzu’nda ilan edilen unvanlar için öğrenim şartını taşımak ve 2026 yılı KPSS P3 puan türünden en az 70 puan almış olmak."
    )}
    result = classify_public_job(job, _profile())
    assert result["category"] == OKUNAMADI and result["evaluation"] == "incomplete"
    assert _found(result)["Eğitim"]["status"] == "unknown"


def test_listing_that_is_only_a_title_and_dates_is_incomplete_even_if_the_title_mentions_graduates():  # MSB astsubay temini
    title = "TÜRK SİLAHLI KUVVETLERİNE FAKÜLTE VEYA YÜKSEKOKUL MEZUNLARINDAN 2026 YILI MUVAZZAF ASTSUBAY ADAYI TEMİNİ"
    job = {"title": title, "description": f"MİLLİ SAVUNMA BAKANLIĞI {title} 2 Kasım - 23 Kasım"}
    result = classify_public_job(job, _profile())
    assert result["category"] == OKUNAMADI and result["data_quality"] == "listing_only"


def test_short_listing_with_real_conditions_is_still_evaluated():
    job = {"title": "Mühendis", "description": "Bilgisayar Mühendisliği mezunu olmak. KPSS P3 en az 70 puan."}
    assert classify_public_job(job, _profile())["category"] == UYGUN


def test_academic_listing_without_text_is_incomplete():  # Kayseri, Gazi, Batman üniversiteleri
    result = classify_public_job({"title": "5 ÖĞRETİM ELEMANI ALACAK", "description": ""}, _profile())
    assert result["category"] == OKUNAMADI and result["kind"] == "academic"


def test_academic_listing_is_recognised_from_its_text_when_the_title_says_nothing():  # Gaziantep Üniversitesi "11 ALACAK"
    job = {"title": "11 ALACAK", "description": (
        "REKTÖRLÜĞÜNDEN ÖĞRETİM GÖREVLİSİ VE ARAŞTIRMA GÖREVLİSİ İLANI\nÖğretim Üyesi Dışındaki Öğretim Elemanı Kadrolarına "
        "Yapılacak Atamalarda Uygulanacak Yönetmelik uyarınca Öğretim Elemanı alınacaktır.\n" + FILL +
        "Bilgisayar Mühendisliği lisans mezunu olmak ve ilgili alanda tezli yüksek lisans yapıyor olmak."
    )}
    result = classify_public_job(job, _profile())
    assert result["kind"] == "academic" and "Sertifika" not in _found(result)


# ---- Eğitim -----------------------------------------------------------------

def test_title_naming_another_profession_decides_when_departments_are_only_in_a_table():  # Mevlana Kalkınma Ajansı
    job = {"title": "Personel Alım İlanı-İnşaat Mühendisliği (1 Uzman)", "description": (
        "a) En az dört yıllık lisans eğitimi veren yükseköğretim kurumlarının Tablo 2’de belirtilen bölümlerinden mezun olmak,\n"
        "b) KPSS P3 puan türünden en az 80 puan almış olmak.\n" + FILL
    )}
    result = classify_public_job(job, _profile())
    assert result["category"] == DEGIL and _found(result)["Eğitim"]["status"] == "not_met"


def test_at_least_primary_school_is_met_by_a_higher_degree():  # Akdeniz Üniversitesi sürekli işçi
    job = {"title": "Sürekli İşçi (Tarım İşçisi)", "position": "Sürekli İşçi (Tarım İşçisi)", "position_specific": True,
           "education_requirement": "En az İlköğretim mezunu olmak.", "description": "En az İlköğretim mezunu olmak.\n" + FILL}
    assert _found(classify_public_job(job, _profile()))["Eğitim"]["status"] == "met"


# ---- Kayıtlı tablo satırlarının onarımı -------------------------------------

SHARED = ("2026 KPSS (B) grubu sınavına girmiş olmak. Lisans mezunları için 2026 KPSS (P3) ve "
          "Ön lisans mezunları için 2026 KPSS (P93) puanı esas alınacaktır.\n" + FILL)


def test_associate_degree_row_uses_the_associate_score_type():  # Marmara Üniversitesi Tekniker
    rows = [
        _row(1, "Mühendis", "LİSANS Bilgisayar Mühendisliği lisans programından mezun olmak.", "P3/P93"),
        _row(2, "Tekniker", "ÖNLİSANS Bilgisayar Programcılığı ön lisans programından mezun olmak.", "P3/P93"),
    ]
    positions = _decompose(rows, SHARED)
    assert positions["Mühendis"]["kpss_score_type"] == "P3" and positions["Tekniker"]["kpss_score_type"] == "P93"
    assert classify_public_job(positions["Mühendis"], _profile())["category"] == UYGUN
    technician = classify_public_job(positions["Tekniker"], _profile())
    assert technician["category"] == DEGIL and _found(technician)["KPSS"]["status"] == "not_met"


def test_level_only_column_and_unit_rows_are_repaired():  # Adli Tıp Kurumu
    rows = [
        _row(1, "MÜHENDİS (MAKİNE)", "LİSANS", "P3", ("MÜHENDİS (MAKİNE)", "İSTANBUL MERKEZ TEŞKİLATI", "3", "LİSANS", "KPSS P3",
                                                     "Makine Mühendisliği lisans programından mezun olmak.", "")),
        _row(2, "ANTALYA GRUP BAŞKANLIĞI", cells=("ANTALYA GRUP BAŞKANLIĞI", "2")),
        _row(3, "MÜHENDİS (BİLİŞİM)", "LİSANS", "P3", ("MÜHENDİS (BİLİŞİM)", "İSTANBUL MERKEZ TEŞKİLATI", "2", "LİSANS", "KPSS P3",
                                                      "Bilgisayar Mühendisliği veya Elektronik Mühendisliği lisans programlarının birinden mezun olmak.", "")),
        _row(4, "İZMİR GRUP BAŞKANLIĞI", cells=("İZMİR GRUP BAŞKANLIĞI", "1")),
        _row(5, "DESTEK PERSONELİ (ŞOFÖR)", "ORTAÖĞRETİM", "P94", ("DESTEK PERSONELİ (ŞOFÖR)", "İSTANBUL MERKEZ TEŞKİLATI", "5", "ORTAÖĞRETİM",
                                                                  "KPSS P94", "Lise ve dengi okul mezunu olmak.", "Eski tip E sınıfı sürücü belgesine sahip olmak.")),
        _row(6, "ADANA GRUP BAŞKANLIĞI", cells=("ADANA GRUP BAŞKANLIĞI", "1")),
    ]
    positions = _decompose(rows, "KPSS'den en az 70 puan almış olmak.\n" + FILL)
    assert list(positions) == ["MÜHENDİS (MAKİNE)", "MÜHENDİS (BİLİŞİM)", "DESTEK PERSONELİ (ŞOFÖR)"]  # birim satırları kadro değil
    assert "İZMİR GRUP BAŞKANLIĞI" in positions["MÜHENDİS (BİLİŞİM)"]["city"]
    it = classify_public_job(positions["MÜHENDİS (BİLİŞİM)"], _profile())
    assert it["category"] == UYGUN and _found(it)["Sürücü belgesi"]["status"] == "not_required"  # şoförün ehliyeti karışmaz
    assert classify_public_job(positions["MÜHENDİS (MAKİNE)"], _profile())["category"] == DEGIL
    assert _found(classify_public_job(positions["DESTEK PERSONELİ (ŞOFÖR)"], _profile()))["Sürücü belgesi"]["status"] == "unknown"


def test_calendar_rows_are_not_positions_and_title_comes_from_the_first_cell():  # Kırıkkale ve Akdeniz üniversiteleri
    rows = [
        _row(1, "En az İlköğretim mezunu olmak", "En az İlköğretim mezunu olmak.",
             cells=("Sürekli İşçi (Hayvan Bakıcısı)", "1", "En az İlköğretim mezunu olmak.", "18-30")),
        _row(2, "09.11.2026", cells=("İlan Tarihi", "09.11.2026", "Giriş Sınavı Tarihi", "02.12.2026")),
        _row(3, "23.11.2026", cells=("Son Başvuru Tarihi", "23.11.2026")),
    ]
    assert list(_decompose(rows)) == ["Sürekli İşçi (Hayvan Bakıcısı)"]


def test_departments_in_the_title_parenthesis_and_duplicate_table_rows():  # Orta Anadolu ve Zafer kalkınma ajansları
    rows = [
        _row(1, "UZMAN PERSONEL - 3 (İktisat, İşletme, Maliye Lisans Programları)", cells=("UZMAN PERSONEL - 3", "3 Kişi")),
        _row(2, "Mühendislik Bölümleri", "Mühendislik Bölümleri, Şehir ve Bölge Planlama", cells=("Mühendislik Bölümleri, Şehir ve Bölge Planlama", "1")),
        _row(3, "Mühendislik Bölümleri", "Mühendislik Bölümleri, Şehir ve Bölge Planlama", "P1/P2/P3",
             cells=("Mühendislik Bölümleri, Şehir ve Bölge Planlama", "P1, P2, P3")),
    ]
    positions = decompose_job_positions(
        Job(id=7, title="PERSONEL ALACAK", organization="Örnek Ajans", description="", source_name="SBB"),
        [JobDocument(id=70, job_id=7, title="İlan", document_url="https://ornek.gov.tr/i.pdf", shared_requirements=FILL, extracted_text="")],
        {70: rows},
    )
    assert [item["position"] for item in positions].count("Mühendislik Bölümleri") == 1
    engineering = next(item for item in positions if item["position"] == "Mühendislik Bölümleri")
    assert engineering["kpss_score_type"] == "P1/P2/P3"
    expert = next(item for item in positions if item["position"].startswith("UZMAN PERSONEL - 3"))
    assert _found(classify_public_job(expert, _profile()))["Eğitim"]["status"] == "not_met"

"""Kadro kodlarının ve ortak koşulların ilan ve bildirim sonuçlarına etkisi."""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.database import Base
from backend.eligibility import build_candidate_profile, classify_public_job
from backend.kariyerkapisi import parse_listing_content
from backend.matching import build_matches, decompose_job_positions, job_summaries
from backend.models import CandidateProfile, DocumentPosition, Job, JobDocument
from backend.sync import _apply_detail

# Kariyer Kapısı ILN00003065'in kısaltılmış yapısı. Son kısım başvuru menüsüdür.
NOTICE = """1-GENEL ŞARTLAR (Tüm Unvanlar İçin)
Tüm pozisyonlar için vardiyalı çalışmaya uygun olmak.
2026 KPSS (B) sınavına girmiş olmak.
2-BAŞVURU TAKVİMİ
3- İLAN EDİLEN POZİSYONLAR VE ARANAN NİTELİKLER
MÜ-1- MÜHENDİS (Bilgisayar Mühendisliği) - (Erkek/Kadın) - (1 Kişi)
a-Bilgisayar Mühendisliği veya Yazılım Mühendisliği lisans programından mezun olmak.
b- 2026 KPSS P3 puan türünden en az 60 puan almış olmak.
MÜ-2- DESTEK PERSONELİ (Şoför) -(Erkek) - (1 Kişi)
a- Ortaöğretim mezunu olmak.
b- 2026 KPSS P94 en az 60 puan.
c- E ve G sınıfı sürücü belgelerine sahip olmak.
d- Kepçe Operatörü belgesine sahip olmak.
MÜ-3- DESTEK PERSONELİ (Temizlik) -(Kadın) - (1 Kişi)
Ortaöğretim mezunu olmak. KPSS P94 en az 60 puan.
MÜ-4- DESTEK PERSONELİ (Temizlik) -(Erkek) - (4 Kişi)
Ortaöğretim mezunu olmak. KPSS P94 en az 60 puan.
MÜ-5- DESTEK PERSONELİ (Temizlik) -(Erkek) - (1 Kişi)
Ortaöğretim mezunu olmak. KPSS P94 en az 60 puan.
Kalorifer ateşçisi belgesine sahip olmak.
MÜ-6- DESTEK PERSONELİ (Aşçı) -(Erkek) - (1 Kişi)
Ortaöğretim mezunu olmak. KPSS P94 en az 60 puan.
Aşçılık belgesine sahip olmak.
MÜ-7- TEKNİKER (Makine Teknikeri) -(Erkek) - (1 Kişi)
Makine Teknolojisi ön lisans programından mezun olmak.
2026 KPSS P93 en az 60 puan.
4-İLAN EDİLEN POZİSYONLAR İÇİN;
b) İSTENİLEN BELGELER
10- MÜ-6 numaralı ilan için aşçılık sertifikası zorunludur.
MÜ-1- MÜHENDİS (Bilgisayar Mühendisliği) - (Erkek/Kadın) - (1 Kişi)
MÜ-6- DESTEK PERSONELİ (Aşçı) -(Erkek) - (1 Kişi)
İlan Numarası
ILN00003065"""

PROFILE = dict(degree="Lisans", department="Bilgisayar Mühendisliği", kpss_p3=87.66,
               kpss_year=2026, certificate_state="none", driver_license=False, accepts_shifts=True)


def positions(text):
    job = Job(id=7, title="Sözleşmeli Personel Alımı", description=text)
    return decompose_job_positions(job, [], {})


def judge(position, **changes):
    return classify_public_job(position, build_candidate_profile({**PROFILE, **changes}))


def test_source_to_listing_and_notification_isolates_each_code():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        job = Job(title="Sözleşmeli Personel Alımı", sector="public", organization="Örnek Kurum")
        _apply_detail(job, {}, parse_listing_content(NOTICE))
        db.add_all([job, CandidateProfile(**PROFILE)])
        db.flush()
        matches = build_matches(db, only_job_ids=[job.id])
        rows = {item["position"].split()[0]: item for item in matches["jobs"]}
        assert len(matches["jobs"]) == len(rows) == 7
        engineer = rows["MÜ-1"]
        assert engineer["category"] == "UYGUN"
        assert engineer["kpss_score_type"] == "P3" and engineer["kpss_min_score"] == 60
        assert rows["MÜ-7"]["kpss_score_type"] == "P93"
        assert rows["MÜ-4"]["quota"] == "4"
        for code, row in rows.items():
            certs = [r for r in row["match"]["requirements"]
                     if r["name"] == "Sertifika" and r["status"] != "not_required"]
            target = {"MÜ-2": "Kepçe", "MÜ-5": "Kalorifer", "MÜ-6": "Aşçılık"}.get(code)
            if target:
                assert any(target in r["evidence"] and r["status"] == "not_met" for r in certs)
            else:
                assert not certs
        matches["jobs"].reverse()
        summary, = job_summaries(matches)
        assert summary["category"] == "UYGUN"


@pytest.mark.parametrize("state", ["", "none", "has"])
def test_other_roles_never_affect_engineer_and_shared_conditions_apply(state):
    rows = positions(NOTICE)
    assert len(rows) == 7
    first = rows[0]
    assert judge(first, certificate_state=state)["category"] == "UYGUN"
    assert not any(s in first["description"] for s in ["Kepçe", "Kalorifer", "Aşçılık", "aşçılık", "P94"])
    for row in rows:
        req = next(r for r in judge(row, accepts_shifts=False)["requirements"] if r["name"] == "Vardiya")
        assert req["status"] == "not_met" and req["source"] == "Genel şartlar"
    assert judge(first, kpss_year=None)["category"] == "POTANSİYEL OLARAK UYGUN"
    assert judge(first, kpss_year=2024)["category"] == "UYGUN DEĞİL"


def test_other_institution_general_bachelor_and_separate_thresholds():
    text = """XY-12: AŞÇI
Aşçılık sertifikasına sahip olmak. KPSS P94 en az 95 puan.
XY-10: MEMUR
Herhangi bir lisans programından mezun olmak (4001).
KPSS P3 en az 70 puan.
Ortak Şartlar
En az 2 yıl deneyim sahibi olmak."""
    cook, clerk = positions(text)
    assert judge(cook)["category"] == "UYGUN DEĞİL"
    assert judge(clerk, experience_years=3)["category"] == "UYGUN"
    assert judge(clerk, experience_state="none")["category"] == "UYGUN DEĞİL"
    assert clerk["sub_id"] == "7-code-xy-10"


def test_unresolved_conditions_do_not_reject_applicant():
    raw = """Genel şartlar
Tüm kadrolar için vardiyalı çalışmaya uygun olmak.
Özel şartlar
Pozisyonlar ve kadro kodu okunamadı.
KPSS P94 en az 99 puan. Aşçılık belgesine sahip olmak."""
    row, = positions(raw)
    assert row["description"] == raw
    result = judge(row)
    assert result["category"] == "POTANSİYEL OLARAK UYGUN"
    assert not result["failed_conditions"]
    assert any(r["name"] == "Kadro ayrımı" for r in result["requirements"])
    assert judge(row, accepts_shifts=False)["category"] == "UYGUN DEĞİL"


def test_scoped_table_notes_and_unrelated_attachment():
    doc = JobDocument(id=3, shared_requirements="Şoför kadrosu için sürücü belgesine sahip olmak.")
    other = JobDocument(id=4, shared_requirements="Aşçılık sertifikasına sahip olmak.")
    rows = [DocumentPosition(row_index=i, position_title=name, education_requirement="Lisans mezunu olmak.",
                             kpss_score_type="P3") for i, name in enumerate(["Memur", "Şoför"])]
    clerk, driver = decompose_job_positions(Job(id=5, title="Alım"), [doc, other], {3: rows})
    assert judge(clerk)["category"] == "UYGUN"
    assert "sürücü" in driver["description"]
    assert judge(driver)["category"] == "UYGUN DEĞİL"


def test_attachments_and_administrative_sections_are_not_roles():
    raw = """EK-1 - TEKNİK ÖZGEÇMİŞ
Lisans mezunu olmak.
EK-2 - TEKNİK ÖZGEÇMİŞ
KPSS P3 sınavından 70 puan almak.
Başvuru Şekli ve Yeri:
Lisans mezunu olmak.
Sözlü Sınav Tarihi ve Yeri:
KPSS puanı kullanılacaktır."""
    item, = positions(raw)
    assert not item.get("position_specific")


def test_unassigned_certificate_outside_table_is_not_grounds_for_rejection():
    doc = JobDocument(id=5, shared_requirements="Operatör belgesine sahip olmak.")
    rows = [DocumentPosition(row_index=i, position_title=name, education_requirement="4001")
            for i, name in enumerate(["Memur", "Hizmetli"])]
    for pos in decompose_job_positions(Job(id=5, title="Alım"), [doc], {5: rows}):
        result = judge(pos)
        assert result["category"] == "POTANSİYEL OLARAK UYGUN"
        assert not result["failed_conditions"]


def test_active_student_restriction_remains_visible_without_unrelated_certificates():
    first = positions(NOTICE.replace("1-GENEL ŞARTLAR", "1-GENEL ŞARTLAR\nAktif öğrenci olmamak.\n"))[0]
    result = judge(first)
    assert result["category"] == "POTANSİYEL OLARAK UYGUN"
    assert [r["name"] for r in result["requirements"] if r["status"] == "unknown"] == ["Öğrencilik"]

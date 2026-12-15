"""Genel lisans kadroları ve alternatif belgeli ilanlarda kaynaktan karara regresyonlar."""

import pytest

from backend.documents import _generic_table_positions
from backend.eligibility import build_candidate_profile, classify_public_job
from backend.kariyerkapisi import parse_listing_content
from backend.matching import decompose_job_positions
from backend.models import Job
from backend.sync import _apply_detail


def profile(**changes):
    base = dict(degree="Lisans", department="Bilgisayar Mühendisliği", kpss_year=2026,
                birth_date="1998-04-10", certificate_state="none", kpss_scores={"P3": 87.66, "P93": 99})
    return build_candidate_profile({**base, **changes})


def requirements(result):
    return {r["name"]: r for r in result["requirements"]}


# Kariyer Kapısı ILN00003003 ve HSK 27.11.2026 PDF'sindeki iki biçimin
# kısaltılmış örneği. Kurum adı kararı etkilememeli.
@pytest.mark.parametrize("colon", ["", ":"])
def test_narrative_alternatives_and_independent_score_checks(colon):
    text = f"""Özel Şartlar
Veri Hazırlama ve Kontrol İşletmeni{colon}
1-Fakülte/yüksekokulların bilgisayar bölümü, adalet yüksekokulu veya adalet ön lisans programından mezun olmak veya
en az lise mezunu olup kamu kurumunca düzenlenen daktilo ya da bilgisayar sertifikasına sahip olmak.
2-ÖSYM tarafından 2026 yılında yapılan Kamu Personel Seçme Sınavı (B) Grubundan; lisans mezunları KPSSP(3),
ön lisans mezunları KPSSP(93) ve lise mezunları KPSSP(94) puan türünden en az 70 puan almış olmak.
İstatistikçi{colon}
1-Fakültelerin ilgili bölümünden mezun olmak.
2-2026 KPSSP(3) puan türünden en az 90 puan almış olmak.
Genel Şartlar
1-36 yaşından gün almamış olmak (1 Ocak 1991 ve sonrası doğumlu olanlar).
II) Başvuru Süresi"""
    job = Job(id=5, title="Personel alımı")
    _apply_detail(job, {}, parse_listing_content(text))
    clerk, other = decompose_job_positions(job, [], {})
    assert "İstatistikçi" not in clerk["description"]
    assert "sertifika" not in other["description"]
    result = classify_public_job(clerk, profile())
    assert result["category"] == "UYGUN"
    assert result["kpss"]["score_types"] == ["P3"]
    assert requirements(result)["Alternatif belge"]["status"] == "informational"
    assert "bilgisayar bölümü" in requirements(result)["Eğitim"]["evidence"]
    assert requirements(result)["Yaş"]["status"] == "met"
    second = classify_public_job(other, profile())
    assert second["education"]["status"] == "unknown"
    assert second["kpss"]["minimum_score"] == 90
    assert second["category"] == "UYGUN DEĞİL"
    for fields, key, status in [
        ({"kpss_year": None}, "KPSS yılı", "unknown"),
        ({"kpss_year": 2024}, "KPSS yılı", "not_met"),
        ({"kpss_scores": {"P3": 69, "P93": 99}}, "KPSS", "not_met"),
        ({"birth_date": "1990-12-31"}, "Yaş", "not_met"),
        ({"birth_date": None}, "Yaş", "unknown"),
        ({"department": "Hukuk", "certificate_state": ""}, "Alternatif belge", "unknown"),
    ]:
        result = classify_public_job(clerk, profile(**fields))
        assert requirements(result)[key]["status"] == status
        assert result["category"] == ("UYGUN DEĞİL" if status == "not_met" else "POTANSİYEL OLARAK UYGUN")


@pytest.mark.parametrize("education", [
    "Herhangi bir lisans programından mezun olmak (4001).", "Lisans mezunu", "Lisans",
    "4001", "En az lisans mezunu olmak.", "Herhangi bir lisans bölümünden mezun olmak.",
])
def test_general_civil_service_table(education):
    rows, _ = _generic_table_positions([
        ["Kadro Ünvanı", "Kadro Adedi", "Niteliği", "KPSS Puan Türü", "KPSS Taban Puanı"],
        ["Memur", "4", education, "KPSSP(3)", "70"],
    ])
    row, = rows
    assert row["kpss_score_type"] == "P3"
    result = classify_public_job({**row, "position_specific": True, "position": "Memur",
                                  "description": "KPSS-2026 puanı kullanılacaktır."}, profile())
    assert result["category"] == "UYGUN"
    assert requirements(result)["KPSS yılı"]["status"] == "met"
    assert classify_public_job(row, profile(degree="Ön lisans"))["education"]["status"] == "not_met"


def test_specific_program_and_mandatory_certificate_still_apply():
    for text in ["Hukuk fakültesinden mezun olmak.",
                 "Herhangi bir lisans programından mezun olmak. Bilgisayar sertifikasına sahip olmak."]:
        assert classify_public_job({"title": "Memur", "description": text}, profile())["category"] == "UYGUN DEĞİL"
    text = "Bilgisayar Programcılığı ön lisans programından mezun olmak."
    assert classify_public_job({"description": text}, profile())["education"]["status"] != "met"


def test_repeated_general_education_rows_are_not_discarded_or_given_parent_conditions():
    from backend.models import DocumentPosition, JobDocument

    job = Job(id=1, title="Personel alımı", kpss_min_score=99, education_requirement="Hukuk",
              qualification_codes="4531")
    doc = JobDocument(id=2, title="Kadro tablosu", shared_requirements="2026 KPSS puanı geçerlidir.")
    rows = [
        DocumentPosition(row_index=i, position_title=title, education_requirement="4001",
                         qualification_codes="4001", kpss_score_type="P3", kpss_min_score=70 if i == 0 else None)
        for i, title in enumerate(["Memur", "Veznedar", "Büro Personeli", "Sekreter", "Veri Hazırlama İşletmeni"])
    ]
    positions = decompose_job_positions(job, [doc], {doc.id: rows})
    assert len(positions) == 5
    assert positions[1]["kpss_min_score"] is None
    assert all(classify_public_job(pos, profile())["category"] == "UYGUN" for pos in positions)


def test_general_code_does_not_clear_unverified_additional_code():
    result = classify_public_job({"title": "Memur", "qualification_codes": "4001, 6225"}, profile())
    assert result["education"]["status"] == "met"
    assert result["category"] == "POTANSİYEL OLARAK UYGUN"
    assert "6225" in result["reason"]

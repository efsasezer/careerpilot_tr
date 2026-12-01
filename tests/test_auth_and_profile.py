from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend import main
from backend.database import Base
from backend.models import CandidateProfile
from backend.schemas import ProfileUpdate


def test_profile_update_persists_all_fields_to_database():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        # Initial profile
        initial = CandidateProfile(
            id=1,
            degree="Lisans",
            department="Bilgisayar Mühendisliği",
            university="İstanbul Topkapı Üniversitesi",
            kpss_p3=87.60,
            accepts_shifts=True,
            preferred_locations="Türkiye geneli",
        )
        session.add(initial)
        session.commit()

        # Update profile
        update_data = ProfileUpdate(
            degree="Lisans",
            department="Yazılım Mühendisliği",
            university="Boğaziçi Üniversitesi",
            kpss_score_type="P3",
            kpss_p3=92.50,
            preferred_locations="Ankara, İstanbul",
            accepts_shifts=False,
            yds_score=85.0,
            age=25,
            driver_license=True,
            experience_years=3.0,
            has_internship=True,
            internship_description="Savunma sanayii stajı",
            certificates="AWS Certified Developer",
            programming_language_evidence="Python, TypeScript",
            skills="FastAPI, React",
            notes="Güncellenmiş aday profili",
        )

        result = main.update_profile(update_data, db=session)

        assert result.department == "Yazılım Mühendisliği"
        assert result.university == "Boğaziçi Üniversitesi"
        assert result.kpss_p3 == 92.50
        assert result.accepts_shifts is False
        assert result.experience_years == 3.0
        assert result.yds_score == 85.0
        assert result.driver_license is True
        assert result.preferred_locations == "Ankara, İstanbul"
        assert result.notes == "Güncellenmiş aday profili"

        # Verify from direct query
        db_profile = session.query(CandidateProfile).filter(CandidateProfile.id == 1).first()
        assert db_profile.department == "Yazılım Mühendisliği"
        assert db_profile.kpss_p3 == 92.50
        assert db_profile.yds_score == 85.0
        assert db_profile.certificates == "AWS Certified Developer"


def test_viewed_tracking_and_incremental_cache_refresh(monkeypatch):
    from backend import matching
    from backend.models import Job
    from backend.schemas import TrackingUpdate, VerificationUpdate

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        session.add(CandidateProfile(id=1, degree="Lisans", department="Bilgisayar Mühendisliği", kpss_p3=87.6))
        job = Job(
            id=1, sector="public", title="Test Uzman İlanı", organization="Test Kurumu",
            description="Tablo 1'de yer alan bölümlerden mezun olmak. KPSS P3 en az 70.",
            kpss_score_type="P3", kpss_min_score=70.0, is_employment=True,
        )
        session.add(job)
        session.commit()

        matching.invalidate_cache()
        initial = matching.build_matches(session, full=False)
        assert initial["jobs"][0]["viewed"] is False

        # İlan tam yeniden hesaplama olmadan önbellekte güncellenmeli
        calls = 0
        orig_build = matching._build_matches

        def counting_build(*args, **kwargs):
            nonlocal calls
            calls += 1
            return orig_build(*args, **kwargs)

        monkeypatch.setattr(matching, "_build_matches", counting_build)

        resp = main.update_tracking(1, TrackingUpdate(viewed=True, applied=True), db=session)
        assert resp["viewed"] is True
        assert resp["applied"] is True
        after_track = matching.build_matches(session, full=False)
        assert calls == 0
        assert after_track["jobs"][0]["viewed"] is True
        assert after_track["jobs"][0]["applied"] is True

        main.set_verification(1, VerificationUpdate(decision="eligible"), db=session)
        after_verify = matching.build_matches(session, full=False)
        assert calls == 0
        assert after_verify["jobs"][0]["category"] == "UYGUN"

        main.clear_verification(1, db=session)
        after_clear = matching.build_matches(session, full=False)
        assert calls == 0
        assert after_clear["jobs"][0]["verification"] is None
        assert after_clear["jobs"][0]["category"] == after_clear["jobs"][0]["system_category"]

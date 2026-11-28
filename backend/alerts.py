"""Uygulama açıldığında en üstte gösterilen uyarılar.

Kullanıcı her başvurusunu tek tek kontrol edemez; bu yüzden başvurduğu ilanlarla ilgili şu durumlar
tek listede, önem sırasıyla çıkarılır:

- Kariyer Kapısı hesabından aktarılan bir başvurunun durumu/sonucu değişti (ya da ilk kez aktarıldı)
- Başvurulan ilanın sonuç tarihi BUGÜN
- Sonuç tarihi geçti ve kullanıcı sonuca baktığını işaretlemedi
- Kurumun resmî sitesinde (olası) sonuç duyurusu bulundu: ne zaman yayımlandı, ne zaman fark edildi
- Sınav / mülakat bugün ya da birkaç gün içinde
- Kaydedilen ya da uygun görünen bir ilanın başvurusu bugün açılıyor
- Kariyer Kapısı aktarımı uzun süredir yapılmadı: başvuru durumları güncel olmayabilir

Hiçbir uyarı tahmine dayanmaz: tarihler ilan metninden çıkarılmış ve kanıt cümlesiyle saklanmış
olaylardan, durumlar kullanıcının kendi hesabından aktarılan kayıtlardan gelir.
"""

from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import clock, kk_account
from .matching import build_matches, job_summaries
from .models import AccountApplication, JobEvent, ResultAnnouncement, UserJobState

OVERDUE_DAYS = 120  # bu kadar eski sonuç tarihleri için artık uyarı üretilmez
EXAM_AHEAD_DAYS = 3
_ORDER = {"account_change": 0, "result_today": 1, "result_found": 2, "exam_soon": 3, "result_overdue": 4, "opening_today": 5, "import_stale": 6}


def _day(value: date) -> str:
    return f"{value:%d.%m.%Y}"


def build_alerts(db: Session, today: date | None = None) -> list[dict]:
    today = today or clock.today()
    matches = build_matches(db, full=False, today=today)
    summaries = {item["job_id"]: item for item in job_summaries(matches)}
    # Bir ilanın olayları kaynak kopyalarından birine bağlı olabilir: her kopya asıl kayda eşlenir.
    owner: dict[int, int] = {}
    starts: dict[int, str | None] = {}
    for item in matches["jobs"]:
        for source in item["sources"]:
            owner[source["job_id"]] = item["parent_job_id"]
        starts[item["parent_job_id"]] = item["application_start"]
    states = {state.job_id: state for state in db.scalars(select(UserJobState)).all()}

    def state_of(job_id: int):
        return states.get(job_id) or next((states[copy] for copy, primary in owner.items() if primary == job_id and copy in states), None)

    def name(summary: dict) -> str:
        return f"{summary['organization']} — {summary['title']}"

    alerts: list[dict] = []

    def add(kind: str, severity: str, title: str, detail: str, *, job_id=None, record_id=None, when=None, url="", action=""):
        alerts.append({
            "key": f"{kind}:{job_id or ''}:{record_id or ''}:{when or ''}", "kind": kind, "severity": severity, "title": title,
            "detail": detail, "job_id": job_id, "record_id": record_id, "date": when, "url": url, "action": action,
        })

    # 1. Hesaptan aktarılan başvurularda yeni / değişen durum
    account_rows = db.scalars(select(AccountApplication)).all()
    for row in account_rows:
        if row.acknowledged_at is not None:
            continue
        subject = " — ".join(part for part in (row.organization, row.position or row.title) if part)
        changed = bool(row.previous_status or row.previous_result)
        noticed = f" (fark edildi: {row.changed_at:%d.%m.%Y %H:%M})" if row.changed_at else ""
        add(
            "account_change", "high",
            f"{subject}: durum değişti" if changed else f"Kariyer Kapısı'ndan aktarıldı: {subject}",
            kk_account.change_text(row) + noticed, job_id=row.job_id, record_id=row.id,
            when=row.changed_at.date().isoformat() if row.changed_at else None, action="acknowledge",
        )

    applied = {job_id: summary for job_id, summary in summaries.items() if summary["applied"]}

    # 2-3-5. Başvurulan ilanların sonuç ve sınav tarihleri
    events = db.scalars(select(JobEvent).where(
        JobEvent.deleted.is_(False), JobEvent.event_date >= today - timedelta(days=OVERDUE_DAYS),
        JobEvent.event_date <= today + timedelta(days=EXAM_AHEAD_DAYS),
    ).order_by(JobEvent.event_date)).all()
    overdue: dict[int, JobEvent] = {}
    for event in events:
        job_id = owner.get(event.job_id)
        summary = applied.get(job_id)
        if summary is None:
            continue
        label = event.title or {"result": "Sonuç açıklaması", "exam": "Sınav", "interview": "Mülakat"}.get(event.kind, "")
        evidence = " ".join((event.evidence or "").split())[:260]
        if event.kind == "result" and event.event_date == today:
            add("result_today", "high", f"Sonuç bugün açıklanacak: {name(summary)}",
                f"{label} — {_day(event.event_date)}. İlandaki ifade: “{evidence}”" if evidence else f"{label} — {_day(event.event_date)}",
                job_id=job_id, when=today.isoformat(), url=event.url or "", action="result_seen")
        elif event.kind == "result" and event.event_date < today:
            overdue[job_id] = event  # tarihe göre sıralı: en son geçen sonuç tarihi kalır
        elif event.kind in ("exam", "interview") and today <= event.event_date:
            days = (event.event_date - today).days
            when = "bugün" if days == 0 else "yarın" if days == 1 else f"{days} gün sonra"
            add("exam_soon", "high" if days <= 1 else "medium", f"{label or 'Sınav'} {when}: {name(summary)}",
                f"{_day(event.event_date)}{' ' + event.event_time if event.event_time else ''}" + (f" · “{evidence}”" if evidence else ""),
                job_id=job_id, when=event.event_date.isoformat(), url=event.url or "")
    for job_id, event in overdue.items():
        summary, state = applied[job_id], state_of(job_id)
        if summary["stage"] in ("won", "lost"):
            continue
        if state and state.result_seen_at and state.result_seen_at.date() >= event.event_date:
            continue
        evidence = " ".join((event.evidence or "").split())[:260]
        add("result_overdue", "medium", f"Sonuç tarihi geçti, kontrol et: {name(summary)}",
            f"İlana göre sonuç {_day(event.event_date)} tarihinde açıklanacaktı ({(today - event.event_date).days} gün önce)."
            + (f" İlandaki ifade: “{evidence}”" if evidence else ""),
            job_id=job_id, when=event.event_date.isoformat(), url=event.url or "", action="result_seen")

    # 4. Resmî sitede bulunan sonuç duyuruları
    for row in db.scalars(select(ResultAnnouncement).where(ResultAnnouncement.user_decision != "rejected")
                          .order_by(ResultAnnouncement.found_at.desc())).all():
        job_id = owner.get(row.job_id)
        summary = applied.get(job_id)
        if summary is None or summary["stage"] in ("won", "lost"):
            continue
        state = state_of(job_id)
        if state and state.result_seen_at and state.result_seen_at >= row.found_at:
            continue
        sure = row.match_status == "matched" or row.user_decision == "confirmed"
        published = f"Yayım tarihi: {_day(row.published_date)}" if row.published_date else "Yayım tarihi sayfada yazmıyor"
        add("result_found", "high" if sure else "medium",
            (f"Sonuç duyurusu yayımlandı: {name(summary)}" if sure else f"Olası sonuç duyurusu — eşleşmeyi doğrula: {name(summary)}"),
            f"{row.title} · {published} · Fark edildi: {row.found_at:%d.%m.%Y %H:%M}",
            job_id=job_id, record_id=row.id, when=(row.published_date or row.found_at.date()).isoformat(), url=row.url, action="result_seen")

    # 5b. Hesaptan aktarılan sınav kayıtları
    for row in account_rows:
        if row.section == "exams" and row.exam_date and today <= row.exam_date <= today + timedelta(days=EXAM_AHEAD_DAYS):
            days = (row.exam_date - today).days
            when = "bugün" if days == 0 else "yarın" if days == 1 else f"{days} gün sonra"
            add("exam_soon", "high" if days <= 1 else "medium", f"Sınav {when} (Kariyer Kapısı hesabın): {row.organization}",
                f"{row.title} · {_day(row.exam_date)}{' ' + row.exam_time if row.exam_time else ''}{' · ' + row.exam_place if row.exam_place else ''}",
                job_id=row.job_id, record_id=row.id, when=row.exam_date.isoformat())

    # 6. Başvurusu bugün açılan ilanlar (kaydedilenler ve elenmemiş olanlar)
    for job_id, summary in summaries.items():
        if starts.get(job_id) == today.isoformat() and not summary["hidden"] and not summary["applied"] and (
            summary["saved"] or summary["category"] != "UYGUN DEĞİL"
        ):
            add("opening_today", "medium", f"Başvuru bugün açılıyor: {name(summary)}",
                f"Son başvuru: {summary['application_deadline'] or 'ilanda belirtilmemiş'}", job_id=job_id, when=today.isoformat())

    # 7. Hesap aktarımı güncel mi?
    has_applications = bool(applied) or any(row.section == "applications" for row in account_rows)
    age = kk_account.days_since_import(db, today)
    if has_applications and age is None:
        add("import_stale", "medium", "Kariyer Kapısı aktarımı hiç yapılmadı",
            "Başvurularının güncel durumu (sıralamaya girdi/giremedi, sınava çağrıldı) yalnızca hesabından aktarılınca görülebilir. "
            "“Kariyer Kapısı hesabım” sayfasından aktar.", action="import")
    elif has_applications and age >= kk_account.STALE_AFTER_DAYS:
        add("import_stale", "medium", f"Son Kariyer Kapısı aktarımından beri {age} gün geçti, tekrar aktar",
            "Aktarılan başvuru durumları o günden kalma; güncel olmayabilir. e-Devlet girişi her seferinde gerektiği için aktarım kendiliğinden yinelenemez.",
            action="import")

    alerts.sort(key=lambda item: (_ORDER[item["kind"]], item["severity"] != "high", item["date"] or ""))
    return alerts

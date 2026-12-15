"""Kayıtlı ilanları aday profiliyle eşleştirip API ve bildirimler için hazırlar."""

from __future__ import annotations

from . import clock
from datetime import date
from hashlib import sha256
import json
import re
from types import SimpleNamespace
import threading

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .documents import describe_parse_report
from .eligibility import (
    ANY_PROGRAM_CODES,
    _extract_kpss_types,
    _extract_kpss_minimum,
    _sentences,
    reflow_text,
    build_candidate_profile,
    classify_public_job,
    detect_application_status,
    detect_recruitment_method,
    normalize_text,
)
from .models import (
    CandidateProfile, DocumentPosition, Job, JobDocument, JobDocumentScan, JobEvent, SourceListing,
    UserJobState, UserVerification, tracking_of,
)
from .position_sections import coded_blocks, common_lines, shared_for_position, table_notes, unresolved_scope
from .sync import _role_words, organization_key

# DEĞERLENDİRİLEMEDİ: ilan ya da eki okunamadığı için uygunluk kararı verilemedi (doğrulanmalı ile karıştırılmaz).
CATEGORY_ORDER = {"UYGUN": 0, "POTANSİYEL OLARAK UYGUN": 1, "DEĞERLENDİRİLEMEDİ": 2, "UYGUN DEĞİL": 3}
CITIES = (
    "adana", "adiyaman", "afyonkarahisar", "agri", "aksaray", "amasya", "ankara", "antalya", "ardahan", "artvin",
    "aydin", "balikesir", "bartin", "batman", "bayburt", "bilecik", "bingol", "bitlis", "bolu", "burdur", "bursa",
    "canakkale", "cankiri", "corum", "denizli", "diyarbakir", "duzce", "edirne", "elazig", "erzincan", "erzurum",
    "eskisehir", "gaziantep", "giresun", "gumushane", "hakkari", "hatay", "igdir", "isparta", "istanbul", "izmir",
    "kahramanmaras", "karabuk", "karaman", "kars", "kastamonu", "kayseri", "kilis", "kirikkale", "kirklareli",
    "kirsehir", "kocaeli", "konya", "kutahya", "malatya", "manisa", "mardin", "mersin", "mugla", "mus", "nevsehir",
    "nigde", "ordu", "osmaniye", "rize", "sakarya", "samsun", "sanliurfa", "siirt", "sinop", "sirnak", "sivas",
    "tekirdag", "tokat", "trabzon", "tunceli", "usak", "van", "yalova", "yozgat", "zonguldak",
)


def _preferred_cities(profile: dict) -> list[str]:
    text = normalize_text(profile.get("preferred_locations") or "")
    if not text.strip() or "turkiye geneli" in text or "tum" in text.split() or "fark etmez" in text:
        return []
    return [part.strip() for part in re.split(r"[,;/\n]", text) if part.strip()]


def location_match(preferred: list[str], *texts: str) -> bool | None:
    """True: tercih edilen şehirde, False: başka şehirde, None: şehir bilinmiyor/tercih yok."""
    if not preferred:
        return None
    haystack = normalize_text(" ".join(text or "" for text in texts))
    if any(re.search(rf"(?<![a-z]){re.escape(city)}(?![a-z])", haystack) for city in preferred):
        return True
    known = any(re.search(rf"(?<![a-z]){city}(?![a-z])", haystack) for city in CITIES)
    return False if known else None


def _base_position(job: Job) -> dict:
    title = job.title or ""
    return {
        "sub_id": str(job.id),
        "parent_id": job.id,
        "organization": job.organization or "Kurum belirtilmemiş",
        "title": title,
        "position": title.split(" - ")[-1] if " - " in title else title,
        "quota": job.quota or None,
        "city": job.city or None,
        "kpss_score_type": job.kpss_score_type or "",
        "kpss_min_score": job.kpss_min_score,
        "education_requirement": job.education_requirement or "",
        "qualification_codes": job.qualification_codes or "",
        "description": job.description or "",
        "source_url": job.source_url or None,
        "source_name": job.source_name or "Kaynak belirtilmemiş",
        "application_start": job.application_start,
        "application_deadline": job.application_deadline,
        "recruitment_method": job.recruitment_method or detect_recruitment_method(title, job.description or ""),
        "employment_type": job.employment_type or "",
    }


def _coded_positions(job, base):
    result = []
    for code, header, name, own, shared in coded_blocks(base["description"]):
        quota = re.search(r"\((\d+)\s*kişi\)", name, re.I)
        title = f"{header} — {name}"
        clauses = [(line, normalize_text(line)) for line in _sentences(reflow_text(own))]
        education = "\n".join(line for line, norm in clauses if "mezun" in norm and "kpss" not in norm)
        result.append({
            **base,
            "sub_id": f"{job.id}-code-{code}",
            "title": f"{job.title} — {title}",
            "position": title[:200],
            "quota": quota[1] if quota else None,
            "position_specific": True,
            "education_requirement": education,
            "qualification_codes": "",
            "kpss_score_type": "/".join(_extract_kpss_types({}, clauses)),
            "kpss_min_score": _extract_kpss_minimum({}, clauses),
            "description": "\n".join(filter(None, (own, shared))),
            "scope_uncertain": not own,
            "segments": [
                {"label": f"Kadroya özel şartlar: {header}", "text": own, "url": base["source_url"]},
                {"label": "Genel şartlar", "text": shared, "url": base["source_url"]},
            ],
        })
    return result


def decompose_job_positions(job: Job, documents: list[JobDocument], positions_by_document: dict) -> list[dict]:
    """Belgedeki kadro tablosu varsa her satırı ayrı pozisyon olarak döndürür."""
    base = _base_position(job)
    rows = _repair_rows([
        (document, position)
        for document in documents
        for position in positions_by_document.get(document.id, [])
    ])
    # Güvenlik: farklı unvanlı satırların hepsi aynı nitelik metnini taşıyorsa veya
    # satırların hiçbiri gerçek öğrenim/nitelik metni içermiyorsa (ör. il/birim dağılım matrisi)
    # önce metindeki kadro başlıkları denenir. Belirsiz özel şartlar ortak sayılmaz.
    requirement_texts = {normalize_text(row.education_requirement) for _, row in rows if row.education_requirement}
    titles = {normalize_text(row.position_title) for _, row in rows}
    # Aynı genel lisans koşulunun birçok satırda yinelenmesi tablo hatası değildir.
    all_general = bool(rows) and all(
        (row.education_requirement or "").strip() in ANY_PROGRAM_CODES
        or set(re.findall(r"\b\d{4}\b", row.qualification_codes or "")) & ANY_PROGRAM_CODES.keys()
        or re.fullmatch(r"(?:herhangi bir )?lisans(?: (?:programindan|bolumunden))? mezun(?:u)?(?: olmak)?[.,]?",
                        normalize_text(row.education_requirement).strip())
        for _, row in rows
    )
    if not all_general and len(rows) >= 3 and len(requirement_texts) == 1 and len(titles) > 1:
        rows = []
        base["table_unreliable"] = True
    elif not all_general and len(rows) >= 5:
        real_edu = [
            row.education_requirement for _, row in rows
            if row.education_requirement and len(row.education_requirement.strip()) >= 8
            and not re.fullmatch(
                r"[-–—\d.\s]+|kpss\s*p\d{1,3}|lisans|on\s*lisans|ortaogretim",
                normalize_text(row.education_requirement),
            )
        ]
        if not real_edu:
            rows = []
            base["table_unreliable"] = True

    if not rows:
        # Kadro tablosu ayrıştırılamadıysa ek belgelerin metni de değerlendirmeye katılır.
        extra = [
            document.extracted_text for document in documents
            if document.extracted_text and document.status != "obsolete" and document.extracted_text[:200] not in base["description"]
        ]
        if extra:
            base["description"] = "\n".join(filter(None, (base["description"], *extra)))[:120_000]
        narrative = (_coded_positions(job, base) or _decompose_narrative_positions(job, base)
                     or _decompose_group_blocks(job, base))
        if narrative:
            return narrative
        if base.get("table_unreliable") or unresolved_scope(base["description"]):
            shared = shared_for_position(common_lines(base["description"].splitlines()), "")
            base.update(scope_uncertain=True, scoped_description=shared, education_requirement="", qualification_codes="",
                        kpss_score_type="", kpss_min_score=None)
        return [base]

    # Birden çok satırda ilanın özetinden alınan ilk bölüm, kod veya taban
    # diğerlerine ait değildir. Ortak koşullar shared_text içinde değerlendirilir.
    single = len(rows) == 1
    common = common_lines(base["description"].splitlines())
    scoped_cache = {}
    # Aynı tablo iki ayrı ekte yer alıyorsa satırlar bir kez sayılır; aynı belgedeki
    # nitelikleri aynı iki kadro (ör. farklı dereceler) ise ayrı kadrolardır.
    result, seen = [], {}
    for document, row in rows:
        title = row.position_title or row.education_requirement or "Kadro satırı"
        conditions = row_conditions(row)
        cache_key = (document.id, title)
        if cache_key not in scoped_cache:
            # Başka ekin tablo dışı metni bu tablonun genel şartı değildir.
            outside, uncertain = table_notes(document.shared_requirements or "", document.extracted_text or "", title)
            shared_text = shared_for_position("\n".join((common, outside)), title)
            shared_clauses = [(line, normalize_text(line)) for line in _sentences(reflow_text(shared_text))]
            scoped_cache[cache_key] = (shared_text, "/".join(_extract_kpss_types({}, shared_clauses)),
                                       _extract_kpss_minimum({}, shared_clauses), uncertain)
        shared_text, common_types, common_minimum, uncertain = scoped_cache[cache_key]
        key = normalize_text("|".join((
            title, row.education_requirement or "", row.quota or "", row.kpss_score_type or "",
            str(row.kpss_min_score), row.city or "", row.qualification_codes or "", conditions,
        )))
        if seen.setdefault(key, document.id) != document.id:
            continue
        result.append({
            **base,
            "sub_id": f"{job.id}-document-{document.id}-{row.row_index}",
            "title": f"{job.title} — {title}",
            "position": title[:200],
            "quota": row.quota or job.quota or None,
            "city": row.city or job.city or None,
            # "Lisans için P3, ön lisans için P93" diyen ilanda satırın düzeyi puan türünü belirler.
            "kpss_score_type": _infer_row_kpss_type(
                row.kpss_score_type or common_types or (job.kpss_score_type if single else "") or "", title,
                " ".join(filter(None, (row.education_requirement, row.requirements_text))),
            ),
            "kpss_min_score": row.kpss_min_score if row.kpss_min_score is not None else (job.kpss_min_score if single else common_minimum),
            "education_requirement": row.education_requirement or (job.education_requirement if single else "") or "",
            "qualification_codes": row.qualification_codes or (job.qualification_codes if single else "") or "",
            # Satırın kendi şartları + bütün pozisyonlar için ortak şartlar; diğer satırların
            # bölümleri bu pozisyona karışmasın diye ilanın tam metni eklenmez.
            "description": "\n".join(filter(None, (row.requirements_text, conditions, shared_text))),
            "row_conditions": conditions,
            "shared_uncertain": uncertain,
            "segments": [
                {"label": f"Kadro tablosu, {row.row_index}. satır ({document.title or 'resmî ilan metni'})",
                 "text": "\n".join(filter(None, (row.requirements_text, conditions, row.education_requirement))), "url": document.document_url},
                {"label": "Belgedeki ortak şartlar (tablo dışı metin)", "text": shared_text},
            ],
            "position_specific": bool(row.education_requirement),
            "source_document_id": document.id,
            "basis": {"document_title": document.title or "Resmî ilan metni", "document_url": document.document_url, "table_row": row.row_index},
            "written_exam_invite_text": row.written_exam_invite_text,
            "written_exam_invite_count": row.written_exam_invite_count,
        })
    return result


_LEVEL_ONLY = re.compile(r"(?:lisans|on\s*lisans|onlisans|ortaogretim|lise|ilkogretim)")
_CALENDAR_CELL = re.compile(r"^(?:ilan tarihi|son basvuru tarihi|basvuru (?:baslangic|bitis)\w*|on degerlendirme|nihai degerlendirme|giris sinavi|sinav tarihi|sonuc)")
_DATE_ONLY = re.compile(r"^\d{1,2}[./]\d{1,2}[./]\d{4}$")


def _repair_rows(rows: list) -> list:
    """Kayıtlı tablo satırlarındaki bilinen okuma kusurlarını (veritabanına dokunmadan) düzeltir.

    * Takvim tablosunun satırları ("İlan Tarihi | 09.11.2026") kadro değildir.
    * "BİRİM | ADET" biçimindeki satır, bir önceki kadronun başka birimdeki kontenjanıdır.
    * Öğrenim sütununa yalnızca düzey ("LİSANS") düşmüşse asıl bölüm şartı yandaki hücrededir.
    * Unvan sütunu tanınmadıysa ("Çalıştırılacağı Hizmet Türü") unvan ilk hücrededir.
    * Aynı bölüm satırı iki tabloda (kontenjan tablosu + KPSS tablosu) geçiyorsa tek kadrodur.
    """
    repaired = []
    for document, row in rows:
        try:
            cells = json.loads(row.raw_cells or "{}")
        except ValueError:
            cells = {}
        values = [" ".join(str(cells[key] or "").split()) for key in sorted(cells, key=lambda k: int(k) if str(k).isdigit() else 0)]
        filled = [value for value in values if value]
        title = (row.position_title or "").strip()
        education = (row.education_requirement or "").strip()
        requirements_text = row.requirements_text or ""
        if _DATE_ONLY.match(title) or (filled and _CALENDAR_CELL.match(normalize_text(filled[0]))):
            continue
        previous = repaired[-1] if repaired and repaired[-1][0].id == document.id else None
        if previous and not education and len(filled) == 2 and filled[1].isdigit() and not re.search(r"mezun|lisans", normalize_text(filled[0])):
            unit = filled[0]
            if normalize_text(unit) not in normalize_text(previous[1].city or ""):
                previous[1].city = ", ".join(filter(None, (previous[1].city, unit)))[:300]
            continue
        if education and _LEVEL_ONLY.fullmatch(" ".join(normalize_text(education).split())):
            detail = max((value for value in values if "mezun" in normalize_text(value)), key=len, default="")
            if detail:
                requirements_text = " ".join(filter(None, (education, detail)))
                education = f"{education} {detail}"
        if not education:
            # "UZMAN PERSONEL - 3 (İktisat, İşletme, … Lisans Programları)": bölüm listesi unvanın parantezindedir.
            listed = re.search(r"\(([^()]{8,400}?(?:ön\s*)?lisans\s+program\w*)\)\s*$", " ".join(title.split()), re.I)
            if listed:
                education = requirements_text = listed.group(1)
        first = values[0] if values else ""
        if first and education and normalize_text(title) and normalize_text(education).startswith(normalize_text(title)) \
                and normalize_text(first) not in normalize_text(education) and len(first) <= 120 and re.search(r"[^\W\d]{3}", first):
            title = first
        repaired.append((document, SimpleNamespace(
            row_index=row.row_index, position_title=title, education_requirement=education, quota=row.quota,
            kpss_score_type=row.kpss_score_type, kpss_min_score=row.kpss_min_score, city=row.city,
            qualification_codes=row.qualification_codes, requirements_text=requirements_text, raw_cells=row.raw_cells,
            written_exam_invite_text=row.written_exam_invite_text, written_exam_invite_count=row.written_exam_invite_count,
        )))
    # Aynı belgede aynı unvan + aynı bölüm iki tabloda geçiyorsa ve biri puan türünü, diğeri kontenjanı taşıyorsa birleştirilir.
    merged = []
    for document, row in repaired:
        title, education = normalize_text(row.position_title), normalize_text(row.education_requirement)
        kept = next((other for doc, other in merged if doc.id == document.id and education
                     and normalize_text(other.position_title) == title
                     and bool(other.kpss_score_type) != bool(row.kpss_score_type)
                     and (normalize_text(other.education_requirement).startswith(education)
                          or education.startswith(normalize_text(other.education_requirement)))), None)
        if kept is not None:
            kept.kpss_score_type = kept.kpss_score_type or row.kpss_score_type
            kept.kpss_min_score = kept.kpss_min_score if kept.kpss_min_score is not None else row.kpss_min_score
            kept.quota = kept.quota or row.quota
            continue
        merged.append((document, row))
    return merged


_SPECIAL_START = re.compile(r"^(?:(?:[a-z]|\d+)[.)-]\s*)?(?:ozel sartlar|ilan edilen pozisyonlar ve aranan nitelikler|pozisyon\w*\s+iliskin\s+ozel\s+sartlar|aranan nitelik\w*)\s*:?$")
_SPECIAL_END = re.compile(
    r"^(?:[c-z]\)\s*(?:basvuru|sinav|degerlendirme|itiraz|duyuru|sozlu)|ek\s*-\s*1(?:/[a-z])?\b|20\d{2}\s+yili\s+4/b)"
)
_TOP_NUM_POS = re.compile(r"^\s*(\d{1,2})\s*[-–.)]\s*([A-ZÇĞİÖŞÜ][A-ZÇĞİÖŞÜ0-9\s/()\-]{2,80}?)\s*:?\s*$")
_TOP_NUM_POS_MIXED = re.compile(
    r"^\s*(\d{1,2})\s*[-–.)]\s*([A-ZÇĞİÖŞÜ][A-ZÇĞİÖŞÜ0-9\s/\-]{2,70}?(?:\s*\([^)\n]{2,40}\))?)\s*:?\s*$"
)


_TR_LOWER = str.maketrans({"I": "ı", "İ": "i"})


def _tr_title(text: str) -> str:
    """Büyük harfli unvanı Türkçe kurallarla baş harfi büyük yazar ("ARŞİV UZMANI" -> "Arşiv Uzmanı").

    `str.title()` "İ" harfini noktalı birleşik karaktere, "I" harfini "i"ye çevirir ("Arşi̇v Uzmani").
    Parantez içindeki açıklama olduğu gibi bırakılır.
    """
    def word(match):
        value = match.group(0)
        if value != value.upper():
            return value
        return value[0] + value[1:].translate(_TR_LOWER).lower()
    head, bracket, tail = text.partition("(")
    titled = re.sub(r"[^\W\d_]+", word, head)
    return re.sub(r"(?<=\s)(Ve|Veya|İle)(?=\s)", lambda match: match.group(1).translate(_TR_LOWER).lower(), titled) + bracket + tail


def _top_heading(line: str):
    """Numaralı unvan başlığı ("3-PROGRAMCI:"). Unvan büyük harfle yazılır; parantez içindeki
    açıklama küçük harf içerebilir ("13-KORUMA VE GÜVENLİK GÖREVLİSİ (Silahlı):"). Parantez dışı
    küçük harf içeren satırlar ("1- Lise ve dengi okul mezunu olmak,") başlık değildir."""
    match = _TOP_NUM_POS.match(line)
    if match and line == line.upper():
        return match
    match = _TOP_NUM_POS_MIXED.match(line)
    if match:
        outside = re.sub(r"\([^)]*\)", "", match.group(2))
        if outside == outside.upper() and re.search(r"[A-ZÇĞİÖŞÜ]{3}", outside):
            return match
    return None


_SUB_POS = re.compile(
    r"^(?![a-zçğıöşü]\))(?!(?:genel|ortak|ozel|basvuru)\s+sart)[A-ZÇĞİÖŞÜ][A-Za-zÇĞİÖŞÜçğıöşü0-9\s/()\-–]{2,85}:\s*$"
)


def _infer_row_kpss_type(base_kpss: str, title: str, own_text: str) -> str:
    """Pozisyon metni yalnızca ön lisans veya ortaöğretim düzeyi belirtiyorsa KPSS puan türünü daraltır."""
    available = set(re.findall(r"P\d{1,3}", (base_kpss or "").upper()))
    if len(available) <= 1:
        return base_kpss
    norm = normalize_text(f"{title} {own_text}")
    title_norm = re.sub(r"\b(?:on\s*lisans|yuksek\s*lisans)\b", "", normalize_text(title))
    norm_no_on = re.sub(r"\b(?:on\s*lisans|yuksek\s*lisans)\b", "", norm)
    if re.search(r"\blisans\b", norm_no_on) and re.search(r"\bon\s*lisans\b", norm):
        return base_kpss
    if any(w in norm for w in ("on lisans", "onlisans", "meslek yuksek", "iki yillik")) and not re.search(r"\blisans\b", title_norm):
        if "P93" in available:
            return "P93"
    if any(w in norm for w in ("ortaogretim", "lise ve dengi")) and not re.search(r"\blisans\b", norm_no_on):
        if "P94" in available:
            return "P94"
    if re.search(r"\blisans\b|fakulte|dort yillik", norm_no_on):
        if "P3" in available:
            return "P3"
    return base_kpss


def _split_sub_positions(parent_title: str, lines: list[str]) -> list[tuple[str, str, list[str]]]:
    """Bir üst başlık altında birden fazla alt unvan (Mühendis (Bilgisayar): vb.) varsa ayırır."""
    shared: list[str] = []
    subs: list[tuple[str, list[str]]] = []
    current_name: str | None = None
    current_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        norm = normalize_text(stripped)
        if _SUB_POS.match(stripped) and not any(v in norm for v in ("olmak", "gerekmek", "aranir", "sartlari")):
            if current_name is not None:
                subs.append((current_name, current_lines))
            current_name = stripped.rstrip(": ").strip()
            current_lines = []
        elif current_name is None:
            shared.append(stripped)
        else:
            current_lines.append(stripped)
    if current_name is not None:
        subs.append((current_name, current_lines))
    if len(subs) < 2:
        return [(parent_title, "", [line.strip() for line in lines if line.strip()])]

    shared_text = "\n".join(shared)
    parent_norm = normalize_text(parent_title)
    out = []
    for sub_name, sub_lines in subs:
        sub_norm = normalize_text(sub_name)
        if parent_norm in sub_norm or any(w in sub_norm for w in ("muhendis", "tekniker", "teknisyen", "destek personeli", "diger teknik")):
            display = sub_name
        else:
            cleaned_sub = re.sub(r"\s+[İi]çin$", "", sub_name, flags=re.I).strip()
            display = f"{parent_title} ({cleaned_sub})"
        out.append((display, shared_text, sub_lines))
    return out


def _decompose_narrative_positions(job: Job, base: dict) -> list[dict]:
    """Özel şartlar bölümünde pozisyonlar numaralı başlıklarla anlatılmışsa (tablosuz) her birini ayırır."""
    text = base.get("description") or ""
    lines = text.splitlines()
    start_idx = next((i for i, line in enumerate(lines) if _SPECIAL_START.match(normalize_text(line).strip())), None)
    if start_idx is None:
        # Özel şartlar başlığı yoksa ayrı satırdaki en az iki unvanı ara.
        if sum(bool(_SUB_POS.fullmatch(line.strip())) for line in lines) < 2:
            return []
        start_idx = -1
    end_idx = next(
        (i for i in range(start_idx + 1, len(lines)) if _SPECIAL_END.match(normalize_text(lines[i]).strip())),
        len(lines),
    )
    special_lines = lines[start_idx + 1:end_idx]
    # Ortak şartlar, özel şartların ardından da gelebilir. Son kadroya bağlama.
    general = ""
    boundary = next((i for i, line in enumerate(special_lines)
                     if re.fullmatch(r"(?:genel|ortak) sartlar\s*:?", normalize_text(line.strip()))), None)
    if boundary is not None:
        tail = special_lines[boundary + 1:]
        stop = next((i for i, line in enumerate(tail)
                     if re.match(r"^\s*(?:[IVX]+|[A-ZÇĞİÖŞÜ])[.)-]\s*\w", line)), len(tail))
        general = "\n".join(tail[:stop])
        special_lines = special_lines[:boundary]
    top_blocks: list[tuple[str, list[str]]] = []
    cur_title: str | None = None
    cur_lines: list[str] = []
    for line in special_lines:
        match = _top_heading(line)
        if match:
            if cur_title is not None:
                top_blocks.append((cur_title, cur_lines))
            raw_title = " ".join(match.group(2).split()).strip(" -:")
            cur_title = _tr_title(raw_title)
            cur_lines = []
        elif cur_title is not None:
            cur_lines.append(line)
    if cur_title is not None:
        top_blocks.append((cur_title, cur_lines))

    expanded = []
    if not top_blocks:
        # HTML'de başlığın sonundaki iki nokta düşebilir. Takip eden
        # numaralı ilk madde ikinci bir başlık işaretidir.
        blocks = [line.strip() for line in special_lines if line.strip()]
        for i, line in enumerate(blocks[:-1]):
            if _SUB_POS.fullmatch(line + ":") and re.match(r"1\s*[-.)]", blocks[i + 1]):
                blocks[i] += ":"
        expanded = _split_sub_positions("", blocks)
        if any(not name or not re.search(r"mezun|ogrenim|kpss|sertifika|belgesine sahip", normalize_text(" ".join(block)))
               for name, _, block in expanded):
            return []
    else:
        for top_title, block_lines in top_blocks:
            expanded.extend(_split_sub_positions(top_title, block_lines))
    # Takvim, sınav ve belge başlıkları unvan değildir.
    if any(re.search(r"\b(?:sinav|basvuru|belgeler|sonuc|takvim|iletisim|duyuru)\w*\b",
                     normalize_text(name)) for name, _, _ in expanded):
        return []
    if len(expanded) < 2:
        return []

    preamble = "\n".join(line.strip() for line in lines[:max(0, start_idx)] if line.strip())
    has_local_scores = any("kpss" in normalize_text(" ".join(block)) for _, _, block in expanded)
    results: list[dict] = []
    for index, (pos_title, group_shared, own_lines) in enumerate(expanded, 1):
        own_text = "\n".join(own_lines).strip()
        if not own_text:
            continue
        clauses = [(line, normalize_text(line)) for line in _sentences(reflow_text(own_text))]
        own_types = _extract_kpss_types({}, clauses)
        # İlan özetindeki ilk puan türü/taban diğer kadrolardan birine ait olabilir.
        shared_type = "" if has_local_scores else base.get("kpss_score_type", "")
        kpss_type = "/".join(own_types) or _infer_row_kpss_type(shared_type, pos_title, own_text)
        minimum = _extract_kpss_minimum({}, clauses)
        education = "\n".join(line for line, norm in clauses if "mezun" in norm and "kpss" not in norm)
        shared = shared_for_position("\n".join((group_shared, general, preamble)), pos_title)
        results.append({
            **base,
            "sub_id": f"{job.id}-narrative-{index}",
            "title": f"{job.title} — {pos_title}",
            "position": pos_title[:200],
            "kpss_score_type": kpss_type,
            "education_requirement": education or own_text[:1000],
            "kpss_min_score": minimum if has_local_scores else base.get("kpss_min_score"),
            "qualification_codes": "",
            "description": "\n".join(filter(None, (own_text, shared))),
            "position_specific": True,
            "segments": [
                {"label": f"Kadroya özel şartlar: {pos_title}", "text": own_text},
                {"label": "Genel şartlar", "text": general},
                {"label": "Unvan grubunun ortak şartları", "text": group_shared},
                {"label": "İlanın genel şartları (özel şartlardan önceki bölüm)", "text": preamble},
            ],
        })
    return results if len(results) >= 2 else []


_GROUP_LINE = re.compile(r"^\s*\d{1,2}\s*[.)]?\s*grup\s*:?\s*$")
_FIELD_LINE = re.compile(r"^\s*(unvan\w*|pozisyon\w*(?:\s+unvan\w*)?|kadro\s+unvan\w*)\s*:\s*(\S.{1,120})$")
_BLOCK_END = re.compile(r"^\s*\d{1,2}\s*[-–.)]\s*[A-ZÇĞİÖŞÜ][A-ZÇĞİÖŞÜ0-9\s,/()\-]{8,}$")
_BLOCK_FIELDS = (
    ("quota", re.compile(r"^\s*(?:kadro|pozisyon|alinacak)\s*(?:adedi|sayisi)\s*:\s*(\d{1,4})")),
    ("level", re.compile(r"^\s*ogrenim\s*(?:grubu|durumu|duzeyi)\s*:\s*(.+)$")),
    ("method", re.compile(r"^\s*sinav\s*(?:usulu|sekli|turu)\s*:\s*(.+)$")),
)


def _decompose_group_blocks(job: Job, base: dict) -> list[dict]:
    """Kadrolar "Unvanı: … / Kadro Adedi: … / Özel Şartları: …" bloklarıyla yazılmışsa her bloğu ayrı kadro yapar.

    Bloklar ayrılmazsa bütün grupların şartları (başka unvanın sertifikası, ehliyeti, yaş sınırı, KPSS türü)
    tek bir kadroya yüklenir. Bir blok, sonraki "Unvanı:" satırında ya da büyük harfli numaralı ana başlıkta
    ("2- SINAVA KATILACAK ADAYLARDA ARANACAK GENEL ŞARTLAR") biter; ana başlıktan sonrası ortak metindir.
    """
    lines = (base.get("description") or "").splitlines()
    normalized = [normalize_text(line).strip() for line in lines]
    starts = [index for index, line in enumerate(normalized) if _FIELD_LINE.match(line)]
    if len(starts) < 2:
        return []
    blocks: list[tuple[int, int]] = []
    for position, start in enumerate(starts):
        limit = starts[position + 1] if position + 1 < len(starts) else len(lines)
        end = limit
        for index in range(start + 1, limit):
            if _GROUP_LINE.match(normalized[index]) or (_BLOCK_END.match(lines[index].strip()) and lines[index].strip() == lines[index].strip().upper()):
                end = index
                break
        blocks.append((start, end))
    first = starts[0] - 1 if starts[0] > 0 and _GROUP_LINE.match(normalized[starts[0] - 1]) else starts[0]
    # Ortak metin: ilk bloktan önceki giriş + son bloğun bittiği yerden sonraki genel şartlar.
    shared_lines = [line.strip() for line in lines[:first] + lines[blocks[-1][1]:] if line.strip() and not _GROUP_LINE.match(normalize_text(line).strip())]
    shared_text = "\n".join(shared_lines)
    results = []
    for index, (start, end) in enumerate(blocks, 1):
        name = _FIELD_LINE.match(normalized[start])
        raw_name = lines[start].split(":", 1)[1].strip(" .:")
        if not name or not raw_name:
            continue
        own_lines = [line.strip() for line in lines[start + 1:end] if line.strip()]
        fields = {}
        for line in own_lines:
            line_norm = normalize_text(line).strip()
            for key, pattern in _BLOCK_FIELDS:
                found = pattern.match(line_norm)
                if found and key not in fields:
                    fields[key] = line.split(":", 1)[1].strip() if key != "quota" else found.group(1)
        own_text = "\n".join(own_lines)
        own_norm = normalize_text(own_text)
        # Öğrenim şartı: bloğun mezuniyet/bölüm satırları ("Kadro Adedi" gibi alan satırları eğitim kanıtı değildir).
        education_lines = [
            line for line in own_lines
            if re.search(r"mezun|bolum|fakulte|yuksek\s*okul|ogrenim\s*(?:grubu|durumu|duzeyi)", normalize_text(line))
        ]
        kinds = _extract_kpss_types({}, [(own_text, own_norm)])
        shared = shared_for_position(shared_text, raw_name)
        clauses = [(line, normalize_text(line)) for line in _sentences(reflow_text(own_text))]
        # Blokta KPSS geçmiyorsa (ör. "Sınav Usulü: Uygulamalı + Sözlü Sınav") ilanın genel KPSS türü bu kadroya yüklenmez.
        results.append({
            **base,
            "sub_id": f"{job.id}-group-{index}",
            "title": f"{job.title} — {raw_name}",
            "position": raw_name[:200],
            "quota": fields.get("quota") or base.get("quota"),
            "kpss_score_type": "/".join(kinds),
            "kpss_min_score": _extract_kpss_minimum({}, clauses),
            "qualification_codes": "",
            "kpss_not_required": not kinds and "kpss" not in own_norm,
            "education_requirement": "\n".join(education_lines)[:1000] or own_text[:1000],
            "description": "\n".join(filter(None, (own_text, shared))),
            "position_specific": True,
            "segments": [
                {"label": f"Kadroya özel şartlar: {raw_name}", "text": own_text},
                {"label": "İlanın ortak / genel şartları", "text": shared},
            ],
        })
    return results if len(results) >= 2 else []


_CONDITION_CELL = re.compile(
    r"mezun|lisans|doktora|olmak|sahip|belge|sertifika|deneyim|tecrube|yapmis|yapiyor|almis|bilmek|sart"
)


def row_conditions(row: DocumentPosition) -> str:
    """Kadro satırının tabloda yazan ama bölüm sütununa girmeyen şart hücreleri ("Açıklama", "Özel şartlar").

    Akademik ilan tablolarında lisansüstü şartı bu sütunda yazar; okunmazsa satır yalnızca bölüm adıyla
    değerlendirilir ve yüksek lisans şartı görülmez.
    """
    try:
        cells = json.loads(row.raw_cells or "{}")
    except ValueError:
        return ""
    known = normalize_text(" ".join((row.requirements_text or "", row.position_title or "", row.city or "")))
    extra = []
    for _, value in sorted(cells.items(), key=lambda item: int(item[0]) if str(item[0]).isdigit() else 0):
        text = " ".join(str(value or "").split())
        normalized = normalize_text(text)
        if len(text) >= 25 and _CONDITION_CELL.search(normalized) and normalized not in known:
            extra.append(text)
    return " ".join(extra)


def _iso(value) -> str | None:
    return value.isoformat() if value else None


def _document_review(scan, documents, positions_by_document) -> dict:
    return {
        "status": scan.status if scan else "not_scanned",
        "error": scan.error if scan else "",
        "checked_at": _iso(scan.checked_at) if scan else None,
        "documents": [
            {
                "id": document.id,
                "title": document.title,
                "url": document.document_url,
                "status": document.status,
                "content_hash": document.content_hash,
                "parsed_content_hash": document.parsed_content_hash,
                "error": document.error,
                "checked_at": _iso(document.checked_at),
                "positions": [
                    {
                        "row_index": row.row_index,
                        "position_title": row.position_title,
                        "education_requirement": row.education_requirement,
                        "quota": row.quota,
                        "kpss_score_type": row.kpss_score_type,
                        "kpss_min_score": row.kpss_min_score,
                        "city": row.city,
                        "qualification_codes": row.qualification_codes,
                        "written_exam_invite_text": row.written_exam_invite_text,
                        "written_exam_invite_count": row.written_exam_invite_count,
                    }
                    for row in positions_by_document.get(document.id, [])
                ],
            }
            for document in documents
        ],
    }


_GENERIC_TITLE_STEMS = {
    "alacak", "alimi", "alim", "ilani", "ilan", "sinavi", "sinav", "giris", "person", "sozles", "memur",
    "yili", "baskan", "genel", "mudurl", "univer", "rektor", "bakanl", "kurumu", "kurulu", "belediy",
    "duyuru", "icin", "uzere", "temin", "edilec", "adet", "proje", "bazli", "turkiy", "cumhur",
}


def _title_stems(job: Job) -> set[str]:
    words = re.sub(r"[^a-z]+", " ", normalize_text(f"{job.title}")).split()
    return {word[:6] for word in words if len(word) >= 5} - _GENERIC_TITLE_STEMS


def _stems_of(text: str) -> set[str]:
    return {word[:6] for word in re.sub(r"[^a-z]+", " ", normalize_text(text or "")).split() if len(word) >= 5}


def _same_position(first: Job, second: Job) -> bool:
    """İki kaynak kaydı aynı pozisyonu mu anlatıyor? "Denetçi Yardımcısı" ile "Uzman Yardımcısı" aynı kurumun
    aynı tarihli iki AYRI ilanıdır; biri diğerinin sözcüklerini kapsamıyorsa birleştirilmez.

    Karşılaştırma başlığın kurum adından arta kalan sözcükleriyle yapılır. Bazı kaynaklar (İŞKUR) kurum alanına
    ilan başlığını yazar; o kayıtların "kurum adı" pozisyonu da içerdiği için çıkarılacak sözcük sayılmaz.
    """
    organization: set[str] = set()
    for job in (first, second):
        if normalize_text(job.organization or "").strip() != normalize_text(job.title or "").strip():
            organization |= _stems_of(job.organization)
    one, two = _title_stems(first) - organization, _title_stems(second) - organization
    if not one or not two:
        return True  # "42 SÖZLEŞMELİ PERSONEL ALACAK" gibi pozisyon adı taşımayan başlık
    return one <= two or two <= one


def _organization_tokens(job: Job) -> set[str]:
    return set(re.sub(r"[^a-z0-9]+", " ", normalize_text(f"{job.organization} {job.title}")).split())


def _roles_compatible(first: set[str], second: set[str]) -> bool:
    """Bir kaynak "memur", diğeri "zabıta memuru" yazabilir; ikisi aynı ilandır."""
    if first == second:
        return True
    civil = {"memur", "zabita", "itfaiye"}
    return ("memur" in first or "memur" in second) and first <= civil and second <= civil


def _duplicate_groups(jobs: list[Job]) -> tuple[set[int], dict[int, list[Job]]]:
    """Aynı ilanın farklı kaynaklardaki kopyalarını bulur: (gizlenecek id'ler, birincil id -> kopyalar)."""
    by_org: dict[str, list[Job]] = {}
    for job in jobs:
        key = organization_key(job.organization)
        if key and job.is_employment:
            by_org.setdefault(key, []).append(job)

    hidden: set[int] = set()
    copies: dict[int, list[Job]] = {}
    for members in by_org.values():
        if len(members) < 2:
            continue
        clusters: list[list[Job]] = []
        # Bir kaynak aynı kurumun aynı son başvuru tarihli iki kaydını veriyorsa kurumun o tarihte birden çok
        # ilanı vardır; yalnızca o durumda kopyalar pozisyon adına bakılarak doğru ilana bağlanır.
        per_source: dict[tuple, int] = {}
        for job in members:
            per_source[(job.source_name, job.application_deadline)] = per_source.get((job.source_name, job.application_deadline), 0) + 1
        several = {deadline for (_, deadline), count in per_source.items() if count > 1}
        # En ayrıntılı kayıt kümenin birincili olur.
        for job in sorted(members, key=lambda item: (-len(item.description or ""), item.id)):
            roles = _role_words(job.title)
            candidates = []
            for cluster in clusters:
                primary = cluster[0]
                if any(other.source_name == job.source_name for other in cluster):
                    continue  # aynı kaynaktaki iki kayıt farklı ilanlardır
                same_deadline = job.application_deadline == primary.application_deadline
                missing_deadline = job.application_deadline is None or primary.application_deadline is None
                if (same_deadline and job.application_deadline is not None) or (
                    missing_deadline and any(
                        _roles_compatible(roles, _role_words(other.title)) or _title_stems(job) & _title_stems(other)
                        for other in cluster
                    )
                ):
                    candidates.append(cluster)
            # Aynı kurumun aynı tarihli birden çok ilanı olabilir (ör. uzman yardımcısı ve denetçi yardımcısı):
            # kayıt, pozisyonu tutan kümeye eklenir; hiçbiri tutmuyorsa ayrı ilan olarak kalır.
            if candidates and job.application_deadline not in several and None not in several:
                candidates[0].append(job)
                continue
            fitting = [cluster for cluster in candidates if all(_same_position(job, other) for other in cluster)]
            if fitting:
                max(fitting, key=lambda cluster: len(_title_stems(job) & _title_stems(cluster[0]))).append(job)
            else:
                clusters.append([job])
        for cluster in clusters:
            for job in cluster[1:]:
                hidden.add(job.id)
                copies.setdefault(cluster[0].id, []).append(job)
    # Aynı ilan, kaynaklarda farklı kurum adıyla yayımlanabilir (bakanlık / bağlı kurul).
    # Başlangıç ve bitiş tarihleri aynı, başlıkları en az iki ayırt edici sözcük paylaşan,
    # farklı kaynaklardaki kayıtlar da birleştirilir.
    remaining = [job for job in jobs if job.id not in hidden and job.is_employment
                 and job.application_start and job.application_deadline]
    by_window: dict[tuple, list[Job]] = {}
    for job in remaining:
        by_window.setdefault((job.application_start, job.application_deadline), []).append(job)
    for members in by_window.values():
        if len(members) < 2:
            continue
        for job in sorted(members, key=lambda item: (-len(item.description or ""), item.id)):
            if job.id in hidden:
                continue
            for other in members:
                if other.id == job.id or other.id in hidden or other.id in copies:
                    continue
                family = [job, *copies.get(job.id, [])]
                if any(member.source_name == other.source_name for member in family):
                    continue
                # Aynı tarihli iki ayrı pozisyon ilanı (uzman yardımcısı / denetçi yardımcısı) birleştirilmez.
                if len(_title_stems(job) & _title_stems(other)) >= 2 and all(_same_position(member, other) for member in family):
                    hidden.add(other.id)
                    copies.setdefault(job.id, []).append(other)
    # Aynı ilan kaynaklarda farklı kurum adıyla da yayımlanır: "AFAD", "T.C. İçişleri Bakanlığı Afet ve Acil
    # Durum Yönetimi Başkanlığı", "Afet ve Acil Durum Yönetimi Başkanlığı (AFAD)". Kurum adı biri diğerinin içinde
    # geçen, pozisyonu aynı olan ve son başvuru tarihi çelişmeyen farklı kaynak kayıtları da birleştirilir.
    primaries = [job for job in jobs if job.id not in hidden and job.is_employment and organization_key(job.organization)]
    for job in sorted(primaries, key=lambda item: (-len(item.description or ""), item.id)):
        if job.id in hidden:
            continue
        for other in primaries:
            if other.id == job.id or other.id in hidden or organization_key(other.organization) == organization_key(job.organization):
                continue
            family = [job, *copies.get(job.id, [])]
            joining = [other, *copies.get(other.id, [])]
            if {member.source_name for member in family} & {member.source_name for member in joining}:
                continue
            if job.application_deadline and other.application_deadline and job.application_deadline != other.application_deadline:
                continue
            # Kurum adı, karşı kümedeki herhangi bir kaydın kurum/başlık metninde bütünüyle geçmeli.
            def named_in(group, others):
                tokens = set().union(*(_organization_tokens(item) for item in others))
                return any(len(key) >= 2 and key <= tokens for key in (set(organization_key(item.organization).split()) for item in group))
            if not (named_in(family, joining) or named_in(joining, family)):
                continue
            shared = max((_title_stems(a) & _title_stems(b) for a in family for b in joining), key=len)
            dated = bool(job.application_deadline and other.application_deadline)
            if len(shared) < (2 if dated else 3) or not all(_same_position(a, b) for a in family for b in joining):
                continue
            for member in joining:
                hidden.add(member.id)
                copies.setdefault(job.id, []).append(member)
            copies.pop(other.id, None)
    return hidden, copies


def reading_problem(error: str, *, scanned: bool = False) -> str:
    """Okuma hatasını kullanıcıya gösterilecek nedene çevirir (ham hata iletisi yerine)."""
    text = normalize_text(error or "")
    if "tercih kilavuzu" in text:
        return "ÖSYM tercih kılavuzu: binlerce kadro satırı otomatik okunmuyor; kadro ve nitelik kodlarına kılavuzdan bakın"
    if "kaynak listesinde gorunmuyor" in text:
        return "İlan kaynaktan kaldırılmış; yeniden okunamıyor"
    if scanned or "taranmis" in text or "ocr" in text:
        return "Taranmış (görüntü) PDF: metin içermiyor, OCR ile de okunamadı"
    if any(word in text for word in ("timeout", "timed out", "zaman asimi", "max retries", "connection", "baglanti")):
        return "Belge/sayfa indirilemedi (kaynak yanıt vermedi)"
    if "ssl" in text or "certificate" in text or "sertifika" in text:
        return "Belge indirilemedi (kaynağın sertifika zinciri doğrulanamadı)"
    if "403" in text or "erisim" in text or "reddet" in text:
        return "Kaynak erişimi reddetti"
    if "ayristirilabilir" in text or "metin yok" in text or "metni bulunamadi" in text:
        return "Sayfada okunabilir metin yok (içerik ek belgede ya da sayfa sonradan yükleniyor)"
    if "404" in text or "bulunamadi" in text:
        return "Belge kaynakta artık yok (bağlantı kırık)"
    if "100 sayfa" in text or "boyut" in text or "buyuk" in text:
        return "Belge otomatik okuma sınırını aşıyor"
    if "basarisiz" in text or "ayristir" in text or "bozuk" in text:
        return "Dosya açılamadı (bozuk ya da desteklenmeyen biçim)"
    return "Otomatik okunamadı" + (f" ({' '.join(str(error).split())[:120]})" if error else "")


SOURCE_PRIORITY = ("Kariyer Kapısı",)  # başvurunun yapıldığı kaynak listede önce gösterilir


def job_sources(job: Job, duplicates: list[Job]) -> list[dict]:
    """İlanın yayımlandığı BÜTÜN resmî kaynaklar (asıl kayıt dahil), başvuru kaynağı en başta."""
    entries, seen = [], set()
    for index, item in enumerate([job, *duplicates]):
        key = (item.source_name, item.source_url or "")
        if key in seen:
            continue
        seen.add(key)
        entries.append({
            "source_name": item.source_name or "Kaynak belirtilmemiş", "source_url": item.source_url or None,
            "primary": index == 0, "application": item.source_name in SOURCE_PRIORITY, "job_id": item.id,
        })
    entries.sort(key=lambda entry: (not entry["application"], not entry["primary"]))
    return entries


DECISION_CATEGORY = {"eligible": "UYGUN", "unsure": "POTANSİYEL OLARAK UYGUN", "not_eligible": "UYGUN DEĞİL"}


def job_content_version(job: Job, documents: list[JobDocument], positions_by_document: dict) -> tuple[str, dict]:
    """İlanın metni, kadro tablosu ve tarihlerinin özeti. Elle doğrulama bu sürüme bağlanır."""
    rows = [
        "|".join(str(value or "") for value in (
            row.position_title, row.education_requirement, row.quota, row.kpss_score_type, row.kpss_min_score, row.city,
        ))
        for document in documents for row in positions_by_document.get(document.id, [])
    ]
    snapshot = {
        "title": job.title or "",
        "application_start": job.application_start.isoformat() if job.application_start else None,
        "application_deadline": job.application_deadline.isoformat() if job.application_deadline else None,
        "text_hash": sha256((job.description or "").encode("utf-8")).hexdigest(),
        "positions_hash": sha256("\n".join(rows).encode("utf-8")).hexdigest(),
        "position_count": len(rows),
        "status": job.status or "",
    }
    digest = sha256(json.dumps(snapshot, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    return digest, snapshot


_CHANGE_LABELS = {
    "title": "başlık", "application_start": "başvuru başlangıcı", "application_deadline": "son başvuru tarihi",
    "text_hash": "ilan metni", "positions_hash": "kadro tablosu", "position_count": "kadro sayısı", "status": "ilan durumu",
}


def content_changes(old_snapshot: str, current: dict) -> list[str]:
    try:
        old = json.loads(old_snapshot or "{}")
    except ValueError:
        old = {}
    changes = []
    for key, label in _CHANGE_LABELS.items():
        if key in old and old[key] != current.get(key):
            if key in ("application_start", "application_deadline"):
                changes.append(f"{label}: {old[key] or 'yok'} → {current.get(key) or 'yok'}")
            else:
                changes.append(label)
    return changes or ["ilan içeriği"]


def _preference_status(profile: dict, preferred: list[str], *texts: str) -> tuple[bool | None, bool]:
    """(tercih edilen şehirde mi, tercih dışı mı). Resmî uygunluğu değiştirmez."""
    match = location_match(preferred, *texts)
    haystack = normalize_text(" ".join(text or "" for text in texts))
    excluded = [normalize_text(str(item)).strip() for item in (profile.get("preferences") or {}).get("excluded", []) if str(item).strip()]
    unwanted = any(re.search(rf"(?<![a-z]){re.escape(word)}(?![a-z])", haystack) for word in excluded)
    return match, bool(unwanted or match is False)


_CACHE: dict[tuple, dict] = {}
_BUILD_LOCK = threading.RLock()


def invalidate_cache() -> None:
    """Profil, takip veya ilan verisi değiştiğinde çağrılır."""
    _CACHE.clear()


def refresh_cached_job(db: Session, job_id: int) -> None:
    """Tek bir ilanın kullanıcı durumu (Kaydet/Başvur/İncelendi) veya doğrulaması değiştiğinde
    bütün havuzu yeniden hesaplamak yerine önbellekte yalnızca o ilanın satırlarını günceller.
    """
    with _BUILD_LOCK:
        if not _CACHE:
            return
        db_url = str(db.get_bind().url)
        matching_entries = [(key, value) for key, value in _CACHE.items() if key[0] == db_url]
        if not matching_entries:
            return

        # Eğer ilan önbellekte birincil kayıt değilse (kopya ise) ya da henüz yoksa güvenli tam temizleme yap.
        has_job = any(
            any(item["parent_job_id"] == job_id for item in entry["jobs"])
            for _, entry in matching_entries
        )
        if not has_job:
            _CACHE.clear()
            return

        job = db.get(Job, job_id)
        if job is None:
            _CACHE.clear()
            return
        state = db.get(UserJobState, job_id)
        tracking = tracking_of(state)
        flags = {
            "saved": bool(state and state.saved),
            "applied": bool(state and state.applied),
            "hidden": bool(state and state.hidden),
            "viewed": bool(state and state.viewed),
            "stage": (state.stage or "") if state else "",
        }
        viewed_at = _iso(state.viewed_at) if state and state.viewed_at else None
        notes = state.notes if state else ""

        job_verifications = {
            record.position_id: record
            for record in db.scalars(select(UserVerification).where(UserVerification.job_id == job_id)).all()
        }
        content_hash, snapshot = ("", {})
        if job_verifications:
            docs = list(db.scalars(select(JobDocument).where(JobDocument.job_id == job_id).order_by(JobDocument.id)).all())
            pos_by_doc: dict[int, list[DocumentPosition]] = {}
            if docs:
                for row in db.scalars(
                    select(DocumentPosition)
                    .where(DocumentPosition.document_id.in_([d.id for d in docs]))
                    .order_by(DocumentPosition.document_id, DocumentPosition.row_index)
                ).all():
                    pos_by_doc.setdefault(row.document_id, []).append(row)
            content_hash, snapshot = job_content_version(job, docs, pos_by_doc)

        stored_profile = db.get(CandidateProfile, 1)
        new_version = _data_version(db, stored_profile)
        cancelled = job.status == "İptal edildi"

        for old_key, cached in matching_entries:
            new_jobs = []
            counts = {"UYGUN": 0, "POTANSİYEL OLARAK UYGUN": 0, "DEĞERLENDİRİLEMEDİ": 0, "UYGUN DEĞİL": 0}
            for item in cached["jobs"]:
                if item["parent_job_id"] == job_id:
                    record = job_verifications.get(item["id"]) or job_verifications.get("")
                    effective = DECISION_CATEGORY[record.decision] if record else item["system_category"]
                    verification = None
                    if record:
                        stale = bool(record.content_hash) and record.content_hash != content_hash
                        verification = {
                            "decision": record.decision,
                            "scope": "position" if record.position_id else "job",
                            "note": record.note,
                            "verified_at": record.verified_at.isoformat(timespec="minutes") if record.verified_at else None,
                            "stale": stale,
                            "changes": content_changes(record.content_snapshot, snapshot) if stale else [],
                        }
                    review_required = (
                        (record is None and (item["system_category"] == "POTANSİYEL OLARAK UYGUN" or item["match"]["data_quality"] == "listing_only"))
                        or bool(job.cancellation_notice and not cancelled)
                        or bool(verification and verification["stale"])
                    )
                    updated_item = {
                        **item,
                        "category": effective,
                        "verification": verification,
                        "tracking": tracking,
                        **flags,
                        "viewed_at": viewed_at,
                        "notes": notes,
                        "review_required": review_required,
                    }
                    new_jobs.append(updated_item)
                    counts[effective] += 1
                else:
                    new_jobs.append(item)
                    counts[item["category"]] += 1

            new_key = (old_key[0], old_key[1], old_key[2], new_version)
            _CACHE.pop(old_key, None)
            _CACHE[new_key] = {
                **cached,
                "counts": {"total": len(new_jobs), **counts, "education_count": cached["counts"].get("education_count", 0),
                           "unreadable_jobs": len({item["parent_job_id"] for item in new_jobs if item.get("evaluation") == "incomplete"})},
                "jobs": new_jobs,
            }


def _data_version(db: Session, profile) -> tuple:
    """Eşleştirme sonucunu etkileyen verinin ucuz bir parmak izi (önbellek anahtarı)."""
    jobs = db.execute(select(func.count(Job.id), func.max(Job.updated_at), func.max(Job.created_at), func.max(Job.id))).one()
    documents = db.execute(select(func.count(JobDocument.id), func.max(JobDocument.checked_at))).one()
    positions = db.scalar(select(func.count(DocumentPosition.id)))
    tracked = db.execute(
        select(Job.id, Job.status, Job.cancellation_notice)
        .where((Job.status == "İptal edildi") | (Job.cancellation_notice != "")).order_by(Job.id)
    ).all()
    user_side = (
        db.execute(select(func.count(UserJobState.job_id), func.max(UserJobState.updated_at))).one(),
        db.execute(select(func.count(UserVerification.id), func.max(UserVerification.verified_at))).one(),
        db.execute(select(func.count(JobEvent.id), func.max(JobEvent.updated_at))).one(),
    )
    return (
        tuple(jobs), tuple(documents), positions, tuple(map(tuple, tracked)), tuple(map(tuple, user_side)),
        getattr(profile, "educations", None), getattr(profile, "experiences", None), getattr(profile, "preferences", None),
        getattr(profile, "birth_date", None), getattr(profile, "experience_state", None),
        getattr(profile, "updated_at", None), getattr(profile, "kpss_scores", None), getattr(profile, "department", None),
    )


def build_matches(db: Session, *, full: bool = True, today: date | None = None, only_job_ids: list[int] | None = None) -> dict:
    """Bütün kamu ilanlarını profile göre sınıflandırır.

    full=False olduğunda uzun metinler (ilan açıklaması, belge incelemesi) yanıta eklenmez.
    """
    today = today or clock.today()
    stored_profile = db.get(CandidateProfile, 1)
    cache_key = None
    if only_job_ids is None:
        cache_key = (str(db.get_bind().url), full, today, _data_version(db, stored_profile))
        if cache_key in _CACHE:
            return _CACHE[cache_key]
        # Aynı anda gelen istekler hesabı bir kez yapar; diğerleri sonucu önbellekten alır.
        with _BUILD_LOCK:
            if cache_key in _CACHE:
                return _CACHE[cache_key]
            return _build_matches(db, full=full, today=today, cache_key=cache_key, stored_profile=stored_profile)
    return _build_matches(db, full=full, today=today, cache_key=None, stored_profile=stored_profile, only_job_ids=only_job_ids)


def _build_matches(db: Session, *, full: bool, today: date, cache_key, stored_profile, only_job_ids: list[int] | None = None) -> dict:
    profile = build_candidate_profile(stored_profile)
    preferred = _preferred_cities(profile)
    preferred += [
        normalize_text(str(city)).strip() for city in (profile.get("preferences") or {}).get("cities", [])
        if str(city).strip() and normalize_text(str(city)).strip() not in preferred
    ]
    states = {state.job_id: state for state in db.scalars(select(UserJobState)).all()}
    verifications: dict[int, dict[str, UserVerification]] = {}
    for record in db.scalars(select(UserVerification)).all():
        verifications.setdefault(record.job_id, {})[record.position_id] = record

    jobs = list(db.scalars(
        select(Job).where(Job.sector == "public", Job.archived_reason == "").order_by(Job.id.desc())
    ).all())
    job_ids = [job.id for job in jobs]
    scans = {
        scan.job_id: scan
        for scan in db.scalars(select(JobDocumentScan).where(JobDocumentScan.job_id.in_(job_ids))).all()
    } if job_ids else {}
    documents_by_job: dict[int, list[JobDocument]] = {}
    documents = list(db.scalars(
        select(JobDocument).where(JobDocument.job_id.in_(job_ids)).order_by(JobDocument.id)
    ).all()) if job_ids else []
    for document in documents:
        documents_by_job.setdefault(document.job_id, []).append(document)
    positions_by_document: dict[int, list[DocumentPosition]] = {}
    document_ids = [document.id for document in documents]
    if document_ids:
        for row in db.scalars(
            select(DocumentPosition).where(DocumentPosition.document_id.in_(document_ids))
            .order_by(DocumentPosition.document_id, DocumentPosition.row_index)
        ).all():
            positions_by_document.setdefault(row.document_id, []).append(row)

    listing_problems: dict[int, tuple[str, str]] = {}
    if job_ids:
        for row in db.execute(
            select(SourceListing.job_id, SourceListing.status, SourceListing.raw_payload)
            .where(SourceListing.job_id.in_(job_ids), SourceListing.status.in_(("detail_failed", "unreadable")))
        ).all():
            try:
                error = json.loads(row.raw_payload or "{}").get("error", "")
            except (ValueError, AttributeError):
                error = ""
            listing_problems[row.job_id] = (row.status, error)

    hidden, copies = _duplicate_groups(jobs)
    if only_job_ids is not None:
        hidden = set()
        jobs = [job for job in jobs if job.id in set(only_job_ids)]
    counts = {"UYGUN": 0, "POTANSİYEL OLARAK UYGUN": 0, "DEĞERLENDİRİLEMEDİ": 0, "UYGUN DEĞİL": 0}
    unreadable_jobs: set[int] = set()
    items, opportunities = [], []

    for job in jobs:
        if job.id in hidden:
            continue
        cancelled = job.status == "İptal edildi"
        job_status = "İptal Edildi" if cancelled else detect_application_status(job.application_start, job.application_deadline, today)

        if not job.is_employment:
            opportunities.append({
                "id": job.id,
                "title": job.title,
                "organization": job.organization,
                "city": job.city or "",
                "source_url": job.source_url or None,
                "source_name": job.source_name or "Kaynak belirtilmemiş",
                "application_start": _iso(job.application_start),
                "application_deadline": _iso(job.application_deadline),
                "application_status": job_status,
                "category": "Eğitim & Burs Fırsatı",
                "description": (job.description or "")[: None if full else 600],
            })
            continue

        job_documents = documents_by_job.get(job.id, [])
        review = _document_review(scans.get(job.id), job_documents, positions_by_document) if full else None
        duplicates = copies.get(job.id, [])
        also_listed = [
            {"source_name": other.source_name, "source_url": other.source_url or None} for other in duplicates
        ]
        sources = job_sources(job, duplicates)
        state = states.get(job.id) or next((states[other.id] for other in duplicates if other.id in states), None)
        tracking = tracking_of(state)
        flags = {
            "saved": bool(state and state.saved), "applied": bool(state and state.applied),
            "hidden": bool(state and state.hidden), "viewed": bool(state and state.viewed),
            "stage": (state.stage or "") if state else "",
        }
        viewed_at = _iso(state.viewed_at) if state and state.viewed_at else None
        notes = state.notes if state else ""
        job_verifications = verifications.get(job.id, {})
        content_hash, snapshot = job_content_version(job, job_documents, positions_by_document) if job_verifications else ("", {})
        ocr_scores = [d.ocr_confidence for d in job_documents if d.ocr_confidence is not None]
        reference_date = job.application_deadline or job.application_start or today
        unread_documents = [d for d in job_documents if d.status in ("unavailable", "unreadable", "partially_read")]
        parse_reasons = [
            f"{d.title or 'Ek belge'}: {reading_problem(d.error, scanned=d.status == 'unreadable')}"
            if d.status != "partially_read"
            else f"{d.title or 'Ek belge'}: yalnızca bir bölümü okunabildi" + (f" — {d.error}" if d.error else "")
            for d in unread_documents
        ]
        # Okunmuş belgelerde ayrıştırılamayan tablolar: metin okunmuştur, ancak kadrolar satır satır ayrılamamıştır.
        parse_notes = []
        for d in job_documents:
            if d.status == "read" and d.parse_report:
                try:
                    report_data = json.loads(d.parse_report)
                except ValueError:
                    continue
                parse_notes.extend(f"{d.title or 'Ek belge'}: {note}" for note in describe_parse_report(report_data))
        if job.id in listing_problems and len((job.description or "").strip()) < 250:
            status_code, error = listing_problems[job.id]
            parse_reasons.insert(0, "İlan ayrıntısı: " + reading_problem(error, scanned=status_code == "unreadable"))
        manual_links = [
            {"label": d.title or "Ek belge", "url": d.document_url} for d in unread_documents if d.document_url
        ]
        if not parse_reasons and len((job.description or "").strip()) < 250 and not job_documents:
            parse_reasons.append("İlan ayrıntısı kaynaktan alınamadı; yalnızca liste bilgisi (başlık ve tarihler) var")
        if job.source_url:
            manual_links.insert(0, {"label": f"{job.source_name}: ilanın kendisi", "url": job.source_url})
        for position in decompose_job_positions(job, job_documents, positions_by_document):
            # Birincil kayıtta eksik olan tarih/şehir bilgisi diğer kaynaktaki kopyadan tamamlanır.
            for field in ("application_deadline", "application_start", "city"):
                if not position[field]:
                    position[field] = next((getattr(other, field) for other in duplicates if getattr(other, field)), None)
            position["reference_date"] = position["application_deadline"] or reference_date
            position["ocr"] = bool(ocr_scores)
            position["unread_documents"] = len(unread_documents)
            match = classify_public_job(position, profile)
            record = job_verifications.get(position["sub_id"]) or job_verifications.get("")
            effective = DECISION_CATEGORY[record.decision] if record else match["category"]
            counts[effective] += 1
            if match["evaluation"] == "incomplete":
                unreadable_jobs.add(job.id)
            verification = None
            if record:
                stale = bool(record.content_hash) and record.content_hash != content_hash
                verification = {
                    "decision": record.decision,
                    "scope": "position" if record.position_id else "job",
                    "note": record.note,
                    "verified_at": record.verified_at.isoformat(timespec="minutes") if record.verified_at else None,
                    "stale": stale,
                    "changes": content_changes(record.content_snapshot, snapshot) if stale else [],
                }
            in_preference, out_of_preference = _preference_status(
                profile, preferred, position["city"] or "", job.organization, job.title,
            )
            status = "İptal Edildi" if cancelled else detect_application_status(
                position["application_start"], position["application_deadline"], today,
            )
            deadline = position["application_deadline"]
            item = {
                "id": position["sub_id"],
                "parent_job_id": job.id,
                "title": position["title"],
                "organization": position["organization"],
                "position": position["position"],
                "city": position["city"],
                "quota": position["quota"],
                "source_url": position["source_url"],
                "source_name": position["source_name"],
                "also_listed": also_listed,
                "sources": sources,
                "announcement_date": _iso(job.announcement_date),
                "application_start": _iso(position["application_start"]),
                "application_deadline": _iso(deadline),
                "days_left": (deadline - today).days if deadline and status in ("Başvuru Açık", "Başvuru Başlamadı") else None,
                "application_status": status,
                "is_expired": status in ("Başvuru Sona Erdi", "İptal Edildi"),
                "recruitment_method": position["recruitment_method"] or "Kaynakta belirtilmedi",
                "employment_type": position["employment_type"] or "Kaynakta belirtilmedi",
                "education_requirement": (
                    position["education_requirement"] if position.get("position_specific")
                    else match["education"]["requirement"][:600] or position["education_requirement"]
                ),
                "qualification_codes": position["qualification_codes"] or ", ".join(match["qualification_codes"]),
                "kpss_score_type": position["kpss_score_type"] or "/".join(match["kpss"]["score_types"]),
                "kpss_min_score": position["kpss_min_score"] if position["kpss_min_score"] is not None else match["kpss"]["minimum_score"],
                "location_match": in_preference,
                "out_of_preference": out_of_preference,
                # Sistem kararı ile kullanıcının kararı ayrı tutulur; geçerli olan kullanıcının kararıdır.
                "system_category": match["category"],
                "category": effective,
                "verification": verification,
                "ocr_confidence": min(ocr_scores) if ocr_scores else None,
                "tracking": tracking,
                **flags,
                "viewed_at": viewed_at,
                # Veri/belge durumu, uygunluk kategorisinden bağımsız gösterilir.
                "data_status": (
                    "ocr" if ocr_scores
                    else "listing_only" if match["data_quality"] == "listing_only"
                    else "partial" if unread_documents else "read"
                ),
                # Okuma durumu: failed = ilan metni okunamadı; partial = ek belge(ler) okunamadı; ocr = OCR ile okundu.
                "parse_status": (
                    "failed" if match["data_quality"] == "listing_only"
                    else "ocr" if ocr_scores else "partial" if unread_documents else "ok"
                ),
                "parse_reasons": parse_reasons if (unread_documents or match["data_quality"] == "listing_only") else [],
                "parse_notes": parse_notes,
                "evaluation": match["evaluation"],
                "manual_links": manual_links,
                "review_required": (
                    (record is None and (match["category"] in ("POTANSİYEL OLARAK UYGUN", "DEĞERLENDİRİLEMEDİ") or match["data_quality"] == "listing_only"))
                    or bool(job.cancellation_notice and not cancelled)
                    or bool(verification and verification["stale"])
                ),
                "cancellation_notice": job.cancellation_notice or "",
                "basis": position.get("basis"),
                "notes": notes,
                "first_seen": _iso(job.created_at),
                "written_exam_invite_text": position.get("written_exam_invite_text") or "",
                "written_exam_invite_count": position.get("written_exam_invite_count"),
                "match": {
                    "category": match["category"],
                    "reason": match["reason"],
                    "kind": match["kind"],
                    "data_quality": match["data_quality"],
                    "met_conditions": match["met_conditions"],
                    "failed_conditions": match["failed_conditions"],
                    "unknown_conditions": match["unknown_conditions"],
                    "general_conditions": match["general_conditions"],
                    "requirements": match["requirements"],
                    "evaluation": match["evaluation"],
                    "incomplete_reasons": match["incomplete_reasons"],
                    "education": match["education"] if full else {
                        key: value for key, value in match["education"].items() if key != "requirement"
                    },
                    "kpss": match["kpss"],
                },
            }
            if full:
                item["description"] = job.description or position["description"]
                item["document_review"] = review
            items.append(item)

    result = {
        "profile": profile,
        # unreadable_jobs: okunamadığı için elle kontrol gereken İLAN sayısı (kullanıcının elle verdiği karar bunu gizlemez).
        "counts": {"total": len(items), **counts, "education_count": len(opportunities), "unreadable_jobs": len(unreadable_jobs)},
        "jobs": items,
        "education_opportunities": opportunities,
        "generated_at": today.isoformat(),
    }
    if cache_key is not None:
        if len(_CACHE) >= 4:
            _CACHE.clear()
        _CACHE[cache_key] = result
    return result


def job_summaries(matches: dict) -> list[dict]:
    """Pozisyon bazlı sonuçları ilan bazında özetler (bildirimler için)."""
    grouped: dict[int, dict] = {}
    for item in matches["jobs"]:
        summary = grouped.setdefault(item["parent_job_id"], {
            "job_id": item["parent_job_id"],
            "organization": item["organization"],
            "title": item["title"].split(" — ")[0],
            "source_name": item["source_name"],
            "application_deadline": item["application_deadline"],
            "application_status": item["application_status"],
            "days_left": item["days_left"],
            "tracking": item["tracking"],
            "saved": item["saved"], "applied": item["applied"], "hidden": item["hidden"], "stage": item["stage"],
            "location_match": item["location_match"],
            "category": item["category"],
            "data_quality": item["match"]["data_quality"],
            "kind": item["match"]["kind"],
            "verified": item["verification"] is not None,
            "stale": bool(item["verification"] and item["verification"]["stale"]),
            "stale_changes": (item["verification"] or {}).get("changes", []),
            "education_met": False,
            "positions": [],
        })
        if CATEGORY_ORDER[item["category"]] < CATEGORY_ORDER[summary["category"]]:
            summary["category"] = item["category"]
            summary["data_quality"] = item["match"]["data_quality"]
        if item["verification"] is not None:
            summary["verified"] = True
        if item["verification"] and item["verification"]["stale"]:
            summary["stale"], summary["stale_changes"] = True, item["verification"]["changes"]
        if item["match"]["education"]["status"] == "met" and item["category"] != "UYGUN DEĞİL":
            summary["education_met"] = True
        if item["location_match"]:
            summary["location_match"] = True
        if item["category"] != "UYGUN DEĞİL":
            summary["positions"].append(item["position"])
    return list(grouped.values())

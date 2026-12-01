"""Kariyer Kapısı hesabından "Başvurularım", "İptal Edilen Başvurularım" ve "Sınavlarım" aktarımı.

Nasıl çalışır:
- Bu bilgisayarda GÖRÜNÜR bir tarayıcı penceresi açılır. e-Devlet girişini kullanıcı kendisi yapar;
  uygulama giriş formuna dokunmaz, şifreyi görmez, saklamaz. Güvenlik doğrulamaları aşılmaz.
- Giriş, adres çubuğundaki adrese göre DEĞİL sayfanın kendisine bakılarak anlaşılır: "e-Devlet ile
  Giriş" bağlantısı kaybolmuş ve hesap menüsü (Başvurularım / Çıkış) görünür olmuşsa oturum açıktır.
  (Site girişten sonra yine `/isealim` adresine dönebildiği için adrese bakmak yanıltıcıdır.)
- Giriş sonrası hesap menüsündeki bağlantılar izlenir (adres tahmin edilmez) ve sayfalardaki tablolar
  okunur. Sitenin iç API'sine doğrudan istek atılmaz.
- Pencere kapanınca oturum da biter; çerez ya da oturum bilgisi diske yazılmaz.
- Tarayıcı aktarımı çalışmazsa kullanıcı tabloyu kopyalayıp yapıştırarak da aktarabilir (`parse_pasted`).

Sınırlar: e-Devlet oturumu kısa sürdüğü ve şifre saklanmadığı için aktarım kendiliğinden çalışamaz;
her aktarımda kullanıcının giriş yapması gerekir. Hesap sayfalarının yapısı yalnızca oturum açıkken
görülebildiğinden, ilk gerçek aktarım yapılana kadar bu bölüm "doğrulanmadı" olarak gösterilir.
"""

from __future__ import annotations

from . import clock
from datetime import date, datetime
from hashlib import sha256
import json
import logging
import os
import re
import threading
import time
from urllib.parse import urljoin, urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from .eligibility import normalize_text
from .models import AccountApplication, AppSetting, Job, UserJobState, tracking_of

logger = logging.getLogger(__name__)

START_URL = "https://kariyerkapisi.gov.tr/isealim"
SITE_HOST = "kariyerkapisi.gov.tr"
SETTING_KEY = "kk_account"
SECTIONS = {
    "applications": ("basvurularim",),
    "cancelled": ("iptal edilen",),
    "exams": ("sinavlarim", "sinav bilgilerim", "sinav bilgileri"),
}
SECTION_LABELS = {"applications": "Başvurularım", "cancelled": "İptal Edilen Başvurularım", "exams": "Sınavlarım"}
LOGIN_WAIT_SECONDS = 600  # e-Devlet girişi (şifre, SMS/mobil onay) için yeterli süre
STALE_AFTER_DAYS = 7
# Sütun başlığı (sadeleştirilmiş) → alan. İlk eşleşen kazanır.
_COLUMNS = (
    ("info", ("kurum bilgisi", "ilan bilgisi", "basvuru bilgisi")),
    ("organization", ("kurum", "kurulus")),
    ("title", ("ilan adi", "ilan basligi", "ilan", "sinav adi")),
    ("position", ("pozisyon", "unvan", "kadro")),
    ("applied_date", ("basvuru tarihi", "basvuru zamani")),
    ("exam_date", ("sinav tarihi", "sinav zamani", "mulakat tarihi", "tarih")),
    ("exam_place", ("sinav yeri", "sinav adresi", "sinav salonu", "yer")),
    ("result", ("degerlendirme", "degerleme", "sonuc", "puan", "basari durumu")),
    ("status", ("durum", "asama")),
)
_DATE = re.compile(r"(\d{1,2})[./-](\d{1,2})[./-](20\d{2})")
_TIME = re.compile(r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?!\d)")
_DASH = re.compile(r"\s+[–—]\s+")
_HYPHEN = re.compile(r"\s+-\s+")


def _parse_date(text: str) -> date | None:
    match = _DATE.search(text or "")
    if not match:
        return None
    try:
        return date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
    except ValueError:
        return None


def _clean(value: str) -> str:
    return " ".join((value or "").split())


def parse_info_cell(text: str) -> dict:
    """"Kurum Bilgisi" hücresi: `KURUM / BİRİM – İLAN BAŞLIĞI – POZİSYON`.

    Sitede bu üç bilgi tek hücrede alt alta yazar; kopyalanınca araları tire olur. Satır sonları varsa
    onlara, yoksa uzun tireye (–), o da yoksa boşluklu kısa tireye göre ayrılır.
    """
    lines = [_clean(line) for line in (text or "").splitlines() if _clean(line)]
    if len(lines) >= 2:
        parts = lines
    else:
        joined = _clean(text)
        parts = [part for part in _DASH.split(joined) if part]
        if len(parts) < 2:
            parts = [part for part in _HYPHEN.split(joined) if part]
    if not parts:
        return {"organization": "", "unit": "", "title": "", "position": ""}
    organization, _, unit = parts[0].partition(" / ")
    if len(parts) == 1:
        return {"organization": _clean(organization), "unit": _clean(unit), "title": "", "position": ""}
    if len(parts) == 2:
        return {"organization": _clean(organization), "unit": _clean(unit), "title": parts[1], "position": ""}
    return {
        "organization": _clean(organization), "unit": _clean(unit),
        "title": " – ".join(parts[1:-1]), "position": parts[-1],
    }


def split_status(text: str) -> tuple[str, str]:
    """"Başvuru Bekliyor – Başvuru tamamlanmıştır. …" → (durum, açıklama)."""
    lines = [_clean(line) for line in (text or "").splitlines() if _clean(line)]
    if len(lines) >= 2:
        return lines[0], " ".join(lines[1:])
    cleaned = _clean(text)
    parts = _DASH.split(cleaned, maxsplit=1)
    if len(parts) == 1:
        parts = _HYPHEN.split(cleaned, maxsplit=1)
    return parts[0], (parts[1] if len(parts) > 1 else "")


def normalize_rows(section: str, headers: list[str], rows: list[list[str]], container_title: str = "") -> list[dict]:
    """Sayfadan okunan tablo satırlarını alanlara çevirir."""
    mapping: dict[int, str] = {}
    used: set[str] = set()
    for index, header in enumerate(headers):
        name = normalize_text(header)
        for field, words in _COLUMNS:
            if field not in used and any(word in name for word in words):
                mapping[index] = field
                used.add(field)
                break
    records = []
    for cells in rows:
        cells = [(cell or "").strip() for cell in cells]
        if not any(cells):
            continue
        record: dict = {
            "section": section,
            "raw": {headers[i] if i < len(headers) and headers[i] else f"Sütun {i + 1}": _clean(cell) for i, cell in enumerate(cells) if cell},
        }
        for index, field in mapping.items():
            if index < len(cells):
                record[field] = cells[index]
        # Tek hücrede "kurum / birim – ilan – pozisyon" (sitenin "Kurum Bilgisi" sütunu).
        composite = record.pop("info", "") or ""
        if not composite and not record.get("title") and (
            "\n" in (record.get("organization") or "") or _DASH.search(record.get("organization") or "")
        ):
            composite = record.pop("organization")
        if not composite and not record.get("title") and not record.get("organization") and container_title:
            composite = container_title
        if composite:
            parsed = parse_info_cell(composite)
            for field in ("organization", "unit", "title", "position"):
                if parsed[field] and not record.get(field):
                    record[field] = parsed[field]
        for field in ("organization", "unit", "title", "position", "exam_place", "result"):
            record[field] = _clean(record.get(field, ""))
        record["status"], record["status_detail"] = split_status(record.get("status", ""))
        exam_text = record.get("exam_date", "") or ""
        if not record["title"] and not record["organization"]:
            if section == "exams" and (exam_text or record["exam_place"] or record["status"]):
                record["title"] = record["status"] or "Sınav / Mülakat"
            else:
                continue
        time_match = _TIME.search(exam_text)
        record["exam_time"] = f"{int(time_match.group(1)):02d}:{time_match.group(2)}" if time_match else ""
        record["applied_date"] = _parse_date(record.get("applied_date", "") or "")
        record["exam_date"] = _parse_date(exam_text)
        records.append(record)
    return records


def parse_pasted(section: str, text: str) -> list[dict]:
    """Kullanıcının Kariyer Kapısı tablosundan kopyalayıp yapıştırdığı satırlar.

    Her satır bir kayıt; hücreler sekme ya da ` | ` ile ayrılır: `Kurum Bilgisi | Durum | Değerlendirme Sonuçları`.
    Başlık satırı varsa atlanır. Sütun ayracı olmayan satır "Kurum Bilgisi" sayılır.
    """
    headers = ["Kurum Bilgisi", "Durum", "Değerlendirme Sonuçları"] if section != "exams" else ["Kurum Bilgisi", "Sınav Tarihi", "Sınav Yeri", "Durum"]
    rows = []
    for line in (text or "").splitlines():
        if not line.strip():
            continue
        cells = [cell.strip() for cell in (line.split("\t") if "\t" in line else re.split(r"\s+\|\s+", line))]
        if normalize_text(cells[0]).startswith("kurum bilgisi"):
            continue
        rows.append(cells)
    return normalize_rows(section, headers, rows)


def fingerprint(record: dict) -> str:
    """Aynı başvuruyu her aktarımda aynı kayda bağlayan anahtar: bölüm + kurum + ilan + pozisyon.

    Durum, sonuç ve tarih alanları anahtara girmez; değiştiklerinde yeni kayıt değil güncelleme olur.
    """
    fields = ["organization", "title", "position"] + (["exam_date"] if record["section"] == "exams" else [])
    key = "|".join(normalize_text(str(record.get(field) or "")).strip() for field in fields)
    return sha256(f"{record['section']}|{key}".encode("utf-8")).hexdigest()


def _stems(text: str) -> set[str]:
    return {word[:6] for word in re.sub(r"[^a-z0-9]+", " ", normalize_text(text)).split() if len(word) >= 4}


def match_job(db: Session, record: dict) -> tuple[int | None, str]:
    """Hesaptaki kaydı ilan havuzundaki ilanla eşleştirir; emin değilse "needs_review".

    Kurum adı aynı ve ilan başlığı büyük ölçüde örtüşüyorsa "matched". Bütün kaynak kopyaları taranır
    (başvuru çoğunlukla Kariyer Kapısı kopyasıyla örtüşür) ve sonuç, listede görünen asıl kayda bağlanır.
    """
    from .matching import _duplicate_groups
    from .sync import organization_key

    jobs = list(db.scalars(select(Job).where(Job.sector == "public", Job.archived_reason == "")).all())
    _, copies = _duplicate_groups(jobs)
    primary_of = {copy.id: primary for primary, members in copies.items() for copy in members}
    organization = organization_key(record.get("organization") or "")
    wanted = _stems(f"{record.get('title', '')}") - _stems(record.get("organization") or "")
    if not wanted:
        wanted = _stems(record.get("title") or record.get("organization") or "")
    best: dict[int, tuple[float, bool]] = {}
    for job in jobs:
        same_org = bool(organization) and organization_key(job.organization) == organization
        overlap = len(wanted & _stems(job.title)) / max(1, len(wanted))
        if not same_org and overlap < 0.75:
            continue
        if same_org and overlap < 0.34:
            continue  # aynı kurumun başka bir ilanı
        applied = record.get("applied_date")
        in_window = bool(applied and job.application_deadline and (job.application_start or date.min) <= applied <= job.application_deadline)
        if applied and job.application_deadline and not in_window:
            continue  # başvuru tarihi bu ilanın başvuru dönemine uymuyor
        target = primary_of.get(job.id, job.id)
        score = (2 * same_org + overlap + in_window, same_org and (in_window or overlap >= 0.6))
        if target not in best or score[0] > best[target][0]:
            best[target] = score
    if not best:
        return None, "unmatched"
    ranked = sorted(best.items(), key=lambda item: item[1][0], reverse=True)
    job_id, (score, confident) = ranked[0]
    unique = len(ranked) == 1 or ranked[1][1][0] < score
    return job_id, "matched" if confident and unique else "needs_review"


def store_records(db: Session, records: list[dict], now: datetime | None = None, source: str = "browser") -> dict:
    """Kayıtları ekler ya da günceller; aynı kayıt ikinci kez eklenmez.

    İlk kez görülen kayıt ve durumu/sonucu değişen kayıt "görülmedi" olarak işaretlenir; kullanıcı
    uygulamayı açtığında bunlar öne çıkarılır. Elle verilmiş kararlar ve notlar değiştirilmez.
    """
    from .matching import invalidate_cache

    now = now or clock.now()
    report = {"new": 0, "updated": 0, "changed": 0, "matched": 0, "needs_review": 0, "unmatched": 0}
    for record in records:
        key = fingerprint(record)
        row = db.scalar(select(AccountApplication).where(AccountApplication.section == record["section"], AccountApplication.fingerprint == key))
        status, result = (record.get("status") or "")[:200], (record.get("result") or "")[:300]
        if row is None:
            row = AccountApplication(section=record["section"], fingerprint=key, first_seen_at=now, last_seen_at=now,
                                     previous_status="", previous_result="", changed_at=now, acknowledged_at=None)
            db.add(row)
            report["new"] += 1
        else:
            report["updated"] += 1
            if (row.status or "") != status or (row.result or "") != result:
                row.previous_status, row.previous_result = row.status or "", row.result or ""
                row.changed_at, row.acknowledged_at = now, None
                report["changed"] += 1
        row.title = (record.get("title") or "")[:500]
        row.organization = (record.get("organization") or "")[:300]
        row.unit = (record.get("unit") or "")[:300]
        row.position = (record.get("position") or "")[:500]
        row.status, row.result = status, result
        row.status_detail = record.get("status_detail") or ""
        row.applied_date, row.exam_date = record.get("applied_date"), record.get("exam_date")
        row.exam_time, row.exam_place = record.get("exam_time", ""), (record.get("exam_place") or "")[:500]
        row.raw = json.dumps(record.get("raw") or {}, ensure_ascii=False)
        row.source = source
        row.last_seen_at = now
        if row.match_status != "confirmed":
            row.job_id, row.match_status = match_job(db, record)
        report[row.match_status if row.match_status in report else "matched"] += 1
        # Kesin eşleşen başvuruya yalnızca "Başvurdum" işareti eklenir; Kaydet, not, aşama ve uygunluk kararı değişmez.
        if row.section == "applications" and row.match_status in ("matched", "confirmed") and row.job_id:
            state = db.get(UserJobState, row.job_id)
            if state is None:
                db.add(UserJobState(job_id=row.job_id, applied=True, applied_at=now, muted=False, notes="", updated_at=now))
            elif not state.applied:
                state.applied, state.applied_at, state.updated_at = True, state.applied_at or now, now
                state.tracking = tracking_of(state)
    db.commit()
    invalidate_cache()
    return report


# ---------------------------------------------------------------------------
# Tarayıcı
# ---------------------------------------------------------------------------

# Oturum durumu: giriş bağlantısı görünüyor mu, hesap menüsünde hangi bağlantılar var.
_STATE_SCRIPT = """() => {
  const text = (el) => (el.innerText || el.textContent || el.title || '').replace(/\\s+/g, ' ').trim();
  const links = [...document.querySelectorAll('a, button')];
  return {
    login: links.some(el => /giris\\.turkiye\\.gov\\.tr/i.test(el.getAttribute('href') || '') || /e-devlet ile giri/i.test(text(el))),
    links: links.map(el => ({text: text(el).slice(0, 80), href: el.getAttribute('href') || ''})).filter(item => item.text),
  };
}"""
_TABLES_SCRIPT = """() => {
  const cellText = (cell) => (cell.innerText || cell.textContent || '').trim();
  const headerText = (cell) => (cell.innerText || cell.textContent || '').replace(/\\s+/g, ' ').trim();
  return [...document.querySelectorAll('table')].map(table => {
    let headers = [...table.querySelectorAll('thead th')].map(headerText);
    if (!headers.length || headers.every(h => !h)) {
      const scrollWrap = table.closest('.dataTables_scroll');
      if (scrollWrap) {
        const headThs = [...scrollWrap.querySelectorAll('.dataTables_scrollHead table thead th')];
        if (headThs.length) headers = headThs.map(headerText);
      }
    }
    let containerTitle = '';
    const card = table.closest('.card, .accordion-item, .panel');
    if (card && !card.closest('.modal')) {
      const h = card.querySelector('.card-header, .card-title, .accordion-header, .panel-heading, h2, h3, h4, h5');
      if (h) containerTitle = (h.innerText || h.textContent || '').trim();
    }
    return {
      headers,
      isModal: Boolean(table.closest('.modal')),
      containerTitle,
      rows: [...table.querySelectorAll('tbody tr')].map(row => [...row.querySelectorAll('td')].map(cellText)),
    };
  }).filter(table => table.headers.length);
}"""
_CARDS_SCRIPT = """() => {
  const clean = (el) => (el.innerText || el.textContent || '').trim();
  return [...document.querySelectorAll('.card, .accordion-item, .list-group-item')]
    .filter(el => !el.closest('nav, header, footer, aside, .sidebar, .navbar, .modal'))
    .filter(el => !el.querySelector('input:not([type="hidden"]), select'))
    .map(el => {
      const clone = el.cloneNode(true);
      clone.querySelectorAll('button, .btn, table, nav').forEach(node => node.remove());
      const head = el.querySelector('.card-header, .card-title, .accordion-header, h2, h3, h4, h5');
      const badges = [...el.querySelectorAll('.badge, [class*="badge"], [class*="status"], [class*="durum"]')]
        .map(b => clean(b)).filter(Boolean);
      return {
        heading: head ? clean(head) : '',
        text: (el.innerText || '').trim(),
        cleanText: (clone.innerText || clone.textContent || '').trim(),
        badges,
      };
    })
    .filter(card => (card.cleanText || card.text).length >= 20);
}"""
# Kişisel içerik değil; sayfa yapısı beklenenden farklıysa teşhis için: kaç tablo/kart var, başlıklar ne.
_STRUCTURE_SCRIPT = """() => ({
  tables: document.querySelectorAll('table').length,
  cards: document.querySelectorAll('.card').length,
  table_headers: [...document.querySelectorAll('table')].map(t => [...t.querySelectorAll('thead th')].map(el => (el.innerText || el.textContent || '').trim().slice(0, 40))).slice(0, 8),
  headers: [...document.querySelectorAll('table thead th')].map(el => (el.innerText || el.textContent || '').trim().slice(0, 40)).slice(0, 20),
  headings: [...document.querySelectorAll('h1,h2,h3,h4,h5')].map(el => (el.innerText || el.textContent || '').trim().slice(0, 60)).filter(Boolean).slice(0, 8),
})"""
_EMPTY_WORDS = ("kayit bulunamadi", "kayit yok", "veri mevcut degil", "veri bulunamadi", "gosterilecek kayit", "bulunmamaktadir", "no data", "henuz basvuru", "basvurunuz bulunm")
_LOADING_WORDS = ("yukleniyor", "isleniyor", "loading", "lutfen bekleyiniz")
_NEXT_PAGE = ".paginate_button.next:not(.disabled), .dt-paging-button.next:not(.disabled), li.next:not(.disabled) a"

LOGIN_MESSAGES = {
    "login_not_started": "Giriş yapılmadı: açılan pencerede “e-Devlet ile Giriş” bağlantısına tıklanmadı ve süre doldu. Hiçbir veri okunmadı.",
    "login_not_completed": "e-Devlet giriş sayfası açıldı ama giriş tamamlanıp Kariyer Kapısı'na dönülmedi; süre doldu. Hiçbir veri okunmadı.",
    "returned_without_session": "e-Devlet'ten Kariyer Kapısı'na dönüldü ancak site oturumu açık göstermedi (giriş bağlantısı hâlâ görünüyor). Hiçbir veri okunmadı.",
    "window_closed": "Tarayıcı penceresi giriş tamamlanmadan kapatıldı. Hiçbir veri okunmadı.",
    "menu_not_found": "Giriş yapıldı ancak hesap menüsünde Başvurularım / İptal Edilen Başvurularım / Sınavlarım bağlantıları bulunamadı; sayfa yapısı beklenenden farklı.",
    "session_ended": "Giriş yapıldı ancak bölümler okunurken oturum sona erdi; aktarım yarıda kaldı.",
}


def _where(url: str) -> str:
    """Adresin yalnızca alan adı ve yolu (sorgu parametreleri kimlik bilgisi taşıyabilir, kaydedilmez)."""
    parts = urlsplit(url or "")
    return f"{parts.hostname or ''}{parts.path or ''}"[:120]


def _section_links(links: list[dict]) -> dict[str, dict]:
    found: dict[str, dict] = {}
    for section, words in SECTIONS.items():
        for link in links:
            name = normalize_text(link["text"])
            if any(word in name for word in words) and not (section == "applications" and "iptal" in name):
                found[section] = link
                break
    return found


def _session_state(page) -> dict | None:
    try:
        state = page.evaluate(_STATE_SCRIPT)
    except Exception:
        return None  # sayfa geçişi sırasında değerlendirme başarısız olabilir
    sections = _section_links(state["links"])
    logout = any(re.search(r"cikis|oturumu kapat|logout", normalize_text(link["text"] + " " + link["href"])) for link in state["links"])
    state["sections"] = sections
    state["logged_in"] = not state["login"] and bool(sections or logout)
    return state


_CARD_SIGNAL = re.compile(
    r"\b(?:basvuru|onaylan|redded|iptal|bekliyor|tamamlan|incelen|degerlend|degerleme|"
    r"sinav|mulakat|kazan|giremedi|yerlestir|evrak)\b"
)
_CARD_LABELS = (
    ("organization", ("kurum adi", "kurum", "kurulus")),
    ("title", ("ilan adi", "ilan basligi", "ilan")),
    ("position", ("pozisyon", "unvan", "kadro")),
    ("applied_date", ("basvuru tarihi", "basvuru zamani")),
    ("exam_date", ("sinav tarihi", "mulakat tarihi", "tarih/saat", "tarih")),
    ("exam_place", ("sinav yeri", "mulakat yeri", "sinav adresi")),
    ("result", ("degerlendirme sonucu", "degerlendirme sonuclari", "degerleme sonuclari", "sonuc", "puan")),
    ("status", ("basvuru durumu", "durum", "asama")),
)


def _parse_cards(section: str, cards: list[dict]) -> list[dict]:
    """Tablo yerine kart düzeni kullanılan sayfalardan başvuru/sınav kayıtlarını çıkarır."""
    records = []
    for card in cards:
        raw_text = (card.get("cleanText") or card.get("text") or "").strip()
        norm_all = normalize_text(raw_text)
        if not raw_text or any(word in norm_all for word in _EMPTY_WORDS):
            continue
        lines = [_clean(line) for line in raw_text.splitlines() if _clean(line)]
        if len(lines) < 2 and not card.get("badges"):
            continue
        record: dict = {"section": section, "raw": {"Kart": _clean(raw_text)[:600]}}
        unlabeled: list[str] = []
        for line in lines:
            matched = False
            if ":" in line or "：" in line:
                sep = ":" if ":" in line else "："
                label, val = line.split(sep, 1)
                label_norm = normalize_text(label)
                for field, words in _CARD_LABELS:
                    if field not in record and any(word in label_norm for word in words):
                        record[field] = val.strip()
                        matched = True
                        break
            if not matched:
                unlabeled.append(line)

        if not record.get("status") and card.get("badges"):
            record["status"] = " · ".join(_clean(b) for b in card["badges"] if _clean(b))
        if not record.get("status"):
            for line in list(unlabeled):
                if _CARD_SIGNAL.search(normalize_text(line)):
                    record["status"] = line
                    unlabeled.remove(line)
                    break

        heading = _clean(card.get("heading") or "")
        info_lines = [line for line in unlabeled if line != record.get("status")]
        if not record.get("title") and not record.get("organization"):
            source_info = "\n".join(info_lines[:3]) if len(info_lines) >= 2 else (heading or "\n".join(info_lines))
            parsed = parse_info_cell(source_info)
            for field in ("organization", "unit", "title", "position"):
                if parsed[field]:
                    record[field] = parsed[field]

        for field in ("organization", "unit", "title", "position", "exam_place", "result"):
            record[field] = _clean(record.get(field, ""))
        record["status"], record["status_detail"] = split_status(record.get("status", ""))
        exam_text = record.get("exam_date", "") or ""
        record["applied_date"] = _parse_date(record.get("applied_date", "") or norm_all)
        record["exam_date"] = _parse_date(exam_text)
        time_match = _TIME.search(exam_text)
        record["exam_time"] = f"{int(time_match.group(1)):02d}:{time_match.group(2)}" if time_match else ""

        has_identity = bool(record["organization"] or record["title"])
        has_signal = bool(record["status"] or record["result"] or record["applied_date"] or record["exam_date"] or card.get("badges"))
        if has_identity and has_signal:
            records.append(record)
    return records


def _read_tables(page, section: str) -> tuple[list[dict], list[str], list[list[str]]]:
    """Açık sayfadaki tablo(lar)ı, varsa sayfalamayı izleyerek okur."""
    records, headers, all_headers, first_rows = [], [], [], set()
    for _ in range(40):
        tables = page.evaluate(_TABLES_SCRIPT)
        non_modal = [table for table in tables if not table.get("isModal")]
        active_tables = non_modal or tables
        signature = json.dumps([table["rows"][:1] for table in active_tables], ensure_ascii=False)
        if signature in first_rows:
            break  # "sonraki" düğmesi aynı sayfayı gösteriyor
        first_rows.add(signature)
        for table in active_tables:
            if table["headers"] and table["headers"] not in all_headers:
                all_headers.append(table["headers"])
            rows = [
                row for row in table["rows"]
                if (len(row) > 1 or not any(word in normalize_text(" ".join(row)) for word in _EMPTY_WORDS))
                and not any(word in normalize_text(" ".join(row)) for word in _LOADING_WORDS)
            ]
            parsed = normalize_rows(section, table["headers"], rows, container_title=table.get("containerTitle", ""))
            if parsed:
                headers = table["headers"] or headers
                records.extend(parsed)
            elif not headers and table["headers"]:
                headers = table["headers"]
        following = page.locator(_NEXT_PAGE).first
        try:
            if not following.count() or not following.is_visible():
                break
            following.click(timeout=5000)
            page.wait_for_timeout(1200)
        except Exception:
            break
    return records, headers, all_headers


def read_account(on_status=None, login_wait: int = LOGIN_WAIT_SECONDS, *, start_url: str = START_URL, site_host: str = SITE_HOST,
                 headless: bool = False, on_tick=None) -> dict:
    """Görünür tarayıcıyı açar, kullanıcının girişini bekler ve üç bölümü okur.

    `on_tick` yalnızca testler içindir (her denetimde açık sayfa ile çağrılır).
    """
    from .kariyerkapisi import _playwright_event_loop_policy, sync_playwright

    say = on_status or (lambda message: None)
    outcome: dict = {"records": [], "sections": {}, "menu": [], "phase": "login", "path": []}

    def visited(url: str) -> None:
        place = _where(url)
        if place and (not outcome["path"] or outcome["path"][-1] != place) and len(outcome["path"]) < 40:
            outcome["path"].append(place)

    with _playwright_event_loop_policy(), sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=headless)
        try:
            context = browser.new_context(locale="tr-TR")
            page = context.new_page()
            page.goto(start_url, wait_until="domcontentloaded", timeout=45000)
            started = time.monotonic()
            left_site = returned = False
            state = None
            say("Açılan pencerede “e-Devlet ile Giriş” bağlantısına tıkla ve kendi bilgilerinle giriş yap. Şifren uygulamaya ulaşmaz.")
            while True:
                pages = [item for item in context.pages if not item.is_closed()]
                if not pages:
                    outcome["error_code"] = "window_closed"
                    break
                page = pages[-1]
                visited(page.url)
                host = urlsplit(page.url).hostname or ""
                on_site = host == site_host or host.endswith("." + site_host)
                remaining = max(0, int(login_wait - (time.monotonic() - started)))
                clock_text = f"{remaining // 60}:{remaining % 60:02d}"
                if on_site:
                    returned = returned or left_site
                    state = _session_state(page)
                    if state and state["logged_in"]:
                        break
                    say(("e-Devlet'ten dönüldü; Kariyer Kapısı oturumu denetleniyor… " if returned
                         else "Giriş bekleniyor: pencerede “e-Devlet ile Giriş” bağlantısına tıkla. ") + f"(kalan süre {clock_text})")
                else:
                    left_site = True
                    say(f"e-Devlet giriş sayfasındasın; girişini tamamla, pencere kendiliğinden kapanmaz. (kalan süre {clock_text})")
                if remaining <= 0:
                    outcome["error_code"] = "returned_without_session" if returned else "login_not_completed" if left_site else "login_not_started"
                    break
                if on_tick:
                    on_tick(page)
                try:
                    page.wait_for_timeout(1000)
                except Exception:
                    pass  # pencere kapatıldıysa bir sonraki turda anlaşılır
            if outcome.get("error_code"):
                outcome["error"] = LOGIN_MESSAGES[outcome["error_code"]]
                return outcome

            outcome["phase"] = "read"
            say("Giriş algılandı. Bölümler okunuyor; pencereyi kapatma…")
            try:
                page.wait_for_load_state("networkidle", timeout=15000)
            except Exception:
                pass
            state = _session_state(page) or state
            outcome["menu"] = sorted({link["text"] for link in state["links"]})[:80]
            home = page.url
            if not state["sections"]:
                outcome["error_code"] = "menu_not_found"
                outcome["error"] = LOGIN_MESSAGES["menu_not_found"]
                return outcome
            for section in SECTIONS:
                label = SECTION_LABELS[section]
                link = state["sections"].get(section)
                if link is None:
                    outcome["sections"][section] = {"status": "not_found", "count": 0, "detail": f"Hesap menüsünde “{label}” bağlantısı bulunamadı."}
                    continue
                say(f"{label} okunuyor…")
                try:
                    href = link["href"]
                    if href and not href.startswith(("#", "javascript")):
                        page.goto(urljoin(home, href), wait_until="domcontentloaded", timeout=30000)
                    else:
                        page.get_by_text(link["text"], exact=True).first.click(timeout=10000, force=True)
                    try:
                        page.wait_for_load_state("networkidle", timeout=20000)
                    except Exception:
                        pass
                    visited(page.url)
                    current = _session_state(page)
                    if current and current["login"]:
                        outcome["error_code"] = "session_ended"
                        outcome["error"] = LOGIN_MESSAGES["session_ended"]
                        return outcome
                    try:  # tablo satırları ya da kartlar sunucudan sonradan gelir
                        page.wait_for_function(
                            """() => {
                              const jqIdle = !window.jQuery || window.jQuery.active === 0;
                              const proc = [...document.querySelectorAll('.dataTables_processing')].some(el => el.offsetParent !== null);
                              if (!jqIdle || proc) return false;
                              const rows = [...document.querySelectorAll('table tbody tr')].filter(tr => !tr.closest('.modal'));
                              const hasRealRow = rows.some(tr => !/yukleniyor|isleniyor|loading|lutfen bekleyiniz/i.test(
                                (tr.innerText || '').normalize('NFD').replace(/[\\u0300-\\u036f]/g, '')
                              ));
                              const cards = [...document.querySelectorAll('.card, .accordion-item')].filter(
                                el => !el.closest('nav, header, footer, aside, .sidebar, .navbar, .modal') && (el.innerText || '').trim().length >= 30
                              );
                              return hasRealRow || cards.length > 0;
                            }""",
                            timeout=15000,
                        )
                    except Exception:
                        pass
                    records, headers, all_headers = _read_tables(page, section)
                    if not records:
                        cards = page.evaluate(_CARDS_SCRIPT)
                        records = _parse_cards(section, cards)
                    body = normalize_text(page.inner_text("body")[:30000])
                    empty = any(word in body for word in _EMPTY_WORDS)
                    status = "ok" if records else "empty" if empty else "unreadable"
                    info = {"status": status, "count": len(records), "columns": headers, "detail": ""}
                    if len(all_headers) > 1:
                        info["all_columns"] = all_headers
                    if status == "unreadable":
                        info["detail"] = "Sayfa açıldı ancak tablo bulunamadı; sayfa yapısı beklenenden farklı."
                    if not records:
                        info["structure"] = page.evaluate(_STRUCTURE_SCRIPT)
                    outcome["sections"][section] = info
                    outcome["records"].extend(records)
                except Exception as error:
                    outcome["sections"][section] = {"status": "error", "count": 0, "detail": f"Bölüm okunamadı ({type(error).__name__}: {str(error).splitlines()[0][:120]})."}
        finally:
            browser.close()
    return outcome


# ---------------------------------------------------------------------------
# Durum ve arka plan çalıştırma
# ---------------------------------------------------------------------------

def load_state(db: Session) -> dict:
    row = db.get(AppSetting, SETTING_KEY)
    try:
        return json.loads(row.value) if row and row.value else {}
    except ValueError:
        return {}


def _save_state(db: Session, state: dict) -> None:
    row = db.get(AppSetting, SETTING_KEY)
    if row is None:
        row = AppSetting(key=SETTING_KEY)
        db.add(row)
    row.value = json.dumps(state, ensure_ascii=False)
    db.commit()


def can_open_browser() -> tuple[bool, str]:
    if os.getenv("RENDER") or os.getenv("CI"):
        return False, "Bu işlem yalnızca uygulama kendi bilgisayarında çalışırken yapılabilir; sunucuda tarayıcı penceresi açılamaz."
    return True, ""


class ImportManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.state = {"running": False, "message": ""}

    def start(self) -> bool:
        with self._lock:
            if self.state["running"]:
                return False
            self.state = {"running": True, "message": "Tarayıcı açılıyor…"}
        threading.Thread(target=self._run, name="careerpilot-kk-import", daemon=True).start()
        return True

    def _run(self) -> None:
        try:
            run_import(on_status=lambda message: self.state.update(message=message))
        except Exception as error:  # pragma: no cover
            logger.exception("Kariyer Kapısı import failed")
            detail = str(error).splitlines()[0][:200] if str(error) else ""
            message = f"Aktarım başlatılamadı ({type(error).__name__}): {detail}"
            if "Executable doesn't exist" in str(error) or "playwright install" in str(error):
                message = "Tarayıcı (Chromium) kurulu değil. Komut satırında `python -m playwright install chromium` çalıştırıp yeniden dene."
            self.state["message"] = message
            self._record_failure(message)
        finally:
            self.state["running"] = False

    @staticmethod
    def _record_failure(message: str) -> None:
        from .database import SessionLocal

        try:
            with SessionLocal() as db:
                state = load_state(db)
                state["last_attempt"] = {"at": clock.now().isoformat(timespec="seconds"), "sections": {}, "error": message, "error_code": "browser_failed", "phase": "start"}
                _save_state(db, state)
        except Exception:  # pragma: no cover
            logger.exception("Kariyer Kapısı failure could not be recorded")


import_manager = ImportManager()


def _finish(db: Session, outcome: dict, source: str) -> dict:
    state = load_state(db)
    now = clock.now().isoformat(timespec="seconds")
    summary = {
        "at": now, "source": source, "sections": outcome["sections"], "error": outcome.get("error"),
        "error_code": outcome.get("error_code"), "phase": outcome.get("phase"),
        # Yalnızca alan adı + yol: girişin hangi adımda kaldığını gösterir (kişisel veri içermez).
        "path": outcome.get("path", []),
    }
    read_ok = [name for name, info in outcome["sections"].items() if info["status"] in ("ok", "empty")]
    if outcome["records"]:
        summary["stored"] = store_records(db, outcome["records"], source=source)
    if read_ok and not outcome.get("error"):
        state["last_success"] = now
        state["verified"] = state.get("verified") or bool(outcome["records"])
    if outcome.get("phase") == "read" and (not read_ok or outcome.get("error")):
        # Kişisel içerik değil, yalnızca menü başlıkları: yapı farkını teşhis etmek için.
        summary["menu"] = outcome.get("menu", [])
    state["last_attempt"] = summary
    _save_state(db, state)
    return summary


def run_import(on_status=None) -> dict:
    from .database import SessionLocal

    outcome = read_account(on_status=on_status)
    with SessionLocal() as db:
        summary = _finish(db, outcome, "browser")
    if on_status:
        on_status(outcome.get("error") or "Aktarım tamamlandı.")
    return summary


def import_pasted(db: Session, section: str, text: str) -> dict:
    """Kullanıcının yapıştırdığı tablo satırlarını aktarır (tarayıcı aktarımının yedeği)."""
    records = parse_pasted(section, text)
    outcome = {
        "records": records, "phase": "read", "path": [],
        "sections": {section: {"status": "ok" if records else "unreadable", "count": len(records), "columns": [],
                               "detail": "" if records else "Yapıştırılan metinden kayıt çıkarılamadı. Her satır: Kurum Bilgisi | Durum | Değerlendirme Sonuçları"}},
    }
    return _finish(db, outcome, "paste")


def acknowledge(db: Session, record_id: int | None = None) -> int:
    """Değişikliği "gördüm" olarak işaretler (tek kayıt ya da hepsi)."""
    rows = db.scalars(select(AccountApplication).where(AccountApplication.acknowledged_at.is_(None))).all()
    count = 0
    for row in rows:
        if record_id is None or row.id == record_id:
            row.acknowledged_at = clock.now()
            count += 1
    db.commit()
    return count


def change_text(row: AccountApplication) -> str:
    """"Başvuru Bekliyor → Aday KPSS Puan Sıralamasına Giremedi" ya da ilk aktarımda yalnızca güncel durum."""
    current = " · ".join(part for part in (row.status, row.result) if part)
    previous = " · ".join(part for part in (row.previous_status, row.previous_result) if part)
    return f"{previous} → {current}" if previous else current


def days_since_import(db: Session, today: date | None = None) -> int | None:
    last = load_state(db).get("last_success")
    if not last:
        return None
    return ((today or clock.today()) - datetime.fromisoformat(last).date()).days


def overview(db: Session) -> dict:
    state = load_state(db)
    rows = db.scalars(select(AccountApplication).order_by(AccountApplication.changed_at.desc().nullslast(), AccountApplication.id.desc())).all()
    jobs = {job.id: job for job in db.scalars(select(Job).where(Job.id.in_([row.job_id for row in rows if row.job_id]))).all()} if rows else {}
    allowed, reason = can_open_browser()
    age = days_since_import(db)
    return {
        "verified": bool(state.get("verified")),
        "last_success": state.get("last_success"),
        "last_attempt": state.get("last_attempt"),
        "days_since_import": age,
        "stale": age is None or age >= STALE_AFTER_DAYS,
        "stale_after_days": STALE_AFTER_DAYS,
        "login_wait_minutes": LOGIN_WAIT_SECONDS // 60,
        "running": import_manager.state["running"],
        "message": import_manager.state["message"],
        "can_import_here": allowed, "cannot_import_reason": reason,
        "items": [{
            "id": row.id, "section": row.section, "section_label": SECTION_LABELS[row.section], "title": row.title,
            "organization": row.organization, "unit": row.unit or "", "position": row.position or "",
            "status": row.status, "status_detail": row.status_detail or "", "result": row.result,
            "previous_status": row.previous_status or "", "previous_result": row.previous_result or "",
            "is_new": not (row.previous_status or row.previous_result) and row.acknowledged_at is None,
            "unseen": row.acknowledged_at is None, "change": change_text(row),
            "changed_at": row.changed_at.isoformat(timespec="seconds") if row.changed_at else None,
            "applied_date": row.applied_date.isoformat() if row.applied_date else None,
            "exam_date": row.exam_date.isoformat() if row.exam_date else None, "exam_time": row.exam_time, "exam_place": row.exam_place,
            "job_id": row.job_id, "job_title": jobs[row.job_id].title if row.job_id in jobs else None,
            "match_status": row.match_status, "source": row.source or "browser",
            "first_seen_at": row.first_seen_at.isoformat(timespec="seconds"),
            "last_seen_at": row.last_seen_at.isoformat(timespec="seconds"),
        } for row in rows],
    }


if __name__ == "__main__":
    from .database import Base, engine
    from .migrate import migrate

    migrate()
    Base.metadata.create_all(bind=engine)
    print(json.dumps(run_import(on_status=print), ensure_ascii=False, indent=2, default=str))

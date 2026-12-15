"""Kamu ilanlarını aday profiliyle karşılaştıran temkinli ön eleme motoru.

Kurallar:
- Eğitim, KPSS ve diğer zorunlu şartlar AYRI değerlendirilir; her biri met / not_met / unknown.
- Motor belirli bir bölüme bağlı değildir; adayın bölümü, fakültesi, öğrenim düzeyi ve
  bütün KPSS puan türleri profilden okunur.
- "Tercihen / avantaj / puanlamada" ifadeleri zorunlu şart sayılmaz.
- Vatandaşlık, askerlik, adli sicil, güvenlik soruşturması gibi genel kamu şartları
  `general_conditions` alanında gösterilir; asla `unknown_conditions` listesine girmez.
- Profilde olmayan bilgi uydurulmaz: None = bilinmiyor.
- Sonuç bir ön elemedir; başvuru/atama garantisi vermez.
"""

from . import clock
from datetime import date
import json
import re
from functools import lru_cache
import unicodedata

from .kariyerkapisi import _label_values


UNVERIFIED_QUALIFICATION_CODES = {"4531"}
# ÖSYM merkezi yerleştirme "herhangi bir program" nitelik kodları -> öğrenim düzeyi
ANY_PROGRAM_CODES = {"2001": 1, "3001": 2, "4001": 3}
KNOWN_CODE_LABELS = {
    "2001": "Ortaöğretim kurumlarının herhangi bir alanından mezun olmak",
    "3001": "Herhangi bir ön lisans programından mezun olmak",
    "4001": "Herhangi bir lisans programından mezun olmak",
}
LEVEL_NAMES = {0: "ilköğretim", 1: "ortaöğretim (lise)", 2: "ön lisans", 3: "lisans", 4: "yüksek lisans", 5: "doktora"}
# KPSS B grubu puan türleri ile öğrenim düzeyi eşleşmesi
LEVEL_KPSS_TYPE = {1: "P94", 2: "P93", 3: "P3"}

PREFERENCE_MARKERS = (
    "tercihen", "tercih sebebi", "tercih nedeni", "tercih sebep", "tercih neden", "tercih kriter", "tercih edilir", "tercih edilecek",
    "tercih olunur", "avantaj", "puanlamada", "puanlamaya", "dikkate alin",
    "ek puan", "oncelik verilir", "oncelikli olarak",
)

GENERAL_CONDITIONS = (
    (r"turk vatandasi", "Türk vatandaşı olmak"),
    (r"askerlik", "Askerlik durumu"),
    (r"adli sicil", "Adli sicil kaydı"),
    (r"guvenlik sorusturmasi", "Güvenlik soruşturması (kurum yürütür)"),
    (r"arsiv arastirmasi", "Arşiv araştırması (kurum yürütür)"),
    (r"\b657\b", "657 sayılı Kanun'un genel hükümleri"),
    (r"saglik kurulu|saglik sarti|saglik durumu", "Sağlık şartı"),
)

ACADEMIC_MARKERS = (
    "ogretim elemani", "ogretim uyesi", "ogretim gorevlisi", "arastirma gorevlisi",
    "akademik personel", "profesor", "docent", "doktor ogretim",
    "ars. gor", "ars.gor", "ars gor", "ogr. gor", "ogr.gor", "dr. ogr", "dr.ogr", "ogr. uyesi", "prof. dr", "doc. dr",
)

# İlanlarda sık geçen bölüm/alan kökleri. Adayın bölümü ilanda yokken bunlardan biri
# sayılmışsa ilan başka bölümleri arıyor demektir.
FIELD_TERMS = (
    "bilgisayar", "yazilim", "bilisim", "yapay zeka", "cevre", "insaat", "makine", "elektrik",
    "elektronik", "endustri", "kimya", "harita", "jeoloji", "maden", "metalurji", "malzeme",
    "gida", "biyomedikal", "mekatronik", "otomotiv", "ucak", "gemi", "petrol", "jeofizik",
    "fizik", "nukleer", "tekstil", "ziraat", "orman", "peyzaj", "enerji sistemleri", "mimarlik",
    "sehir ve bolge planlama", "hukuk", "iktisat", "isletme", "maliye", "ekonomi", "ekonometri",
    "kamu yonetimi", "siyaset bilimi", "siyasal bilgiler", "uluslararasi iliskiler",
    "calisma ekonomisi", "muhasebe", "bankacilik", "kutuphanecilik", "bilgi ve belge",
    "matematik", "istatistik", "biyoloji", "psikoloji", "sosyoloji", "sosyal hizmet",
    "veteriner", "eczacilik", "hemsirelik", "ebelik", "fizyoterapi", "beslenme", "diyetetik",
    "iletisim", "gazetecilik", "halkla iliskiler", "tip fakultesi", "dis hekimligi", "tarih",
    "cografya", "arkeoloji", "sanat tarihi", "ilahiyat", "turk dili", "edebiyat", "mutercim",
    "tercumanlik", "ogretmenlig", "egitim fakultesi", "iktisadi ve idari bilimler", "iibf",
    "spor bilimleri", "beden egitimi", "turizm", "lojistik", "is sagligi", "acil yardim",
    "cocuk gelisimi", "adalet", "buro yonetimi", "laborant", "anestezi", "ilk ve acil",
    "grafik", "nufus ve vatandaslik", "cagri merkezi",
)
# Aynı "tür" sözcüğünü paylaşan bölüm listeleri: "Bilgisayar, Yazılım ve Elektronik Mühendisliği"
DEPARTMENT_TYPE_WORDS = ("muhendis", "ogretmen", "tekniker", "teknisyen", "teknoloji", "bilimleri", "bilimi")
# Birbirine yakın sayılan alanlar: ilan yalnızca yakın alanı sayıyorsa sonuç "doğrulanmalı" olur.
RELATED_FIELDS = (
    {"bilgisayar", "yazilim", "bilisim", "yapay zeka"},
    {"elektrik", "elektronik"},
    {"iktisat", "ekonomi", "ekonometri"},
    {"metalurji", "malzeme"},
    {"harita", "jeoloji", "jeofizik"},
)
# Unvandan anlaşılan meslekler (ilan metni okunamadığında başlık/pozisyon üzerinden ön eleme)
PROFESSION_TERMS = {
    "avukat": "Avukat", "psikolog": "Psikolog", "hemsire": "Hemşire", "ebe": "Ebe", "tabip": "Tabip",
    "veteriner": "Veteriner hekim", "eczaci": "Eczacı", "ogretmen": "Öğretmen", "mimar": "Mimar",
    "kutuphaneci": "Kütüphaneci", "sosyolog": "Sosyolog", "diyetisyen": "Diyetisyen",
    "fizyoterapist": "Fizyoterapist", "sosyal calismaci": "Sosyal çalışmacı", "biyolog": "Biyolog",
    "kimyager": "Kimyager", "istatistikci": "İstatistikçi", "imam": "İmam", "dis hekimi": "Diş hekimi",
    "saglik teknikeri": "Sağlık teknikeri", "laborant": "Laborant", "arkeolog": "Arkeolog",
    "sehir plancisi": "Şehir plancısı", "cocuk gelisimci": "Çocuk gelişimci",
    "ucak pilotu": "Uçak pilotu", "helikopter pilotu": "Helikopter pilotu", "sozlesmeli pilot": "Pilot",
    "uzman erbas": "Uzman erbaş",
}


_TURKISH_FOLD = str.maketrans({"ı": "i", "İ": "i", "ş": "s", "ğ": "g", "ü": "u", "ö": "o", "ç": "c"})


def normalize_text(value):
    return _normalize_cached(value) if isinstance(value, str) and value else ""


@lru_cache(maxsize=4096)
def _normalize_cached(value: str) -> str:
    # Aynı ilan metni her kadro ve her şart için yeniden sadeleştirilir; sonuç önbelleğe alınır.
    value = unicodedata.normalize("NFKD", value.translate(_TURKISH_FOLD).casefold())
    return "".join(char for char in value if not unicodedata.combining(char))


def _job_value(job, key, default=""):
    if isinstance(job, dict):
        return job.get(key, default)
    return getattr(job, key, default)


_LIST_MARKER = re.compile(r"^\s*(?:[a-zçğıöşü]{1,2}[\)\.]|\d{1,2}[\)\.\-]|[-•–▪*])\s+", re.I)


# "2.2 Tercih Nedenleri", "3 SINAV": numaralı bölüm başlığı; önceki maddeye eklenmez.
_HEADING_LINE = re.compile(r"^\d{1,2}(?:\.\d{1,2})+\.?\s+\S|^\d{1,2}[.)]?\s+[A-ZÇĞİÖŞÜ]{3,}(?:\s|$)")


def reflow_text(text):
    """PDF'den gelen satır sonu kırılmalarını cümle bütünlüğü için birleştirir."""
    lines = [line.rstrip() for line in (text or "").splitlines()]
    out = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            out.append("")
            continue
        previous = out[-1] if out else ""
        if (
            previous
            and len(previous) >= 45
            and not re.search(r"[.;:!?]$", previous)
            and not _LIST_MARKER.match(stripped)
            and not _HEADING_LINE.match(stripped)
            and not re.match(r"^[^:：]{2,40}[:：]\s*\S", stripped)
        ):
            out[-1] = f"{previous} {stripped}"
        else:
            out.append(stripped)
    return "\n".join(out)


def _sentences(text):
    return [part.strip() for part in re.split(r"(?<=[.!?])\s+|\n+", text or "") if part.strip()]


def _is_preference(normalized_sentence):
    return any(marker in normalized_sentence for marker in PREFERENCE_MARKERS)


_PREFERENCE_HEADING = re.compile(r"tercih (?:neden|sebep|kriter)|tercih edilecek nitelik|tercih edilen nitelik|aranan tercihi? nitelik")
_SECTION_HEADING = re.compile(r"^(?:\d{1,2}(?:\.\d{1,2}){0,3}[.)]?|[ivx]{1,4}[.)])\s+\S")


@lru_cache(maxsize=512)
def _preference_section_lines(description: str) -> tuple[str, ...]:
    inside, lines = False, []
    for line in (description or "").splitlines():
        normalized = " ".join(normalize_text(line).split())
        if not normalized:
            continue
        heading = len(normalized) <= 160 and not re.search(r"(?:olmak|bilmek|,|;)\s*\.?$", normalized)
        if heading and _PREFERENCE_HEADING.search(normalized):
            inside = True
            continue
        if inside and heading and _SECTION_HEADING.match(normalized):
            inside = False
        if inside:
            lines.append(normalized)
    return tuple(lines)


def in_preference_section(description: str, normalized_sentence: str) -> bool:
    """Cümle bir "Tercih nedenleri / tercih sebepleri" başlığının altındaki maddelerden mi?

    Bu maddeler tek tek "tercih" sözcüğü taşımaz ("İlgili alanda lisansüstü eğitime sahip olmak")
    ama başlıkları gereği zorunlu şart değildir. Bölüm, bir sonraki numaralı başlıkta biter.
    """
    sentence = " ".join(normalized_sentence.split())
    lines = _preference_section_lines(description)
    if len(sentence) < 12 or not lines:
        return False
    if sentence in " ".join(lines):
        return True
    # PDF satır kırılmaları cümleyi bir sonraki başlıkla birleştirebilir: cümlenin büyük bölümü
    # bölümdeki bir maddeden oluşuyorsa yine o maddedir.
    return any(len(line) >= 20 and line in sentence and len(line) >= 0.6 * len(sentence) for line in lines)


def _has_term(text, term):
    return re.search(rf"(?<![a-z]){re.escape(term)}(?![a-z])", text) is not None


def _extract_codes(job, description):
    raw = set(re.findall(r"(?<!\d)(\d{4})(?!\d)", str(_job_value(job, "qualification_codes", "") or "")))
    for line in [str(_job_value(job, "education_requirement", "") or ""), *description.splitlines()]:
        if "nitelik kod" in normalize_text(line):
            raw.update(re.findall(r"(?<!\d)(\d{4})(?!\d)", line))
        elif re.fullmatch(r"\s*(?:2001|3001|4001)\s*", line):
            raw.add(line.strip())
        elif "mezun" in normalize_text(line):
            raw.update(code for code in re.findall(r"\(\s*(\d{4})\s*\)", line) if code in ANY_PROGRAM_CODES)
    return sorted(code for code in raw if not 1900 <= int(code) <= 2100)


_KPSS_TYPE = re.compile(r"(?:kpss\s*-?\s*|(?<![a-z0-9]))p\s*-?\s*\(?\s*(\d{1,3})(?!\d)")


def _extract_kpss_types(job, sentences):
    stored = normalize_text(str(_job_value(job, "kpss_score_type", "") or ""))
    found = [f"P{int(number)}" for number in _KPSS_TYPE.findall(stored)]
    if found and _job_value(job, "position_specific", False):
        # Kadro satırının kendi puan türü varsa diğer satırların türleri karışmasın.
        sentences = []
    for _, normalized in sentences:
        if "kpss" in normalized:
            found.extend(f"P{int(number)}" for number in _KPSS_TYPE.findall(normalized))
    valid = {value for value in found if 1 <= int(value[1:]) <= 130}
    return sorted(valid, key=lambda value: int(value[1:]))


_MIN_SCORE_PATTERNS = (
    re.compile(r"(?:en az|asgari|taban)\s*(?<!\d)(\d{2,3}(?:[.,]\d+)?)(?!\s*(?:yil|yas|ay\b|gun|kisi|kat))"),
    re.compile(r"(?<![\d.,/])(\d{2,3}(?:[.,]\d+)?)\s*(?:\([^)]{0,25}\)\s*)?(?:puan\s*)?(?:ve\s+)?(?:uzeri|uzerinde|ustu|ustunde|daha (?:fazla|yukari))"),
)


def _extract_kpss_minimum(job, sentences):
    stored = _job_value(job, "kpss_min_score", None)
    if stored is not None:
        return float(stored)
    for _, normalized in sentences:
        if "kpss" not in normalized:
            continue
        for pattern in _MIN_SCORE_PATTERNS:
            for match in pattern.finditer(normalized):
                value = float(match.group(1).replace(",", "."))
                if 40 <= value <= 100:
                    return value
    return None


_FIELD_PATTERNS = {
    "quota": re.compile(r"^\s*(?:Kontenjan|Adet|Kişi Sayısı)\s*[:：]\s*(.+)$", re.I | re.M),
    "position": re.compile(r"^\s*(?:Pozisyon / unvan|Pozisyon|Ünvan|Unvan)\s*[:：]\s*(.+)$", re.I | re.M),
    "start_date": re.compile(r"^\s*(?:Başvuru başlangıcı|Başvuru Başlangıç Tarihi)\s*[:：]\s*(.+)$", re.I | re.M),
}


@lru_cache(maxsize=2048)
def _field_from_description(description, key):
    parsed = _label_values(description)
    if key in parsed:
        return parsed[key]
    pattern = _FIELD_PATTERNS.get(key)
    if pattern and description:
        match = pattern.search(description)
        if match and match.group(1).strip():
            return match.group(1).strip()
    return ""


def _has_zero_score_fallback(description):
    normalized = normalize_text(description)
    return (
        "yabanci dil puani olmayan" in normalized
        and "0 (sifir)" in normalized
        and "olarak degerlendirilecektir" in normalized
    )


SPECIAL_GROUPS = (
    ("eski hukumlu", "eski hükümlü / terörle mücadelede yaralanan"),
    ("engelli", "engelli (EKPSS)"),
)


def _special_group(title: str, description: str):
    """Yalnızca belirli statüdeki adaylara açık ilanları tanır."""
    head = normalize_text(f"{title} {description[:500]}")
    title_norm = normalize_text(title)
    for key, label in SPECIAL_GROUPS:
        if key in title_norm or (key == "engelli" and "ekpss" in title_norm) or re.search(
            rf"{key}[^.]{{0,160}}\balim", head
        ):
            return key, label
    return None


_MONTHS = r"ocak|subat|mart|nisan|mayis|haziran|temmuz|agustos|eylul|ekim|kasim|aralik"


def _header_only(title: str, description: str) -> bool:
    """Metin yalnızca liste başlığından (kurum + başlık + tarih aralığı) mı oluşuyor?"""
    text = " ".join(normalize_text(description).split())
    if len(text) >= 400:
        return False
    head = " ".join(normalize_text(title).split())
    if head:
        text = text.replace(head, " ")
    if re.search(r"mezun|kpss|sart|olmak|lisans|puan|bolum|ogrenim", text):
        return False
    text = re.sub(rf"\b(?:{_MONTHS})\b|[\d\W_]+", " ", text)
    return len(" ".join(text.split())) < 60


def is_academic_listing(title: str, position: str = "") -> bool:
    text = normalize_text(f"{title or ''} {position or ''}")
    return any(marker in text for marker in ACADEMIC_MARKERS)


def detect_recruitment_method(title: str, description: str) -> str:
    """İlan metnini esas alarak alım yöntemini tespit eder."""
    text = normalize_text(f"{title or ''} {description or ''}")

    if is_academic_listing(title):
        return "Akademik personel alımı"
    if re.search(r"yazili\s+(?:ve(?:ya)?\s+)?sozlu\s+sinav\s+yapil(?:maksizin|madan)|sinavsiz\s+olarak|kpss\s*\(?b\)?\s+grubu\s+puan\s+siralamasi\s+esas", text):
        return "KPSS puan sıralaması"
    if re.search(r"kpss\s+puan\s+siralamasi.*sozlu\s+sinav|sozlu\s+sinav\s+sonucuna\s+gore|kpss.*puani.*esas\s+alin.*sozlu\s+sinav", text):
        return "KPSS puan sıralaması + sözlü sınav"
    if re.search(r"giris\s+sinavi|yarisma\s+sinavi|uzman\s+yardimciligi\s+giris|sozlesmeli\s+muhendis\s+ve\s+tekniker\s+giris", text):
        return "Kurum Giriş Sınavı"
    if re.search(r"kpss\s+merkezi\s+yerlestirme|osym\s+yerlestirme", text):
        return "KPSS merkezi yerleştirme"
    if re.search(r"sozlesmeli\s+bilisim\s+personeli", text):
        return "Sözleşmeli bilişim personeli alımı"
    if re.search(r"isci\s+alim|surekli\s+isci|\bisci\b", text):
        return "İşçi alımı"
    if re.search(r"kpss\s+puaniyla|kpss\s+puani\s+esas\s+alin|kpss\s+puan\s+siralamasi", text):
        return "KPSS puan sıralaması"
    return "Kurum alımı"


def detect_application_status(start_date: date | None, end_date: date | None, today: date | None = None) -> str:
    """Eldeki tarihlerin desteklediği başvuru durumunu döndürür."""
    if today is None:
        today = clock.today()
    if end_date and end_date < today:
        return "Başvuru Sona Erdi"
    if start_date and start_date > today:
        return "Başvuru Başlamadı"
    if end_date:
        # Son başvuru tarihi geçmediyse ve başlangıç ileri bir tarih değilse başvuru açıktır.
        return "Başvuru Açık"
    return "Tarih belirtilmemiş"


# ----------------------------------------------------------------------------
# Aday tarafı: öğrenim düzeyi, bölüm ve fakülte desenleri
# ----------------------------------------------------------------------------

def degree_level(degree: str) -> int | None:
    text = normalize_text(degree)
    if not text.strip():
        return None
    if "doktora" in text:
        return 5
    if "yuksek lisans" in text or "lisansustu" in text or "master" in text:
        return 4
    if "on lisans" in text or "onlisans" in text or "meslek yuksek" in text:
        return 2
    if "lisans" in text or "universite" in text:
        return 3
    if "lise" in text or "ortaogretim" in text:
        return 1
    if "ilkogretim" in text or "ortaokul" in text or "ilkokul" in text:
        return 0
    return None


def _department_names(candidate) -> list[str]:
    names = [candidate.get("department", "")]
    names.extend(re.split(r"[,;\n]", str(candidate.get("department_aliases") or "")))
    cleaned = []
    for name in names:
        value = re.sub(r"\s+", " ", normalize_text(name)).strip()
        value = re.sub(r"\s+(?:bolumu|programi|anabilim dali)$", "", value)
        if len(value) >= 3 and value not in cleaned:
            cleaned.append(value)
    return cleaned


def _department_patterns(names: list[str]) -> list[re.Pattern]:
    patterns = []
    for name in names:
        words = name.split()
        type_index = next(
            (index for index, word in enumerate(words) if index and word.startswith(DEPARTMENT_TYPE_WORDS)),
            None,
        )
        if type_index is not None:
            stem = r"\s+".join(re.escape(word) for word in words[:type_index])
            type_word = next(root for root in DEPARTMENT_TYPE_WORDS if words[type_index].startswith(root))
            # "bilgisayar mühendisliği", "bilgisayar mühendisi" ve
            # "bilgisayar, yazılım ve elektronik mühendisliği" biçimlerini yakalar.
            patterns.append(re.compile(
                rf"(?<![a-z]){stem}(?:\s+{type_word}|\s*(?:[,/]|\s+ve(?:ya)?\s)[^.;:\n]{{0,140}}?{type_word})"
            ))
        else:
            patterns.append(re.compile(rf"(?<![a-z]){re.escape(name)}(?![a-z])"))
    return patterns


def _faculty_stems(candidate) -> list[str]:
    stems = []
    for name in re.split(r"[,;\n]", str(candidate.get("faculty") or "")):
        value = re.sub(r"\s+", " ", normalize_text(name)).strip()
        value = re.sub(r"\s+fakultesi$|\s+fakulte$|\s+yuksekokulu$", "", value)
        if len(value) >= 3:
            stems.append(value)
            if value == "iktisadi ve idari bilimler":
                stems.append("iibf")
    return stems


# ----------------------------------------------------------------------------
# Eğitim şartı kontrolü
# ----------------------------------------------------------------------------

def _education_evidence(job, description, position_specific=False):
    evidence, seen = [], []

    def add(text):
        cleaned = " ".join(text.split()).strip()
        key = normalize_text(cleaned)
        if not cleaned or any(key in other or other in key for other in seen):
            return
        seen.append(key)
        evidence.append(cleaned)

    stored = str(_job_value(job, "education_requirement", "") or "").strip()
    if "ilan metninde dort yillik fakult" in normalize_text(stored):
        stored = ""
    if stored:
        add(stored)
        if position_specific:
            # Kadro satırında unvan da bölüm bilgisi taşıyabilir: "Uzman (Mühendislik programları)".
            add(str(_job_value(job, "position", "") or ""))
            # Satırın "Açıklama / Özel şartlar" hücresi: lisansüstü şartı çoğunlukla burada yazar.
            # (Kısa bölüm adını içerdiği için tekrar sayılıp atılmasın diye doğrudan eklenir.)
            conditions = " ".join(str(_job_value(job, "row_conditions", "") or "").split())
            if conditions and conditions not in evidence:
                evidence.append(conditions)
            return evidence

    for line in description.splitlines():
        label = re.match(
            r"\s*(?:mezuniyet bolumleri|mezun olunacak bolumler|bolum sarti|kabul edilen bolumler|kabul edilen gruplar|aranan bolumler|ogrenim durumu|ogrenim dallari)\s*[:：]\s*(.+)",
            normalize_text(line),
        )
        if label and ":" in line:
            add(line.split(":", 1)[1])

    for sentence in _sentences(reflow_text(description)):
        normalized = normalize_text(sentence)
        if in_preference_section(description, normalized):
            continue
        graduate = bool(_GRADUATE.search(normalized) and _LEVEL_VERB.search(normalized))
        if "mezun" not in normalized and not graduate and not (
            "fakulte" in normalized and re.search(r"bolum|program", normalized)
        ) and not (
            "kabul edilen bolum" in normalized and "tablo" in normalized
        ):
            continue
        if any(skip in normalized for skip in ("mezun olunan", "mezuniyetinden sonra", "mezuniyet sonrasi", "mezuniyet tarih")):
            continue
        if re.search(r"belge|diploma|transkript|e-devlet|barkod|yukle", normalized) and not re.search(
            r"mezun ol(?:mak|masi|malari|mus olmak|anlar)|mezunu ol", normalized
        ):
            continue
        if _is_preference(normalized) or len(sentence) > 1500:
            continue
        add(sentence)
    return evidence


def _required_levels(text):
    levels = set()
    if re.search(r"on\s?lisans|meslek yuksekokul", text):
        levels.add(2)
    if re.search(r"doktora|doktora dereces", text):
        levels.add(5)
    if re.search(r"yuksek lisans|lisansustu|lisans ustu", text):
        levels.add(4)
    if re.search(r"(?<!on )(?<!on)(?<!yuksek )lisans(?! ?ustu)", text) or re.search(r"dort yillik|4 yillik|fakulte", text):
        levels.add(3)
    if re.search(r"ortaogretim|lise(?:\s|$|,)|lise ve dengi|lise veya dengi", text):
        levels.add(1)
    if re.search(r"ilkogretim|ilkokul|ortaokul", text):
        levels.add(0)
    if re.search(r"yuksekogrenim|yuksekogretim kurum|yuksek ogrenim", text) and not levels:
        levels.add(2)  # herhangi bir yükseköğrenim: en az ön lisans
    return levels


_GRADUATE = re.compile(r"(?:tezli\s+|tezsiz\s+)?yuksek\s*lisans|lisans\s*ustu|lisansustu|doktora|sanatta yeterli[kl]|tipta uzmanlik")
# Şartı bildiren yüklem: belge listelerindeki "yüksek lisans diploması" gibi satırlar şart değildir.
_LEVEL_VERB = re.compile(
    r"(?:yap(?:mis|iyor|makta)|tamamla(?:mis|yan)|bitir(?:mis|en)|mezun\w*|sahip|ogrencisi|ogrenci|al(?:mis|an)|"
    r"gor(?:mus|uyor|mekte)|kayitli|derecesi\w*|egitimi\w*|ogrenimi\w*)\s*(?:ol(?:mak|masi|malari|anlar|up|an)|bulun(?:mak|masi|anlar)|\.|$)"
    r"|(?:yapmak|tamamlamak|bitirmek)"
)
# "lisans veya yüksek lisans mezunu", "en az lisans": lisans tek başına yeterlidir.
_BACHELOR_ALTERNATIVE = re.compile(
    r"(?<!yuksek )(?<!on )lisans\w*\s*(?:mezunu\s*)?(?:,|/|veya|ya da|ve/veya)\s*(?:tezli\s+|tezsiz\s+)?(?:yuksek\s*lisans|lisans\s*ustu|lisansustu|doktora)"
    r"|(?:yuksek\s*lisans|lisans\s*ustu|lisansustu|doktora)\w*\s*(?:mezunu\s*)?(?:,|/|veya|ya da|ve/veya)\s*(?<!yuksek )lisans(?!\s*ustu)"
    r"|en az\s+(?:dort yillik\s+)?lisans(?!\s*ustu)"
)
_DOCUMENT_LIST = re.compile(r"fotokopi|transkript|diploma\w*\s*(?:veya|ya da|ile|,|ornegi|sureti)|belgesi(?:nin)?\s*(?:ornegi|sureti|asli)|ogrenci belgesi")


def _multiple_positions(title: str, text: str) -> bool:
    count = re.search(r"(?<!\d)(\d{1,4})\s*(?:\(\w+\)\s*)?(?:adet\s+)?(?:\w+\s+){0,4}?(?:alacak|alinacak|alimi|alim)", normalize_text(title))
    if count and int(count.group(1)) > 1:
        return True
    return len(re.findall(r"ars\.?\s*gor|ogr\.?\s*gor|arastirma gorevlisi|ogretim gorevlisi", text)) >= 2 or bool(
        re.search(r"pozisyonlar|kadrolar|unvanlar", text)
    )


_RANKS = {
    "ogretim gorevlisi": ("ogretim gorevlisi", "ogretim gorevlileri", "ogr. gor", "ogr.gor", "ogr gor"),
    "arastirma gorevlisi": ("arastirma gorevlisi", "arastirma gorevlileri", "ars. gor", "ars.gor", "ars gor"),
}


def _ranks_in(normalized: str) -> set[str]:
    return {rank for rank, words in _RANKS.items() if any(word in normalized for word in words)}


def graduate_requirement(sentences, rank_text: str = "") -> tuple[int | None, str]:
    """Metin lisansüstü öğrenimi ZORUNLU tutuyorsa (4: yüksek lisans, 5: doktora) ve dayanak cümleyi döndürür.

    - "tercih sebebidir / avantajdır / ek puan" cümleleri sayılmaz.
    - "lisans veya yüksek lisans mezunu" gibi seçenekli ifadelerde lisans yeterlidir; şart sayılmaz.
    - "yüksek lisans veya doktora" en az yüksek lisans demektir.
    - "yüksek lisans yapıyor olmak" (öğrencilik) da lisans mezununun tek başına karşılayamayacağı bir şarttır.
    """
    found: tuple[int | None, str] = (None, "")
    own_ranks = _ranks_in(rank_text)
    for sentence, normalized in sentences:
        if not _GRADUATE.search(normalized) or _is_preference(normalized):
            continue
        # "Araştırma görevlisi kadrolarına başvurularda ..." gibi kurallar yalnızca o unvanı bağlar.
        scoped = _ranks_in(normalized) if re.search(r"gorevli\w*\s+(?:kadro|icin|basvur)", normalized) else set()
        if scoped and own_ranks and not scoped & own_ranks:
            continue
        if not _LEVEL_VERB.search(normalized) or (_DOCUMENT_LIST.search(normalized) and "olmak" not in normalized):
            continue
        if re.search(r"sonra(?:si|ki)?|suresi|sureleri|muaf|ogrenim gorenler(?:in)? .*sayilir", normalized) and not re.search(
            r"(?:yuksek\s*lisans|doktora)\w*\s+(?:\w+\s+){0,3}(?:yap|tamamla|bitir|mezun|sahip|ogrenci)", normalized
        ):
            continue  # "lisans öğreniminden sonra", "lisansüstü eğitim azami süresi dolan" gibi düzenleyici cümleler
        if _BACHELOR_ALTERNATIVE.search(normalized):
            continue
        level = 4 if re.search(r"yuksek\s*lisans|lisans\s*ustu|lisansustu", normalized) else 5
        if found[0] is None or level < found[0]:
            found = (level, sentence)
    return found


_CERT_PATH = re.compile(
    r"\bmezun\w*\s+olmak\s+(?:veya|ya da)\s+(?=[^.;]{0,320}\bsertifika)"
)


def _education_paths(candidate, evidence, codes, title, position, position_specific):
    """Diploma VEYA (asgari eğitim + sertifika). İkinci yol ilkini sınırlamaz."""
    for item in evidence:
        text = normalize_text(item)
        split = _CERT_PATH.search(text)
        if not split or _is_preference(text):
            continue
        direct = text[:split.start()] + "mezun olmak"
        alternative = text[split.end():]
        status, detail = _assess_education(candidate, [direct], codes, title, position, position_specific)
        if status == "met":
            return status, detail, ("informational", "Mezuniyet yolunu karşılıyorsunuz. Sertifika yalnızca alternatif yol için isteniyor.", item)
        levels = _required_levels(alternative.split("mezun")[0])
        level = degree_level(candidate.get("degree"))
        if level is not None and levels and level < min(levels):
            return status, detail, ("informational", "Sertifikalı yolun asgari öğrenim düzeyi karşılanmıyor.", item)
        if candidate.get("certificate_state") == "none" and not candidate.get("certificates"):
            return status, detail, ("informational", "Alternatif yol için gereken sertifika profilinizde yok.", item)
        return "unknown", "Bölüm yoluyla uygunluk kesinleşmedi. Alternatif mezuniyet ve belge şartlarını kontrol edin.", (
            "unknown", "Alternatif yolda belgenin türü ve düzenleyen kurum resmî metinden doğrulanmalı.", item)
    return (*_assess_education(candidate, evidence, codes, title, position, position_specific), None)


def _assess_education(candidate, evidence, codes, title="", position="", position_specific=False):
    """(status, açıklama) döndürür. status: met | not_met | unknown."""
    level = degree_level(candidate.get("degree", ""))
    names = _department_names(candidate)
    department_label = candidate.get("department") or "bölümünüz"
    text = re.sub(r"\s+", " ", normalize_text(" ".join(evidence)))

    # Açıkça istenen lisansüstü düzey, genel 4001 gibi lisans kodlarının
    # önüne geçer; lisans mezununu yüksek lisans şartlı ilana uygun sayma.
    levels = _required_levels(text)
    rank_text = normalize_text(f"{position} {title}")
    graduate_level, graduate_quote = graduate_requirement(
        [(sentence, normalize_text(sentence)) for item in evidence for sentence in _sentences(reflow_text(item))], rank_text,
    )
    # İlanın kendi kuralı bu unvanı adıyla anıyorsa ("Öğretim görevlisi kadrosuna başvuracak adaylarda en az
    # tezli yüksek lisans ...") şart bu kadro için kesindir; başka kadro olasılığı aranmaz.
    rank_rule = bool(graduate_level and _ranks_in(rank_text) & _ranks_in(normalize_text(graduate_quote)))
    if graduate_level:
        wanted = LEVEL_NAMES[graduate_level]
        quote = " ".join(graduate_quote.split())[:300]
        if level is None:
            return "unknown", f"İlan en az {wanted} öğrenimi istiyor (“{quote}”); profilde öğrenim düzeyi girilmemiş."
        # Kadro tablosu ayrıştırılamamış çok kadrolu ilanda şart yalnızca bazı kadrolara ait olabilir:
        # lisansın yettiği başka bir kadro cümlesi de varsa kesin ret verilmez, doğrulanması istenir.
        others = [
            sentence for item in evidence for sentence in _sentences(reflow_text(item))
            if "mezun" in normalize_text(sentence) and not _GRADUATE.search(normalize_text(sentence))
        ]
        if level < graduate_level and not position_specific and not rank_rule and others and _multiple_positions(title, text):
            return "unknown", (
                f"İlandaki kadroların en az biri {wanted} öğrenimi istiyor (“{quote}”); lisansın yettiği kadro da olabilir. "
                "Kadro tablosu satır satır okunamadı; hangi kadronun ne istediği resmî ilandan doğrulanmalı."
            )
        if level < graduate_level:
            return "not_met", (
                f"İlan en az {wanted} öğrenimi istiyor (“{quote}”); "
                f"profilinizdeki öğrenim düzeyi {LEVEL_NAMES.get(level, 'daha düşük')}."
                + (" Lisansüstü öğreniminiz sürüyorsa Profil > Eğitim bölümüne ekleyin." if "yapiyor" in normalize_text(quote) or "ogrenci" in normalize_text(quote) else "")
            )
    if levels and level is not None and level < min(levels):
        return "not_met", (
            f"İlan en az {LEVEL_NAMES[min(levels)]} mezuniyeti istiyor; "
            f"profilinizdeki öğrenim düzeyi {LEVEL_NAMES.get(level, 'daha düşük')}."
        )

    # 1. "Herhangi bir program" nitelik kodları
    for code, required in ANY_PROGRAM_CODES.items():
        if code in codes:
            label = KNOWN_CODE_LABELS[code]
            if level is None:
                return "unknown", f"{code} kodu ({label}); profilde öğrenim düzeyi girilmemiş."
            if level == required or (required == 3 and level > 3):
                return "met", f"{code} kodu ({label}); öğrenim düzeyiniz bu şartı karşılıyor."
            return "not_met", f"{code} kodu ({label}); öğrenim düzeyiniz {LEVEL_NAMES.get(level, 'farklı')}."

    if not text.strip():
        # Başlık/pozisyon unvanında açıkça başka bir meslek varsa ret.
        from_title = _assess_from_title(names, department_label, title, position)
        if from_title and from_title[0] == "not_met":
            return from_title
        pos_title_norm = normalize_text(f"{position} {title}")
        # Düz memurluk, büro personeli gibi unvanlarda bölüm şartı aranmıyor
        is_general_role = any(r in pos_title_norm for r in (
            "buro personeli", "memur", "sekreter", "hizmetli", "destek personeli", "sofor", "santral", "guvenlik"
        ))
        if is_general_role:
            return ("met_no_requirement", "İlanda bölüm şartı aranmıyor; öğrenim düzeyiniz yeterli.")
        # Bölüm şartı okunamadı: uygunluğu engelleme, bilgi notu ver
        return ("met_unreadable", "Bölüm şartı okunamadı, ilandan kontrol et.")

    # Geniş alan ifadeleri belirli program adlarıyla eşdeğer değildir.
    # Örneğin "bilgisayar programcılığı" bu kurala girmez.
    broad = re.search(
        r"(?:fakulte\w*(?:\s*(?:/|veya|ve)\s*yuksekokul\w*)?|universite\w*|(?<!on )\blisans)\s+"
        r"(?:bilgisayar|bilisim)(?:\s*(?:/|veya|ve)\s*(?:bilgisayar|bilisim))?\s+(?:bolum|alan)\w*", text)
    if broad and level is not None and level >= 3 and any(
        name in {"bilgisayar muhendisligi", "bilgisayar muhendisi", "bilgisayar bilimleri"} for name in names
    ):
        return "met", f"{department_label}, ilandaki genel bilgisayar/bilişim bölümü şartıyla eşleşiyor."
    if re.search(r"\bilgili bolumunden mezun", text) and not any(_has_term(text, t) for t in FIELD_TERMS):
        return "unknown", "İlanda yalnızca ilgili bölüm denmiş. Kabul edilen programları kurumdan doğrulayın."

    # 2. Adayın bölümü ilanda açıkça geçiyor mu?
    if level is None and levels:
        return "unknown", "İlan öğrenim düzeyi belirtiyor ancak profilinizde düzey eksik."
    if names and any(pattern.search(text) for pattern in _department_patterns(names)):
        return "met", f"İlanda kabul edilen bölümler arasında {department_label} açıkça yer alıyor."

    # Bağımsız eğitim hücresi veya açık genel lisans şartı. Unvan,
    # bilgisayar sertifikası ve diğer şartlar bölüm listesi değildir.
    if level is not None and level >= 3 and (position_specific or len(evidence) == 1) and not graduate_level:
        clause = normalize_text(evidence[0]).strip(" .,:;")
        level_only = position_specific and clause == "lisans" and not re.search(r"bolum|program|fakulte|mezun", text)
        if level_only or re.match(
            r"^(?:\d+\s*[-.)]\s*)?(?:en az )?(?:herhangi bir )?lisans "
            r"(?:(?:programindan|bolumunden) )?mezun(?:u)?(?: olmak| olmasi)?$", clause
        ):
            return "met", "Genel lisans şartını karşılıyorsunuz. Belirli bir bölüm aranmıyor."

    named = [
        term for term in FIELD_TERMS
        if _has_term(text, term) and not any(term in name for name in names)
    ]
    restricts_department = bool(re.search(r"bolum|program|dallar|alanlar", text))

    # 4. Fakülte düzeyinde kabul
    faculty_stems = _faculty_stems(candidate)
    faculty_hit = next((stem for stem in faculty_stems if _has_term(text, stem) and "fakulte" in text or stem == "iibf" and "iibf" in text), None)
    generic_engineering = re.search(r"muhendislik\s+(?:fakulte|bolum|program|alan|dallar)|tum muhendislik|butun muhendislik", text)
    candidate_is_engineer = any("muhendis" in name for name in names) or any("muhendis" in stem for stem in faculty_stems)
    if faculty_hit or (generic_engineering and candidate_is_engineer):
        specific = [term for term in named if term not in (faculty_hit or "") and term not in ("iktisadi ve idari bilimler",)]
        if restricts_department and specific and not generic_engineering:
            return "not_met", (
                "İlan fakültenizin yalnızca belirli bölümlerini kabul ediyor "
                f"({_format_terms(specific)}); {department_label} listede yok."
            )
        if generic_engineering and candidate_is_engineer and not faculty_hit:
            return "met", "İlan bölüm kısıtı olmaksızın mühendislik fakültesi mezunlarını kabul ediyor."
        return "met", "İlan fakültenizin mezunlarını kabul ediyor."

    # 5. Herhangi bir program ("kayıtlı öğrenci / mezunu olmamak" yasak cümleleri hariç)
    pos_sentences = [
        normalize_text(sentence)
        for item in evidence
        for sentence in _sentences(reflow_text(item))
        if not re.search(r"kayitli\s+ogrenci|mezunu?\s+olmamak|ogrencisi\s+olmamak", normalize_text(sentence))
    ]
    pos_text = " ".join(pos_sentences)
    any_program = re.search(
        r"herhangi bir (?:lisans|on lisans|onlisans|ortaogretim|bolum|program|yuksekogretim)|"
        r"(?:lisans|on lisans|onlisans|lise|ortaogretim)(?: duzeyinde)? (?:egitim veren )?(?:herhangi|tum|butun)",
        pos_text,
    )
    plain_level = (
        levels and not named and not restricts_department and "fakulte" not in pos_text
        and re.search(
            # "En az ortaöğretim (lise) mezunu olmak": düzey adından sonra parantezli açıklama gelebilir.
            r"(?:lisans|lise|ortaogretim|ilkogretim|ilkokul|ortaokul|yuksekogretim)\w*(?:\s*\([^)]{2,20}\))?(?: ve(?:ya)? dengi(?: okul)?)? (?:mezunu(?: olmak| olmasi|$)|derecesine sahip olmak|duzeyinde (?:ogrenim|egitim))",
            pos_text,
        )
    )
    if (any_program and not named or plain_level) and level is not None:
        required = min(levels) if levels else level
        if level >= required:
            return "met", "İlan belirli bir bölüm aramıyor; öğrenim düzeyiniz yeterli."

    # 6. Başka bölümler sayılmış, adayınki yok
    if named:
        if not names:
            return "unknown", "İlan belirli bölümler arıyor; profilde bölüm girilmemiş."
        if not position_specific and level is not None and re.search(
            r"(?<!fakultelerin )(?<!fakultelerinin )(?<!belirtilen )herhangi bir "
            + ("lisans" if level >= 3 else "on ?lisans" if level == 2 else "ortaogretim")
            + r" (?:program|bolum)",
            text,
        ) and not re.search(r"(?:fakultelerin|fakultelerinin|belirtilen fakulte)[^.]{0,60}herhangi bir", text):
            return "unknown", (
                "İlanda belirli bölümler isteyen kadroların yanında herhangi bir programdan mezunları kabul eden "
                "kadro da görünüyor; hangi pozisyon olduğu resmî ilandan doğrulanmalı."
            )
        candidate_terms = {term for term in FIELD_TERMS if any(term in name for name in names)}
        if any(candidate_terms & family and set(named) <= family for family in RELATED_FIELDS):
            return "unknown", (
                f"İlan yakın bir alanı sayıyor ({_format_terms(named)}); {department_label} açıkça yazmıyor. "
                "Denklik için resmî ilandan doğrulayın veya profilinize eşdeğer bölüm ekleyin."
            )
        return "not_met", f"İlanda aranan alanlar: {_format_terms(named)}. {department_label} bu listede yer almıyor."

    if any(phrase in text for phrase in ("tablo", "ekli liste", "ekte yer alan", "asagida belirtilen")):
        # Bölümler tabloda ama ilanın başlığı tek bir başka mesleği adıyla anıyorsa
        # ("Personel Alım İlanı-İnşaat Mühendisliği (1 Uzman)") sonuç kesindir.
        from_title = _assess_from_title(names, department_label, title, position)
        if from_title and from_title[0] == "not_met":
            return from_title
        return "unknown", "Kabul edilen bölümler ilanın tablosunda/ekinde yer alıyor; resmî ilandan doğrulanmalı."
    return _assess_from_title(names, department_label, title, position) or (
        "unknown", "Bölüm/mezuniyet şartı profilinizle kesin eşleştirilemedi; resmî ilandan doğrulanmalı."
    )


def _assess_from_title(names, department_label, title, position):
    """Metinden sonuç çıkmadığında ilan başlığındaki/pozisyondaki unvanı kullanır."""
    text = re.sub(r"\s+", " ", normalize_text(f"{position} {title}"))
    if names and any(pattern.search(text) for pattern in _department_patterns(names)):
        return "unknown", (
            f"İlan başlığındaki unvan {department_label} ile örtüşüyor; "
            "öğrenim şartının ayrıntısı resmî ilandan doğrulanmalı."
        )
    if not names:
        return None
    professions = [label for term, label in PROFESSION_TERMS.items() if _has_term(text, term)]
    fields = [
        term for term in FIELD_TERMS
        if not any(term in name for name in names)
        and re.search(rf"(?<![a-z]){re.escape(term)}\s+(?:muhendis|tekniker|teknisyen)", text)
    ]
    if professions or fields:
        wanted = ", ".join(professions + [f"{_TERM_LABELS.get(term, term.title())} Mühendisliği/Teknikerliği" for term in fields])
        return "not_met", f"İlan {wanted} unvanı için; {department_label} bu unvanla örtüşmüyor."
    return None


_TERM_LABELS = {
    "yazilim": "Yazılım", "bilisim": "Bilişim", "cevre": "Çevre", "insaat": "İnşaat", "endustri": "Endüstri",
    "gida": "Gıda", "ucak": "Uçak", "nukleer": "Nükleer", "isletme": "İşletme", "kamu yonetimi": "Kamu Yönetimi",
    "siyaset bilimi": "Siyaset Bilimi", "siyasal bilgiler": "Siyasal Bilgiler",
    "uluslararasi iliskiler": "Uluslararası İlişkiler", "iktisadi ve idari bilimler": "İktisadi ve İdari Bilimler",
    "kutuphanecilik": "Kütüphanecilik", "hemsirelik": "Hemşirelik", "ogretmenlig": "Öğretmenlik",
    "iletisim": "İletişim", "tip fakultesi": "Tıp", "dis hekimligi": "Diş Hekimliği", "eczacilik": "Eczacılık",
    "mimarlik": "Mimarlık", "egitim fakultesi": "Eğitim Fakültesi", "cografya": "Coğrafya",
    "sehir ve bolge planlama": "Şehir ve Bölge Planlama", "muhasebe": "Muhasebe", "bankacilik": "Bankacılık",
    "calisma ekonomisi": "Çalışma Ekonomisi", "yapay zeka": "Yapay Zekâ", "is sagligi": "İş Sağlığı",
    "cocuk gelisimi": "Çocuk Gelişimi", "buro yonetimi": "Büro Yönetimi", "turk dili": "Türk Dili",
    "sanat tarihi": "Sanat Tarihi", "halkla iliskiler": "Halkla İlişkiler", "beden egitimi": "Beden Eğitimi",
    "grafik": "Grafik", "nufus ve vatandaslik": "Nüfus ve Vatandaşlık", "cagri merkezi": "Çağrı Merkezi Hizmetleri",
}


def _format_terms(terms):
    labels = [_TERM_LABELS.get(term, term.title()) for term in terms[:8]]
    return ", ".join(labels) + (" …" if len(terms) > 8 else "")


# ----------------------------------------------------------------------------
# Ana sınıflandırma
# ----------------------------------------------------------------------------

# "KPSS puanı aranmaksızın iş tecrübesiyle başvuracak adaylar": KPSS ile başvurana uygulanmayan ikinci yol.
_ALTERNATIVE_PATH = re.compile(r"kpss\s+(?:puani\s+|sarti\s+)?aranmaksizin\s+(?:\w+\s+){0,3}(?:is\s+)?(?:tecrube|deneyim)\w*")
# Kadro ve öğrenim şartlarını ayrı bir kılavuza bırakan ilanlar.
_GUIDE_REFERRAL = re.compile(
    r"kilavuz\S*\s+(?:ilan edilen|belirtilen|yer alan|gosterilen)\s+(?:\w+\s+){0,3}(?:unvan|kadro|pozisyon|nitelik|ogrenim)"
)


_KPSS_YEAR = re.compile(
    r"((?:20\d{2}\s*(?:,|ve|veya|/|-|–)?\s*){1,3})(?:yili(?:nda)?\s*)?(?:yapilan\s*|yapilmis olan\s*)?(?:\(?b\)?\s*grubu\s*)?(?:kpss|kamu personeli? secme)"
)


def required_kpss_years(sentences) -> tuple[list[int], str]:
    """İlanın geçerli saydığı KPSS yılları ve kanıt cümlesi. Yıl yazmıyorsa boş liste (tahmin yok)."""
    for sentence, normalized in sentences:
        if "kpss" not in normalized and "kamu personel" not in normalized:
            continue
        if any(word in normalized for word in ("sayili", "resmi gazete", "yonetmelik")) and "puan" not in normalized:
            continue
        match = _KPSS_YEAR.search(normalized) or re.search(r"\bkpss(?:\s*[-–]\s*|\s+)(20\d{2})\b(?!/)", normalized)
        if not match:
            continue
        years = sorted({int(year) for year in re.findall(r"20\d{2}", match.group(1)) if 2015 <= int(year) <= 2100})
        if years:
            return years, sentence
    return [], ""


def classify_public_job(job, candidate):
    """Kategori, gerekçe ve şart bazında değerlendirme döndürür."""
    title = str(_job_value(job, "title", "") or "")
    position = str(_job_value(job, "position", "") or "")
    description = str(_job_value(job, "description", "") or "")
    description = _job_value(job, "scoped_description", description)
    position_specific = bool(_job_value(job, "position_specific", False))
    if _job_value(job, "scope_uncertain", False):
        # Başlıktaki meslekler veya ilan özeti belirsiz satırın şartı değildir.
        title = position = ""
    codes = _extract_codes(job, description)
    education_evidence = _education_evidence(job, description, position_specific)
    flowed = reflow_text(description)
    normalized_text = normalize_text("\n".join((title, position, " ".join(codes), description)))
    sentences = [(sentence, normalize_text(sentence)) for sentence in _sentences(flowed)]
    position_norm = normalize_text(f"{title} {position}")

    def applies_to_position(normalized_sentence):
        # "Ziraat Mühendisi pozisyonları için ...", "Programcı pozisyon ünvanına başvuracak..." gibi cümleler
        # yalnızca o pozisyonu bağlar.
        scoped = re.match(
            r"^[\d.\-\)\s]*([a-z][a-z\s()/,-]{2,80}?(?:muhendisi|teknikeri|teknisyeni|uzmani|personeli|memuru|programcisi|avukat\w*|tercuman\w*|asistan\w*))"
            r"\s+(?:(?:pozisyon\w*\s+unvan\w*|pozisyon\w*|kadro\w*|unvan\w*)\s+)?(?:icin\b|basvuracak\b|basvuran\b|kazanan\b)",
            normalized_sentence,
        )
        if not scoped:
            return True
        scope_part = scoped.group(1).strip()
        return any(
            part.strip() and part.strip() in position_norm
            for part in re.split(r"\s+veya\s+|\s*,\s*|\s+ve\s+", scope_part)
        )

    # Zorunlu olmayan cümleler ayıklanır: tercih sebepleri ve "KPSS aranmaksızın iş tecrübesiyle
    # başvuru" gibi alternatif yolun şartları. Böyle bir başlık cümlesinden hemen sonra gelen
    # "a) … b) …" maddeleri de aynı bölüme aittir (madde tek tek "tercih" sözcüğü taşımaz).
    mandatory, optional_open, alternative_path = [], False, ""
    for sentence, normalized in sentences:
        alternative = bool(_ALTERNATIVE_PATH.search(normalized))
        if alternative and not alternative_path:
            alternative_path = sentence
        if _is_preference(normalized) or alternative or in_preference_section(description, normalized):
            optional_open = True
            continue
        if optional_open and _ENUM_ITEM.match(normalized):
            continue
        optional_open = False
        if applies_to_position(normalized):
            mandatory.append((sentence, normalized))

    reasons, unknowns, mismatches, requirements = [], [], [], []

    segments = [
        (str(item.get("label") or ""), " ".join(normalize_text(str(item.get("text") or "")).split()), str(item.get("url") or ""))
        for item in (_job_value(job, "segments", None) or []) if isinstance(item, dict) and item.get("text")
    ]
    whole_norm = " ".join(normalize_text(description).split())

    def locate(evidence):
        """Kanıt cümlesinin ilanın hangi bölümünden geldiği (kadroya özel şart mı, ortak şart mı, hangi belge)."""
        words = normalize_text(" ".join(str(evidence or "").split())).split()
        if len(" ".join(words)) < 12:
            return "", ""
        # Kanıt birkaç satırın birleşimi olabilir: baştan başlayarak 7 kelimelik pencereler denenir.
        probes = [" ".join(words[start:start + 5]) for start in range(0, max(1, min(len(words) - 2, 30)), 2)]
        probes = [probe for probe in probes if len(probe) >= 12]
        # En çok parçası eşleşen bölüm kaynaktır; eşitlikte önce gelen (kadroya özel) bölüm seçilir.
        best = max(segments, key=lambda item: sum(probe in item[1] for probe in probes), default=None)
        if best is not None and any(probe in best[1] for probe in probes):
            return best[0], best[2]
        if any(probe in whole_norm for probe in probes):
            return "İlan metni", ""
        return "", ""

    def add(name, status, detail, evidence=""):
        source, source_url = locate(evidence)
        requirements.append({
            "name": name, "status": status, "detail": detail,
            "evidence": " ".join(str(evidence or "").split())[:420],
            "source": source, "source_url": source_url,
        })
        # "informational" statüsü uygunluk kararını etkilemez (yalnızca bilgi notu).
        if status in ("met", "not_met", "unknown"):
            {"met": reasons, "not_met": mismatches, "unknown": unknowns}[status].append(detail)

    education_quote = " ".join(education_evidence)[:420]
    reference_date = _job_value(job, "reference_date", None) or clock.today()

    academic = is_academic_listing(title, position) or bool(re.search(
        # Başlığı yalnızca "11 ALACAK" olan ilanın akademik olduğu metnin girişinden anlaşılır.
        r"ogretim uyesi disindaki ogretim elemani kadrolarina|ogretim gorevlisi ve arastirma gorevlisi ilani",
        normalize_text(description[:800]),
    ))
    special = _special_group(title, description)
    has_detail = len(description.strip()) >= 250 or bool(education_evidence) or bool(codes)
    if has_detail and not codes and not position_specific and _header_only(title, description) \
            and not str(_job_value(job, "education_requirement", "") or "").strip():
        # Metin, liste sayfasındaki başlık + kurum + tarihten ibaret: şartlar okunmuş değildir.
        has_detail = False
    guide_quote = "" if codes or position_specific else next(
        (sentence for sentence, normalized in sentences if _GUIDE_REFERRAL.search(normalized)), "")
    head_norm = normalize_text(f"{title} {description[:800]}")
    is_correction_notice = bool(re.search(r"\b(?:duzeltme|duletme)\s+ilani\b|\bzeyilname\b", head_norm))
    is_tender_notice = bool(re.search(
        r"bireysel\s+danismanlik\s+hizmeti|ilgi\s+bildirimine\s+davet|ilgi\s+beyani\s+talebi|ihale\s+referans\s+no",
        head_norm,
    ))
    is_exam_notice = bool(re.search(
        r"\b(?:yeminli\s+mali\s+musavirlik|serbest\s+muhasebeci\s+mali\s+musavirlik)\s+sinav",
        head_norm,
    )) and "kpss" not in normalized_text

    if _job_value(job, "scope_uncertain", False):
        has_detail = True
        add("Kadro ayrımı", "unknown", "Özel koşullar kadrolarla güvenle eşleştirilemedi. Yalnızca açık ortak şartlar değerlendirildi. Resmî ilanı kontrol edin.")

    if _job_value(job, "shared_uncertain", False):
        add("Kadro ayrımı", "unknown", "Tablo dışındaki bazı koşulların bu kadroya ait olduğu doğrulanamadı. İlanın özel şartlarını kontrol edin.")

    # ---- 0. Özel statü ve ilan türü kontrolleri ----------------------------
    if is_correction_notice:
        add("İlan türü", "unknown", "Bu kayıt bir düzeltme ilanıdır; asıl ilandaki kadro ve başvuru şartlarını resmî ilandan kontrol edin.")
    elif is_tender_notice:
        add("Alım türü", "unknown", "Bu kayıt danışmanlık hizmeti alımı / ihale duyurusudur; KPSS kadrosu değildir, şartlarını ilandan kontrol edin.")
    elif is_exam_notice:
        add("İlan türü", "unknown", "Bu kayıt mesleki yeterlilik / ruhsat sınav duyurusudur; kamu personel alım ilanı değildir.")

    if special:
        have = normalize_text(str(candidate.get("special_status") or ""))
        key, label = special
        if key in have:
            add("Özel statü", "met", f"İlan {label} adaylar için; profilinizde bu statü belirtilmiş.")
        else:
            add("Özel statü", "not_met", f"Bu ilan yalnızca {label} adaylar içindir.")

    # ---- 1. Eğitim -------------------------------------------------------
    if academic:
        # Akademik kadrolar KPSS ile değil ALES/yabancı dil ile alınır; yine de adayın bölümü
        # aranıyorsa ilan elenmez, doğrulanacak şartlarıyla gösterilir.
        rank_text = normalize_text(f"{position} {title}")
        level = degree_level(candidate.get("degree", ""))
        needs_doctorate = any(word in rank_text for word in ("ogretim uyesi", "ogr. uyesi", "profesor", "prof. dr", "docent", "doc. dr", "dr. ogr", "dr.ogr"))
        if needs_doctorate and level is not None and level < 5:
            education_status, education_detail = "not_met", "Öğretim üyesi kadrosu doktora gerektirir; profilinizdeki öğrenim düzeyi yeterli değil."
        else:
            education_status, education_detail = _assess_education(candidate, education_evidence, codes, title, position, position_specific)
        if not has_detail and education_status in ("met_unreadable", "met_no_requirement"):
            education_status = "unknown"
            education_detail = "İlanın ayrıntılı şartları henüz okunamadı; yalnızca liste bilgisi var."
        # met_unreadable → akademik ilanlarda da met sayılır
        effective_edu_status = "met" if education_status == "met_unreadable" else education_status
        add("Eğitim", effective_edu_status, education_detail, education_quote)
        if education_status == "met_unreadable":
            add("Bölüm şartı notu", "informational", education_detail, education_quote)
        if effective_edu_status != "not_met":
            add("Akademik şartlar", "unknown", (
                "Akademik kadro: KPSS aranmaz; ALES, yabancı dil ve (araştırma görevlisi için) lisansüstü öğrencilik "
                "şartları resmî ilandan doğrulanmalı."
            ))
        education_status = effective_edu_status
    else:
        education_status, education_detail, certificate_path = _education_paths(
            candidate, education_evidence, codes, title, position, position_specific)
        if certificate_path:
            add("Alternatif belge", *certificate_path)
        if education_status in ("met_unreadable", "met_no_requirement"):
            education_status = "unknown"
            education_detail = (
                "Öğrenim şartı ilanın atıf yaptığı kılavuzda; kılavuz okunmadığı için değerlendirilemedi."
                if guide_quote else "Öğrenim şartı okunamadı. Kadro şartlarını resmî ilandan doğrulayın."
            )
        if not has_detail and education_status == "unknown":
            education_detail = "İlanın ayrıntılı şartları henüz okunamadı; yalnızca liste bilgisi var."
        add("Eğitim", education_status, education_detail, education_quote)

    for code in codes:
        if code in ANY_PROGRAM_CODES:
            continue
        if code in UNVERIFIED_QUALIFICATION_CODES:
            add(f"Nitelik kodu {code}", "unknown", f"{code} nitelik kodunun güncel resmî tanımı kılavuzdan doğrulanmalıdır.")
        elif education_status != "met" or any(c in ANY_PROGRAM_CODES for c in codes):
            add(f"Nitelik kodu {code}", "unknown", f"{code} nitelik kodunun tanımı kılavuzdan doğrulanmalıdır.")

    # ---- 2. KPSS ---------------------------------------------------------
    kpss_sentences = sentences + [(title, normalize_text(title))]
    kpss_types = _extract_kpss_types(job, kpss_sentences)
    # "lisans mezunları KPSSP(3), ön lisans mezunları KPSSP(93)..."
    # Birden çok düzey varsa en yüksek puanı değil, ilgili düzeyin türünü kullan.
    if len(kpss_types) > 1:
        by_level = {}
        for _, sentence in sentences:
            for label, number in re.findall(
                r"\b(on\s*lisans|lisans|lise|ortaogretim)\s+(?:mezun\w*\s+)?(?:icin\s+)?"
                r"(?:kpss\s*-?\s*)?p\s*\(?(\d{1,3})\b", sentence
            ):
                by_level.setdefault(degree_level(label), set()).add(f"P{int(number)}")
        level = degree_level(candidate.get("degree"))
        relevant = by_level.get(min(level, 3)) if level is not None else None
        if len(by_level) > 1 and relevant and relevant.intersection(kpss_types):
            kpss_types = [kind for kind in kpss_types if kind in relevant]
    minimum = _extract_kpss_minimum(job, kpss_sentences)
    scores = {str(key).upper(): float(value) for key, value in (candidate.get("kpss_scores") or {}).items()}
    candidate_kpss_type = str(candidate.get("kpss_score_type", "") or "").upper()
    candidate_kpss_score = candidate.get("kpss_score")
    if candidate_kpss_type and candidate_kpss_score is not None:
        scores.setdefault(candidate_kpss_type, float(candidate_kpss_score))

    kpss_status = "unknown"
    mentions_kpss = "kpss" in normalized_text
    kpss_quote = next(
        (sentence for sentence, normalized in sentences
         if "kpss" in normalized and (_KPSS_TYPE.search(normalized) or re.search(r"\d{2}", normalized))),
        "",
    ) or " ".join(filter(None, (
        str(_job_value(job, "kpss_score_type", "") or ""),
        f"taban {minimum:g}" if minimum is not None else "",
    )))
    kpss_not_required = bool(_job_value(job, "kpss_not_required", False))
    if kpss_not_required:
        kpss_types, minimum, mentions_kpss, kpss_status = [], None, False, "not_required"
        method_line = next((line.strip() for line in description.splitlines() if re.match(r"\s*sinav\s*(?:usulu|sekli|turu)\s*:", normalize_text(line))), "")
        add("KPSS", "informational", "Bu kadronun kendi şartlarında KPSS aranmıyor; ilanın başka kadrolarındaki KPSS şartı bu kadroya uygulanmadı.", method_line)
    if not academic and (kpss_types or minimum is not None):
        usable = [kind for kind in kpss_types if kind in scores]
        if not scores:
            add("KPSS", "unknown", "Profilde KPSS puanı girilmemiş.", kpss_quote)
        elif kpss_types and not usable:
            kpss_status = "not_met"
            add("KPSS", "not_met", (
                f"İlan {'/'.join(kpss_types)} puan türünü istiyor; profilinizde bu türde puan yok "
                f"(kayıtlı: {', '.join(sorted(scores))})."
            ), kpss_quote)
        elif not kpss_types:
            add("KPSS", "unknown", (
                f"İlan en az {minimum:g} KPSS puanı istiyor ancak puan türü metinden okunamadı; resmî ilandan doğrulanmalı."
            ), kpss_quote)
        else:
            used = max(usable, key=lambda kind: scores[kind])
            score = scores[used]
            # Kanıt olarak, kullanılan puan türünün geçtiği cümle gösterilir.
            kpss_quote = next(
                (sentence for sentence, normalized in sentences
                 if "kpss" in normalized and f"P{int(used[1:])}" in {f"P{int(n)}" for n in _KPSS_TYPE.findall(normalized)}),
                kpss_quote,
            )
            candidate_kpss_type, candidate_kpss_score = used, score
            if minimum is not None and score < minimum:
                kpss_status = "not_met"
                add("KPSS", "not_met", f"{used} puanınız {score:.2f}; ilanın taban puanı {minimum:g}.", kpss_quote)
            elif minimum is not None:
                kpss_status = "met"
                add("KPSS", "met", f"{used} puanınız {score:.2f}; taban puan {minimum:g} şartını karşılıyor.", kpss_quote)
            else:
                kpss_status = "met"
                add("KPSS", "met", f"{used} puanınız {score:.2f}; puan türü eşleşiyor. Taban puan yok, başvuru şartı karşılanıyor.", kpss_quote)
    elif not academic and mentions_kpss:
        add("KPSS", "unknown", "İlanda KPSS şartı var ancak puan türü/taban puan metinden okunamadı; resmî ilandan doğrulanmalı.", kpss_quote)

    # KPSS yılı: ilan belirli bir yılın sonucunu istiyorsa puan türünden bağımsız ayrı bir şarttır.
    if not academic and mentions_kpss:
        required_years, year_quote = required_kpss_years(sentences)
        if required_years:
            listed = " veya ".join(str(year) for year in required_years)
            own_year = candidate.get("kpss_year")
            if not own_year:
                add("KPSS yılı", "unknown", f"İlan {listed} KPSS sonucunu istiyor; profilinizde KPSS sınav yılı yok.", year_quote)
            elif int(own_year) in required_years:
                add("KPSS yılı", "met", f"KPSS sınav yılınız {own_year}; ilan {listed} sonucunu istiyor.", year_quote)
            else:
                add("KPSS yılı", "not_met", f"KPSS sınav yılınız {own_year}; ilan {listed} sonucunu istiyor.", year_quote)

    if not academic:
        _assess_other_requirements(candidate, description, mandatory, normalized_text, add, reference_date,
                                   position_norm=position_norm, position_specific=position_specific, title=title)

    # OCR ile okunan metin harf/sayı hatası içerebilir: otomatik karar verilmez.
    if _job_value(job, "ocr", False):
        add("Belge okuma", "unknown", (
            "İlan taranmış PDF'ten OCR ile okundu; harf ve sayılar hatalı olabilir. "
            "Şartları resmî PDF'ten kontrol edip elle doğrulayın."
        ))

    # Ek belgelerinden biri okunamadıysa şartların bir kısmı görülmemiş olabilir: "uygun" denmez.
    unread = int(_job_value(job, "unread_documents", 0) or 0)
    incomplete = []
    if unread:
        incomplete.append(f"İlanın {unread} eki otomatik okunamadı ya da yarım okundu; şartların bir bölümü o belgelerde olabilir.")
    if not has_detail:
        incomplete.append("İlanın ayrıntılı metni okunamadı; yalnızca liste bilgisi (başlık ve tarihler) var.")
    elif guide_quote and not academic:
        incomplete.append("İlan, kadroları ve öğrenim şartlarını ayrı bir kılavuza bırakıyor; o kılavuz okunmadı.")
    for text in incomplete:
        requirements.append({"name": "Belge okuma", "status": "unread", "detail": text + " Resmî belgeden elle kontrol edin.",
                             "evidence": guide_quote if "kılavuz" in text else "", "source": "", "source_url": ""})
    if alternative_path and not academic:
        requirements.append({"name": "Alternatif başvuru yolu", "status": "informational", "detail": (
            "İlanda KPSS aranmaksızın iş tecrübesiyle başvuru yolu da var; o yolun deneyim şartı KPSS ile başvurana uygulanmadı."
        ), "evidence": alternative_path[:420], "source": "", "source_url": ""})

    # İlan metni okunduysa, aranmayan yaygın şartlar "aranmıyor" olarak ayrıca gösterilir
    # (okunamayan bilgiyle karıştırılmaması için).
    if has_detail and not academic and not (_job_value(job, "scope_uncertain", False) or _job_value(job, "shared_uncertain", False)):
        named = {item["name"] for item in requirements}
        for name, label in NOT_REQUIRED_LABELS:
            if name not in named and not (name == "Sertifika" and "Alternatif belge" in named):
                requirements.append({"name": name, "status": "not_required", "detail": f"İlan metninde {label} aranmıyor.", "evidence": ""})

    general = [label for pattern, label in GENERAL_CONDITIONS if re.search(pattern, normalized_text)]
    unknowns = list(dict.fromkeys(unknowns))
    mismatches = list(dict.fromkeys(mismatches))
    reasons = list(dict.fromkeys(reasons))

    if mismatches:
        # Okunan bölümde kesin bir uyumsuzluk varsa, okunamayan bölüm sonucu değiştirmez.
        category = "UYGUN DEĞİL"
        reason = " | ".join(mismatches)
    elif incomplete:
        # Okunamayan ilan "doğrulanmalı" diye gösterilmez: değerlendirme tamamlanmamıştır.
        category = "DEĞERLENDİRİLEMEDİ"
        reason = "Değerlendirme tamamlanamadı: " + " ".join(incomplete)
        if unknowns:
            reason += f" Okunabilen bölümde doğrulanması gerekenler: {' '.join(unknowns)}"
    elif unknowns:
        category = "POTANSİYEL OLARAK UYGUN"
        core = [item["detail"] for item in requirements if item["status"] == "met" and item["name"] in ("Eğitim", "KPSS")]
        prefix = f"{' '.join(core)} " if core else ""
        reason = f"{prefix}Doğrulanması gerekenler: {' '.join(unknowns)}"
    else:
        category = "UYGUN"
        reason = " ".join(reasons) or "İlandaki ayrıştırılabilen tüm zorunlu şartlar profilinizle uyumlu."

    status_label = {"met": "KABUL EDİLİYOR", "not_met": "KABUL EDİLMİYOR", "unknown": "BELİRSİZ"}.get(
        education_status, "BELİRSİZ"
    )
    return {
        "category": category,
        "reason": reason,
        "unknown_conditions": unknowns,
        "met_conditions": reasons,
        "failed_conditions": mismatches,
        "requirements": requirements,
        "evaluation": "incomplete" if incomplete else "complete",
        "incomplete_reasons": incomplete,
        "general_conditions": general,
        "kind": "academic" if academic else "standard",
        "data_quality": "full" if has_detail else "listing_only",
        "education": {
            "requirement": " ".join(education_evidence),
            "label": status_label,
            "computer_engineering": status_label,  # eski istemcilerle uyumluluk
            "status": education_status,
            "basis": education_detail,
        },
        "kpss": {
            "score_types": kpss_types,
            "minimum_score": minimum,
            "candidate_score_type": candidate_kpss_type,
            "candidate_score": candidate_kpss_score,
            "status": kpss_status,
        },
        "qualification_codes": codes,
        "position": _field_from_description(description, "position") or position or title,
        "quota": _field_from_description(description, "quota"),
        "start_date": _field_from_description(description, "start_date"),
    }


NOT_REQUIRED_LABELS = (
    ("KPSS", "KPSS puan şartı"), ("Yaş", "yaş sınırı"), ("YDS", "yabancı dil puanı"), ("Deneyim", "mesleki deneyim"),
    ("Sürücü belgesi", "sürücü belgesi"), ("Sertifika", "sertifika"),
)


def candidate_age_on(candidate, reference_date):
    """Yaş, bugüne göre değil ilanın başvuru tarihine göre hesaplanır."""
    birth = candidate.get("birth_date")
    if isinstance(birth, str) and birth:
        try:
            birth = date.fromisoformat(birth[:10])
        except ValueError:
            birth = None
    if isinstance(birth, date):
        years = reference_date.year - birth.year - ((reference_date.month, reference_date.day) < (birth.month, birth.day))
        return years
    return candidate.get("age")


def candidate_experience_on(candidate, reference_date):
    """Deneyim kayıtlarından başvuru tarihine kadar geçen toplam süre (yıl)."""
    records = candidate.get("experiences") or []
    total_months = 0
    counted = False
    for record in records:
        start = _parse_month(record.get("start"))
        end = _parse_month(record.get("end")) or reference_date
        if start is None:
            continue
        end = min(end, reference_date)
        if end > start:
            total_months += (end.year - start.year) * 12 + (end.month - start.month)
            counted = True
    if counted:
        return round(total_months / 12, 1)
    return candidate.get("experience_years")


def _parse_month(value):
    if not value:
        return None
    try:
        text = str(value)
        return date.fromisoformat(text if len(text) > 7 else f"{text}-01")
    except ValueError:
        return None


_GENERIC_DOCUMENTS = re.compile(
    r"(?:mezuniyet|ogrenim|ogrenci|diploma|denklik|sonuc|kimlik|nufus|askerlik|terhis|saglik|adli sicil|ikamet\w*|hizmet|sgk|"
    r"calisma|deneyim\w*|tecrube\w*|basvuru|surucu|yabanci dil|dil|yds|engelli\w*|cikis|yerlestirme|muafiyet|"
    r"gecici mezuniyet|is)\s+(?:durum\w*\s+)?belge\w*|ehliyet\w*|yukarida\w*\s+belge\w*|istenen belge\w*|gerekli belge\w*"
)
# Belge adı ile "sahip olmak" yan yana olmalı: "…Dalgıç Belgesine sahip olmak", "…sertifikalarından birine sahip olmak".
# "İlanda istenen sertifika ve belgelere … sahip olmak" gibi genel göndermeler ya da belge listeleri sayılmaz.
_CERTIFICATE_REQUIRED = re.compile(
    r"(?:sertifika\w*|brove\w*|belgesi\w*|belgelerine|belgelerinden|kimlik kart\w*)\s+(?:(?!ve\s|ile\s)\w+\s+){0,3}?(?:sahip ol|sahibi ol|haiz ol)"
    r"|sertifika\w*\s+(?:\w+\s+){0,2}?(?:zorunlu|sarttir)"
)
_EDUCATION_ALTERNATIVE = re.compile(r"mezun\w*\s+olmak\s+(?:veya|ya da)\s+.{0,200}mezun\w*\s+(?:olup|olmak kaydiyla|olanlar)")
_COLON_SCOPE = re.compile(r"((?:[a-z]+\s+){0,3}[a-z]+\s*(?:\([^)]{2,40}\))?)\s*:\s")
_ENUM_ITEM = re.compile(r"^\(?[a-z]{1,2}\)\s")
# Madde başı: "a) …" ("en az (D) düzeyinde" içindeki parantezli harf madde başı değildir).
_ITEM_SPLIT = re.compile(r"(?:^|(?<=[\s;,:]))[a-z]\)\s+")
_ENUM_SPLIT = re.compile(r"(?:^|(?<=[\s;,:]))\(?([a-zçğıöşü])\)\s+")
_SCOPE = re.compile(
    r"([a-z][a-z\s()/,-]{2,60}?)\s+"
    r"(?:(?:mesleki\s+)?(?:niteligi|unvani|pozisyonu|kadrosu|bransi)\s+icin\b|"
    r"(?:pozisyon\w*\s+unvan\w*|pozisyon\w*|unvan\w*)\s+(?:basvuracak|basvuran|kazanan)\b)"
)


def certificate_requirements(mandatory, description="") -> list[dict]:
    """Zorunlu sertifika / meslek belgesi şartları: dayanak metin, tek tek istenen belgeler ve (varsa) hangi niteliğe ait olduğu.

    Diploma, KPSS sonuç belgesi, sürücü belgesi, dil belgesi gibi ayrıca değerlendirilen ya da herkesin
    sunduğu belgeler sertifika sayılmaz. Maddeler ("(a) ...", "(b) ...") ayrı satırlarda olsa da birleştirilir.
    """
    blocks, seen = [], set()
    for index, (sentence, normalized) in enumerate(mandatory):
        # Parantez içi açıklama belge adı ile "sahip olmak" arasına girebilir: "kimlik kartına (silahlı ibareli) sahip olmak".
        cleaned = re.sub(r"\s+", " ", re.sub(r"\([^)]{0,60}\)", " ", _GENERIC_DOCUMENTS.sub(" ", normalized)))
        required = _CERTIFICATE_REQUIRED.search(cleaned)
        if not required:
            continue
        if "bilgisayar" in normalized and "bilgisayar dersi" in normalized:
            continue  # "sertifika veya okulda bilgisayar dersi" seçeneği ayrıca değerlendirilir
        if _CERT_PATH.search(normalized) or _EDUCATION_ALTERNATIVE.search(cleaned[:required.start()]):
            # "… dalından mezun olmak VEYA herhangi bir ortaöğretim kurumundan mezun olup … sertifikasına sahip olmak":
            # belge, alan mezunu olmayanlar için ikinci yoldur; tek başına zorunlu değildir (eğitim şartıyla değerlendirilir).
            continue
        parts, start = [sentence], index
        while start > 0 and _ENUM_ITEM.match(mandatory[start][1]) and index - start < 10:
            start -= 1
            parts.insert(0, mandatory[start][0])
        if start == index and index > 0 and re.search(r"(?:[:;]|olarak|asagidaki\w*)\s*$", mandatory[index - 1][1]) and _ENUM_SPLIT.search(sentence):
            parts.insert(0, mandatory[index - 1][0])
        quote = " ".join(" ".join(parts).split())
        key = normalize_text(quote)
        if key in seen or _is_preference(key):
            continue
        seen.add(key)
        scope_match = _SCOPE.search(key[:260])
        if scope_match is None:
            # "Destek Personeli (Kaloriferci): … ustalık belgesine sahip olmak": şart, iki noktadan önceki kadroya aittir.
            before = key[:key.find(required.group(0)[:20])] if required.group(0)[:20] in key else ""
            colon = [match for match in _COLON_SCOPE.finditer(before) if re.search(
                r"personel|memur|isci|tekniker|teknisyen|muhendis|uzman|gorevli|sofor|operator|usta|eleman|\)", match.group(1))]
            scope_match = colon[-1] if colon else None
        scope = re.sub(r"^[\d\s().\-]+", "", scope_match.group(1)).strip() if scope_match else ""
        pieces = _ENUM_SPLIT.split(quote)
        items = []
        if len(pieces) >= 5:  # giriş + en az iki madde
            for label, text in zip(pieces[1::2], pieces[2::2]):
                text = re.split(r"\s+(?:belgelerine|belgelerinden|sertifikalarına|sertifikalarından|belge ve sertifikalarına)\b", text, maxsplit=1, flags=re.I)[0]
                text = text.strip(" ,;.")
                if text:
                    items.append(f"({label}) {text}")
        label = quote[scope_match.start(1):scope_match.end(1)] if scope_match and len(quote) == len(key) else scope
        blocks.append({
            "quote": quote, "normalized": normalized, "items": items, "scope": scope,
            "scope_label": re.sub(r"^[\d\s().\-]+", "", label).strip() or scope,
            "any_of": bool(re.search(r"en az bir|herhangi bir|birine sahip|veya", normalize_text(pieces[0]) if items else key)) and bool(
                re.search(r"en az bir|herhangi bir|birine sahip", key)),
        })
    return blocks


def _assess_other_requirements(candidate, description, mandatory, normalized_text, add, reference_date=None,
                               position_norm="", position_specific=False, title=""):
    reference_date = reference_date or clock.today()

    def first(predicate):
        return next((sentence for sentence, normalized in mandatory if predicate(normalized)), "")

    # ---- YDS / yabancı dil -----------------------------------------------
    yds_minimum, yds_required, yds_quote, yds_letter = None, False, "", ""
    # Uzun bir "a) … b) … c) …" cümlesinde "en az 80 puan" KPSS maddesine ait olabilir:
    # dil şartı yalnızca dilden söz eden maddenin içinde aranır.
    clauses = [
        (sentence, clause) for sentence, whole in mandatory
        for clause in (_ITEM_SPLIT.split(whole) if len(_ITEM_SPLIT.findall(whole)) >= 2 else [whole])
    ]
    for sentence, normalized in clauses:
        if not re.search(r"\b(?:yds|e-yds|yokdil|yabanci dil|ingilizce|almanca|fransizca|arapca|rusca)\b", normalized):
            continue
        minimum_match = re.search(r"(?:en az|asgari)\s*(\d{2,3}(?:[.,]\d+)?)", normalized)
        level_match = re.search(r"(?:en az|asgari)\s*\(?([a-e])\)?\s*(?:duzey\w*|seviye\w*)|\(([a-e])\)\s*(?:duzey\w*|seviye\w*)", normalized)
        if minimum_match and re.search(r"puan|duzey|seviye", normalized):
            yds_minimum = min(yds_minimum or 999.0, float(minimum_match.group(1).replace(",", ".")))
            yds_required, yds_quote = True, yds_quote or sentence
        elif level_match or re.search(r"puan\w*\s+al(?:mak|mis)|belge\w*\s+sahip", normalized):
            yds_required, yds_quote = True, yds_quote or sentence
            letter = (level_match.group(1) or level_match.group(2)) if level_match else None
            if letter:
                letter_score = {"a": 90.0, "b": 80.0, "c": 70.0, "d": 60.0, "e": 50.0}[letter]
                if yds_minimum is None or letter_score < yds_minimum:
                    yds_minimum, yds_letter = letter_score, letter
    if yds_required and (yds_minimum is not None or not _has_zero_score_fallback(description)):
        yds = candidate.get("yds_score")
        wanted = (f"en az ({yds_letter.upper()}) düzeyinde ({yds_minimum:g} puan) " if yds_letter and yds_minimum
                  else f"en az {yds_minimum:g} puanlık " if yds_minimum else "")
        if yds is None and candidate.get("language_state") == "none":
            add("YDS", "not_met", f"İlan {wanted}YDS/yabancı dil belgesi istiyor; profilinizde “yabancı dil belgem / puanım yok” işaretli.", yds_quote)
        elif yds is None:
            add("YDS", "unknown", (
                f"İlan {wanted}YDS/yabancı dil belgesi istiyor; profilde dil puanı bilgisi yok "
                "(Profil > Yabancı dil: puanınızı yazın ya da “belgem yok” seçin)."
            ), yds_quote)
        elif yds_minimum is not None and float(yds) < yds_minimum:
            add("YDS", "not_met", f"YDS puanınız {float(yds):g}; ilan en az {yds_minimum:g} istiyor.", yds_quote)
        else:
            add("YDS", "met", f"YDS puanınız ({float(yds):g}) ilanın şartını karşılıyor.", yds_quote)

    # ---- Yaş (başvuru tarihine göre) -------------------------------------
    age_limit, age_required, age_quote = None, False, ""
    min_age = None
    min_quote = ""
    cutoff = None
    for sentence, normalized in mandatory:
        lower = re.search(r"\b(\d{2})\s+yasini\s+(?:tamamlamis|doldurmus)\s+olmak", normalized)
        if lower:
            min_age, min_quote = int(lower.group(1)), sentence
        birth_limit = re.search(r"\b1\s+ocak\s+(20\d{2}|19\d{2})\s+ve\s+sonrasi\s+dogumlu", normalized)
        if birth_limit:
            cutoff = date(int(birth_limit.group(1)), 1, 1)
            age_required, age_quote = True, sentence
        match = re.search(
            r"(\d{2})\s*(?:\([^)]{0,20}\)\s*)?yas\w*\s+(?:gununu\s+)?(?:doldurmamis|bitirmemis|gun almamis|asmamis|gecmemis)",
            normalized,
        )
        if match:
            age_limit, age_required, age_quote = int(match.group(1)), True, sentence
        elif "yas siniri" in normalized or "ust yas" in normalized:
            age_required, age_quote = True, age_quote or sentence
    if min_age is not None:
        age = candidate_age_on(candidate, reference_date)
        # Genel reşitlik şartı ayrıca bir üst yaş sınırı değildir.
        if age is not None and age < min_age:
            add("Asgari yaş", "not_met", f"En az {min_age} yaş isteniyor. Başvuru tarihinde yaşınız {age}.", min_quote)
    if cutoff:
        birth = candidate.get("birth_date")
        try:
            born = date.fromisoformat(str(birth)[:10])
        except ValueError:
            born = None
        state = "unknown" if not born else "met" if born >= cutoff else "not_met"
        add("Yaş", state, f"{cutoff:%d.%m.%Y} ve sonrası doğumlu olmak gerekiyor. " + (
            "Doğum tarihi eksik." if not born else "Şartı karşılıyorsunuz." if born >= cutoff else "Bu tarihten önce doğmuşsunuz."
        ), age_quote)
    elif age_required:
        age = candidate_age_on(candidate, reference_date)
        when = f"{reference_date:%d.%m.%Y} itibarıyla"
        if age is None:
            add("Yaş", "unknown", f"İlanda {f'{age_limit} ' if age_limit else ''}yaş sınırı var; profilde doğum tarihi belirtilmemiş.", age_quote)
        elif age_limit is not None and int(age) >= age_limit:
            add("Yaş", "not_met", f"{when} {int(age)} yaşındasınız; ilan {age_limit} yaşını doldurmamış olmayı istiyor.", age_quote)
        elif age_limit is None:
            add("Yaş", "unknown", "İlanda yaş sınırı var ancak sınır metinden okunamadı; resmî ilandan doğrulayın.", age_quote)
        else:
            add("Yaş", "met", f"{when} {int(age)} yaşındasınız; yaş şartı karşılanıyor (ilandaki esas tarihi ayrıca kontrol edin).", age_quote)

    # ---- Deneyim (başvuru tarihine göre) ---------------------------------
    experience_years, experience_required, experience_quote = None, False, ""
    for sentence, normalized in mandatory:
        if not any(term in normalized for term in ("deneyim", "tecrube", "calismis olmak")):
            continue
        years = re.search(r"en az\s+(\d+)\s*(?:\([^)]*\)\s*)?yil", normalized)
        if years:
            experience_years, experience_required = min(experience_years or 99, int(years.group(1))), True
            experience_quote = experience_quote or sentence
        elif re.search(r"sahip olmak|aranir|zorunlu|bulunmak", normalized):
            experience_required, experience_quote = True, experience_quote or sentence
    if experience_required:
        have = candidate_experience_on(candidate, reference_date)
        wanted = f"en az {experience_years} yıl " if experience_years else ""
        if candidate.get("experience_state") == "none":
            add("Deneyim", "not_met", f"İlan {wanted}mesleki deneyim istiyor; profilinizde “mesleki deneyimim yok” işaretli.", experience_quote)
        elif have is None:
            add("Deneyim", "unknown", f"İlan {wanted}mesleki deneyim istiyor; profilde deneyim bilgisi belirtilmemiş.", experience_quote)
        elif experience_years is not None and float(have) < experience_years:
            add("Deneyim", "not_met", f"Başvuru tarihinde deneyiminiz {float(have):g} yıl; ilan en az {experience_years} yıl istiyor.", experience_quote)
        else:
            add("Deneyim", "met", f"{float(have):g} yıllık deneyiminiz ilanın şartını karşılıyor.", experience_quote)

    # ---- Sürücü belgesi --------------------------------------------------
    license_quote = first(lambda n: re.search(r"surucu belge|ehliyet", n) and re.search(r"zorunlu|sahibi olmak|sahip olmak|aranir|gereklidir", n))
    if license_quote:
        have = candidate.get("driver_license")
        if have is None:
            add("Sürücü belgesi", "unknown", "Sürücü belgesi şartı var; profilde ehliyet bilgisi belirtilmemiş.", license_quote)
        elif have:
            add("Sürücü belgesi", "met", "Sürücü belgesi şartı karşılanıyor (sınıfını ilandan kontrol edin).", license_quote)
        else:
            add("Sürücü belgesi", "not_met", "İlan sürücü belgesi istiyor; profilinizde sürücü belgesi yok.", license_quote)

    # ---- Sertifika -------------------------------------------------------
    cert_pairs = [(sentence, n) for sentence, n in mandatory if "sertifika" in n and "bilgisayar" in n]
    # "Bilgisayar sertifikası VEYA okulda bilgisayar dersi görmüş olmak": iki seçenekten biri yeterlidir.
    computer_option = next(
        (pair for pair in cert_pairs if "bilgisayar" in pair[1] and "veya" in pair[1] and "bilgisayar dersi" in pair[1]), None,
    )
    if computer_option:
        cert_pairs = [pair for pair in cert_pairs if not ("bilgisayar" in pair[1] and "sertifika" in pair[1])]
        department = normalize_text(f"{candidate.get('department', '')} {candidate.get('department_aliases', '')}")
        owned_text = normalize_text(str(candidate.get("certificates") or ""))
        if any(word in department for word in ("bilgisayar", "yazilim", "bilisim")):
            add("Bilgisayar belgesi", "met", "Sertifika ya da okulda bilgisayar dersi isteniyor; bölümünüz bilgisayar dersi içerir (transkriptle belgelenir).", computer_option[0])
        elif "bilgisayar" in owned_text:
            add("Bilgisayar belgesi", "met", "Profilinizde bilgisayar sertifikası var.", computer_option[0])
        else:
            add("Bilgisayar belgesi", "unknown", "Bilgisayar sertifikası ya da okulda bilgisayar dersi görmüş olmak isteniyor; transkriptinizden doğrulayın.", computer_option[0])
    used = {pair[1] for pair in cert_pairs} if computer_option else set()
    state = str(candidate.get("certificate_state") or "")
    owned = [normalize_text(c).strip() for c in re.split(r"[,;\n]", str(candidate.get("certificates") or "")) if len(c.strip()) >= 3]
    if owned:
        state = "has"
    certificate_seen = False
    for block in certificate_requirements(mandatory, description):
        if block["normalized"] in used:
            continue
        scope = block["scope"]
        # Kadronun kendi şart listesindeki belge, ilanın "belgeler" bölümünde aynı kadro için yinelenir: bir kez gösterilir.
        if certificate_seen and scope and position_specific:
            continue
        certificate_seen = True
        if scope and position_norm and scope in position_norm:
            scope = ""  # bu kadro tam da o nitelik: şart doğrudan bağlar
        elif scope and position_specific:
            continue  # başka bir niteliğin/kadronun şartı
        items = block["items"]
        listed = "; ".join(items) if items else " ".join(block["quote"].split())[:300]
        any_of = block["any_of"]
        prefix = f"Yalnızca “{block['scope_label']}” niteliği için: " if scope else ""
        missing = [item for item in items if not any(name in normalize_text(item) or normalize_text(item) in name for name in owned)]
        if state == "has" and ((items and not missing) or (any_of and len(missing) < len(items)) or (not items and any(name in block["normalized"] for name in owned))):
            add("Sertifika", "met", f"{prefix}Profildeki sertifika/belge ilanın istediğiyle eşleşiyor ({listed}).", block["quote"])
        elif state == "has":
            wanted = "; ".join(missing) if missing else listed
            add("Sertifika", "unknown", (
                f"{prefix}İlan şu belgeleri zorunlu tutuyor: {wanted}. Profilinizdeki sertifikalar arasında bu adla kayıt yok; "
                "sahipseniz profilinize ekleyin, değilseniz bu şartı karşılamıyorsunuz."
            ), block["quote"])
        elif state == "none" and not scope and not position_specific and _multiple_positions(title, normalized_text):
            add("Sertifika", "unknown", (
                f"İlanın kadrolarından en az biri şu belgeleri zorunlu tutuyor: {listed}. Profilinizde “sertifikam / belgem yok” işaretli; "
                "bu şartın hangi kadroya ait olduğu kadro tablosundan okunamadı, resmî ilandan doğrulayın."
            ), block["quote"])
        elif state == "none" and not scope:
            add("Sertifika", "not_met", (
                f"İlan {'şu belgelerden en az birini' if any_of else 'şu belgeleri'} zorunlu tutuyor: {listed}. "
                "Profilinizde “sertifikam / belgem yok” işaretli."
            ), block["quote"])
        elif state == "none":
            add("Sertifika", "unknown", (
                f"{prefix}{listed} zorunlu. Profilinizde “sertifikam / belgem yok” işaretli; bu niteliğe uygun değilsiniz. "
                "İlanın başka nitelikleri varsa onlar için ayrıca doğrulayın."
            ), block["quote"])
        else:
            add("Sertifika", "unknown", (
                f"{prefix}Zorunlu belge/sertifika şartı var: {listed}. Profilde sertifika durumu belirtilmemiş "
                "(Profil > Sertifikalar: sahip olduklarınızı yazın ya da “sertifikam yok” seçin)."
            ), block["quote"])

    # ---- Programlama dili belgeleme --------------------------------------
    if re.search(r"programlama dillerinden en az (?:iki|ikisini|2)", normalized_text):
        quote = first(lambda n: "programlama dil" in n)
        if not candidate.get("programming_language_evidence"):
            add("Programlama dilleri", "unknown", "En az iki programlama dilini bildiğini belgeleme şartı var; profilde belirtilmemiş.", quote)
        else:
            add("Programlama dilleri", "met", "Profilde programlama dili bilgisi bulunuyor.", quote)

    # ---- Cinsiyet (kadro satırında veya başlıkta belirtilmişse) -----------
    gender_match = re.search(r"cinsiyet\w*\s*[:：]?\s*(erkek|kadin)(?!\s*/|\s*(?:ve|veya)\s)", normalized_text)
    if not gender_match:
        gender_match = re.search(
            r"\b(?:uzman erbas|infaz ve koruma memuru|koruma ve guvenlik gorevlisi)\b[^.\n]{0,40}\((erkek|kadin)\)",
            normalized_text,
        )
    gender_quote = ""
    if not gender_match and position_specific:
        gender_match = re.search(r"\(\s*(erkek|kadin)\s*\)", position_norm)
    if not gender_match and position_specific:
        for sentence, normalized in mandatory:
            found = re.match(r"^[\d\-.)\s]*(erkek|kadin)\s+(?:aday\s+)?olmak\b", normalized)
            if found:
                gender_match, gender_quote = found, sentence
                break
    if gender_match:
        wanted = gender_match.group(1)
        have = normalize_text(str(candidate.get("gender") or "")).strip()
        label = "Erkek" if wanted == "erkek" else "Kadın"
        if not have:
            add("Cinsiyet", "unknown", f"Kadro {label} adaylar için; profilde cinsiyet bilgisi yok.", gender_quote or f"Cinsiyet: {label}")
        elif have == wanted:
            add("Cinsiyet", "met", f"Kadro {label} adaylar için; profilinizle uyumlu.", gender_quote or f"Cinsiyet: {label}")
        else:
            add("Cinsiyet", "not_met", f"Kadro yalnızca {label} adaylar için.", gender_quote or f"Cinsiyet: {label}")

    # ---- Boy / kilo (zabıta, itfaiye, İKM vb.) --------------------------------
    # Cümlede "X pozisyonu için" kalıbı varsa ve ben o pozisyon değilsem → sadece bilgi notu.
    body_sentences = [
        (sentence, normalized) for sentence, normalized in mandatory
        if re.search(r"\bboy\w*", normalized) and re.search(r"1[.,]\d{2}\s*(?:m|metre)|\d{3}\s*cm|kilo", normalized)
    ]
    if body_sentences:
        body_quote = body_sentences[0][0]
        body_normalized = body_sentences[0][1]
        # "İnfaz ve Koruma Memuru pozisyonu için ..." gibi başka kadro kapsamını tespit et
        scoped_body = re.search(
            r"([\w\s/-]{3,50}?(?:memuru|muhendisi|teknikeri|personeli|gorevlisi))\w*\s+(?:pozisyon\w*\s+)?icin\b",
            body_normalized,
        )
        is_other_position_scope = (
            scoped_body is not None
            and position_norm
            and scoped_body.group(1).strip() not in position_norm
        )
        if is_other_position_scope:
            # Bu şart yalnızca başka bir pozisyona aitse baktığımız kadroda HİÇ GÖSTERME
            pass
        else:
            add("Boy / kilo", "informational",
                "İlanda boy/kilo şartı var, başvurmadan önce kontrol et.",
                body_quote)

    # ---- Öğrencilik ve vardiya -------------------------------------------
    student = first(lambda n: re.search(r"aktif (?:orgun egitim )?ogrenci\w* (?:olarak kaydi )?(?:olmamak|bulunmamak)", n))
    if student:
        add("Öğrencilik", "unknown", "Aktif öğrencilik kısıtı var. Mezuniyet bilgisi güncel öğrencilik durumunu doğrulamıyor.", student)
    shift_quote = first(lambda n: "vardiya" in n)
    if shift_quote:
        shifts = candidate.get("accepts_shifts")
        if shifts is True:
            add("Vardiya", "met", "Vardiyalı çalışma şartını kabul ediyorsunuz.", shift_quote)
        elif shifts is False:
            add("Vardiya", "not_met", "İlan vardiyalı çalışma içeriyor; profilinizde vardiya kabul edilmiyor.", shift_quote)
        else:
            add("Vardiya", "unknown", "Vardiyalı çalışma şartı var; profilde tercih belirtilmemiş.", shift_quote)


def _blank_to_none(value):
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    return value


def parse_kpss_scores(stored_profile) -> dict[str, float]:
    """Profildeki bütün KPSS puanlarını {"P3": 87.6} biçiminde döndürür."""
    get = (
        stored_profile.get
        if isinstance(stored_profile, dict)
        else lambda key, default=None: getattr(stored_profile, key, default)
    )
    scores: dict[str, float] = {}
    raw = get("kpss_scores")
    if isinstance(raw, str) and raw.strip():
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = {}
    if isinstance(raw, dict):
        for key, value in raw.items():
            try:
                scores[str(key).strip().upper()] = float(value)
            except (TypeError, ValueError):
                continue
    legacy = get("kpss_p3")
    if legacy is not None and not scores:
        legacy_type = str(get("kpss_score_type") or "P3").strip().upper() or "P3"
        scores[legacy_type] = float(legacy)
    return scores


def _json_list(value):
    if isinstance(value, list):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, list) else []
        except ValueError:
            return []
    return []


def build_candidate_profile(stored_profile=None):
    stored_profile = stored_profile or {}
    get = (
        stored_profile.get
        if isinstance(stored_profile, dict)
        else lambda key, default=None: getattr(stored_profile, key, default)
    )
    scores = parse_kpss_scores(stored_profile)
    best_type = max(scores, key=scores.get) if scores else ""
    primary = "P3" if "P3" in scores else best_type

    # Eğitim kayıtları varsa en yüksek düzey ve bütün bölümler kullanılır.
    educations = [item for item in _json_list(get("educations")) if isinstance(item, dict)]
    degree = get("degree") or ""
    department = get("department") or ""
    aliases = [get("department_aliases") or ""]
    if educations:
        ranked = sorted(educations, key=lambda item: degree_level(str(item.get("level") or "")) or 0, reverse=True)
        degree = str(ranked[0].get("level") or degree)
        top_level = degree_level(degree) or 0
        departments = [str(item.get("department") or "").strip() for item in ranked if str(item.get("department") or "").strip()]
        # Bölüm eşleşmesinde yalnızca en yüksek düzeydeki (ve lisans üstü) kayıtlar esas alınır.
        primary_departments = [
            str(item.get("department") or "").strip() for item in ranked
            if (degree_level(str(item.get("level") or "")) or 0) >= min(top_level, 3) and str(item.get("department") or "").strip()
        ] or departments
        if primary_departments:
            department = primary_departments[0]
            aliases.extend(primary_departments[1:])

    birth = get("birth_date")
    experiences = [item for item in _json_list(get("experiences")) if isinstance(item, dict)]
    preferences = get("preferences")
    if isinstance(preferences, str):
        try:
            preferences = json.loads(preferences or "{}")
        except ValueError:
            preferences = {}
    return {
        "degree": degree,
        "department": department,
        "department_aliases": ", ".join(item for item in aliases if item),
        "faculty": get("faculty") or "",
        "university": get("university") or "",
        "kpss_year": get("kpss_year"),
        "kpss_score_type": primary,
        "kpss_score": scores.get(primary),
        "kpss_scores": scores,
        "preferred_locations": get("preferred_locations") or "Türkiye geneli",
        "preferences": preferences if isinstance(preferences, dict) else {},
        "accepts_shifts": get("accepts_shifts"),
        "yds_score": _blank_to_none(get("yds_score")),
        # "" = bilgi yok, "none" = dil belgem/puanım yok, "has" = var (puan `yds_score` alanında)
        "language_state": get("language_state") or "",
        "age": _blank_to_none(get("age")),
        "birth_date": birth.isoformat() if isinstance(birth, date) else (birth or None),
        "driver_license": _blank_to_none(get("driver_license")),
        "gender": get("gender") or "",
        "special_status": get("special_status") or "",
        "military_status": get("military_status") or "",
        "experience_years": _blank_to_none(get("experience_years")),
        "experiences": experiences,
        "experience_state": get("experience_state") or "",
        "has_internship": _blank_to_none(get("has_internship")),
        "internship_description": get("internship_description") or "",
        "certificates": _blank_to_none(get("certificates")),
        # "" = belirtilmedi, "none" = sertifikam yok, "has" = var (adları `certificates` alanında)
        "certificate_state": get("certificate_state") or "",
        "programming_language_evidence": _blank_to_none(get("programming_language_evidence")),
        "skills": get("skills") or "",
    }

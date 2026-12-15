"""Metin ilanlarında kadro kodu ve bölüm sınırlarından şartların kapsamını bulur."""

import re

from .eligibility import _sentences, normalize_text, reflow_text

# Ayraç veya boşluk sonrasında unvan aranır. Ek ve tablo numaraları kadro kodu değildir.
_CODE = r"(?!(?:EK|TABLO|FORM|MADDE|SAYFA)\s*[-–—])[A-ZÇĞİÖŞÜ]{1,12}\s*[-–—]\s*\d{1,4}"
_HEADING = re.compile(
    rf"^(?:(?i:Kadro Kodu|Pozisyon Kodu|İlan Kodu)\s*:\s*)?({_CODE})(?:\s*[-–—:.)]\s*|\s+)([A-ZÇĞİÖŞÜ].{{2,160}})$"
)
_COMMON = re.compile(r"^(?:[\divxabc]+[.)-]\s*)?(?:genel|ortak)\s+(?:basvuru\s+)?(?:sart|kosul|nitelik)\w*")
_SECTION = re.compile(
    r"^(?:[\divxabc]+[.)-]\s*)?(?:ilan edilen pozisyonlar|aranan nitelikler|ozel sartlar|"
    r"basvuru (?:takvimi|sekli|suresi|tarihi)|istenilen belgeler|diger aciklamalar|"
    r"yerlestirme islemleri|sinav sekli|degerlendirme sonuclari|ilan numarasi)\b"
)
_ALL = re.compile(r"\b(?:tum|butun|her bir) (?:pozisyon|unvan|kadro|aday)\w*")
_REF = re.compile(r"\b([a-z]{1,12}\s*[-–—]\s*\d{1,4})\s+(?:(?:numarali|kodlu|nolu)\s+)?(?:ilan|kadro|pozisyon)\w*")
_SPECIFIC = re.compile(
    r"\b(?:\w+ (?:kadrosu|pozisyonu|unvani)\w* (?:icin|basvur)|"
    r"(?:asci|sofor|muhendis|tekniker|hizmetli|operator|memur|personel|gorevli)\w* icin)\b"
)
_SPECIAL = re.compile(r"sertifika|belgesi\w* sahip|belgelerine sahip|ehliyet|surucu belge|deneyim|tecrube|mezun olmak")
_MULTI = re.compile(r"\b(?:kadrolar|pozisyonlar|unvanlar)\w*")


def _key(code: str) -> str:
    return re.sub(r"\s+", "", normalize_text(code)).replace("–", "-").replace("—", "-")


def shared_for_position(text: str, title: str, code: str = "") -> str:
    """Ortak metindeki açık unvan/kod göndermelerini yalnızca muhatabına ilet."""
    result = []
    name = normalize_text(title)
    for sentence in _sentences(reflow_text(text)):
        norm = normalize_text(sentence)
        ref = _REF.search(norm)
        if ref:
            if _key(ref[1]) != code and not re.search(r"\b" + re.escape(_key(ref[1])) + r"\b", name):
                continue
        elif not _ALL.search(norm):
            scope = _SPECIFIC.search(norm)
            if scope and scope[0].split()[0] not in name:
                continue
        result.append(sentence)
    return "\n".join(result)


def common_lines(lines: list[str]) -> str:
    shared = []
    inside = False
    for line in lines:
        norm = normalize_text(line.strip())
        if _COMMON.match(norm):
            inside = True
            if ":" in line and line.partition(":")[2].strip():
                shared.append(line.partition(":")[2].strip())
            continue
        if _SECTION.match(norm) or _HEADING.match(line):
            inside = False
        explicit = _ALL.search(norm) and re.search(
            r"olmak|olmamak|gerek|kpss|belge|sertifika|vardiya|sart|zorunlu|aranir|mezun|yas|deneyim|tecrube|puan", norm)
        if inside or explicit or _REF.search(norm):
            shared.append(line)
    return "\n".join(shared)


def coded_blocks(text: str) -> list[tuple[str, str, str, str, str]]:
    """Kod, başlık, kendi şartları ve ortak şartlar. Sondaki başvuru menüsü tekrarlanabilir."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    headers = [(i, match) for i, line in enumerate(lines)
               if (match := _HEADING.match(line)) and not _REF.match(normalize_text(line))]
    if len({_key(m[1]) for _, m in headers}) < 2:
        return []
    blocks = {}
    outside = lines[:headers[0][0]]
    for index, (start, match) in enumerate(headers):
        limit = headers[index + 1][0] if index + 1 < len(headers) else len(lines)
        block = lines[start + 1:limit]
        stop = next((i for i, line in enumerate(block)
                     if (_SECTION.match(normalize_text(line)) and not re.match(
                         r"^(?:aranan nitelikler|ozel sartlar)", normalize_text(line)))
                     or _COMMON.match(normalize_text(line))), len(block))
        outside.extend(block[stop:])
        code = _key(match[1])
        # Kodla veya "tüm adaylar" ile kapsamı belirtilen satır, sayfadaki
        # konumuna bakılmadan doğru kadrolara yönlendirilir.
        own = []
        for line in block[:stop]:
            norm = normalize_text(line)
            if _REF.search(norm) or _ALL.search(norm):
                outside.append(line)
            else:
                own.append(line)
        body = "\n".join(own)
        if code not in blocks or (body and not blocks[code][2]):
            blocks[code] = (match[1], match[2], body)
    if not any(re.search(r"mezun|kpss|ogrenim|sertifika", normalize_text(b[2])) for b in blocks.values()):
        return []
    shared = common_lines(outside)
    return [(code, header, title, body, shared_for_position(shared, title, code))
            for code, (header, title, body) in blocks.items()]


def unresolved_scope(text: str) -> bool:
    """Karma şartları tek kadro gibi puanlamak yerine sadece açık ortak koşulları tut."""
    norm = normalize_text(text)
    return (len(set(_REF.findall(norm))) >= 2
            or (len(set(re.findall(r"\b(?:asci|sofor|hizmetli|muhendis|memur|tekniker|operator)\b", norm))) >= 2
                and bool(_SPECIAL.search(norm)))
            or len(set(re.findall(r"(?m)^\s*(?!(?:ek|tablo|form|madde|sayfa)-)([a-z]{1,10}-\d+)\b", norm))) >= 2
            or len(set(re.findall(r"\b(\w+) (?:kadrosu|pozisyonu|unvani)\w* (?:icin|basvur)", norm))) >= 2
            or bool(_MULTI.search(norm) and re.search(r"ozel sartlar|aranan nitelikler|kadro kodu", norm)
                    and _SPECIAL.search(norm)))


def table_notes(outside: str, original: str, title: str) -> tuple[str, bool]:
    """Tablo dışı metinde kaybolmuş başlıkları belge metninden kontrol et."""
    explicit = common_lines((original or outside).splitlines())
    matched = shared_for_position(outside, title)
    uncertain = False
    keep = []
    mixed = unresolved_scope(outside)
    for line in matched.splitlines():
        norm = normalize_text(line)
        if _REF.search(norm) or _SPECIFIC.search(norm) or _ALL.search(norm) or line in explicit:
            keep.append(line)
        elif _SPECIAL.search(norm) and (mixed or re.search(r"sertifika|belgesine sahip|ehliyet", norm)):
            uncertain = True
        else:
            keep.append(line)
    return "\n".join(keep), uncertain

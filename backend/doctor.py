"""Kurulum denetimi: `python -m backend.doctor`

Uygulamanın bu bilgisayarda eksiksiz çalışması için gereken her bileşeni gerçekten çalıştırarak
dener (yalnızca "kurulu mu" diye bakmaz) ve eksik olan için tek satırlık çözümü yazar:
Python sürümü, Python paketleri, Chromium (Kariyer Kapısı ve İlan.gov.tr için), OCR motoru
(taranmış PDF'ler için), veritabanı, giriş şifresi ayarı ve arayüz bağımlılıkları.

Hiçbir şeyi değiştirmez; veritabanını yalnızca okur. Windows, macOS ve Linux'ta aynı komuttur.
"""

from __future__ import annotations

import importlib
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYTHON = "py -3" if os.name == "nt" else "python3"
VENV_PYTHON = r".venv\Scripts\python" if os.name == "nt" else ".venv/bin/python"

PACKAGES = (
    # (içe aktarma adı, ne için, zorunlu mu)
    ("fastapi", "uygulama sunucusu", True),
    ("uvicorn", "uygulama sunucusu", True),
    ("sqlalchemy", "veritabanı", True),
    ("requests", "kaynaklardan ilan çekme", True),
    ("pdfplumber", "PDF ilan metni ve kadro tablosu", True),
    ("docx", "DOCX ilan ekleri", True),
    ("playwright", "Kariyer Kapısı ve İlan.gov.tr (tarayıcı gerektirir)", True),
    ("cryptography", "eksik sertifika zincirini doğrulayarak tamamlama", True),
    ("certifi", "güvenilir kök sertifikalar", True),
    ("rapidocr_onnxruntime", "taranmış PDF'ler için OCR", False),
    ("pypdfium2", "OCR için PDF sayfalarını görüntüye çevirme", False),
    ("numpy", "OCR", False),
)


def _check(name: str, ok: bool, detail: str, fix: str = "", required: bool = True) -> dict:
    return {"name": name, "ok": ok, "detail": detail, "fix": "" if ok else fix, "required": required}


def check_python() -> dict:
    version = sys.version_info
    ok = version >= (3, 11)
    return _check("Python sürümü", ok, f"{version.major}.{version.minor}.{version.micro}",
                  "Python 3.11 ya da daha yenisini kurun: https://www.python.org/downloads/ (kurulumda “Add python.exe to PATH” işaretli olsun)")


def check_packages() -> list[dict]:
    results = []
    for module, purpose, required in PACKAGES:
        try:
            importlib.import_module(module)
            results.append(_check(f"Paket: {module}", True, purpose, required=required))
        except Exception as error:  # eksik ya da bozuk kurulum
            results.append(_check(
                f"Paket: {module}", False, f"{purpose} — {type(error).__name__}: {str(error)[:120]}",
                f"{VENV_PYTHON} -m pip install -r requirements.txt", required,
            ))
    return results


def check_browser() -> dict:
    from .diagnose import browser_check

    outcome = browser_check()
    return _check("Chromium (tarayıcı)", outcome["ok"], outcome["detail"], f"{VENV_PYTHON} -m playwright install chromium")


def check_ocr() -> dict:
    """OCR motorunu küçük bir deneme görüntüsüyle gerçekten çalıştırır."""
    from . import ocr

    if not ocr.ocr_enabled():
        return _check("OCR motoru", False, "CAREERPILOT_OCR=off ile kapatılmış", ".env dosyasında CAREERPILOT_OCR=on yapın", False)
    try:
        import numpy
        from PIL import Image, ImageDraw

        image = Image.new("RGB", (640, 120), "white")
        ImageDraw.Draw(image).text((20, 40), "KPSS 2026 ILAN 12345", fill="black")
        result, _ = ocr._engine()(numpy.array(image.resize((1280, 240))))
        text = " ".join(str(item[1]) for item in result or [])
        return _check("OCR motoru", True, f"çalışıyor (deneme okuması: “{text[:40] or 'metin yok'}”)", required=False)
    except Exception as error:
        return _check("OCR motoru", False, f"{type(error).__name__}: {str(error)[:160]}",
                      f"{VENV_PYTHON} -m pip install -r requirements.txt  (Windows'ta hata sürerse: Microsoft Visual C++ 2015-2022 Redistributable x64 kurun)",
                      False)


def check_database() -> dict:
    from sqlalchemy import func, select

    from .database import DATABASE_URL, engine, storage_status
    from .migrate import migration_database_path, pending_changes

    try:
        from . import models
        from .database import Base

        path = migration_database_path(DATABASE_URL)
        if path is not None and not path.exists():
            return _check("Veritabanı", True, f"{path} henüz yok; uygulama ilk açılışta oluşturur")
        changes = pending_changes(engine, Base.metadata)
        with engine.connect() as connection:
            jobs = connection.execute(select(func.count()).select_from(models.Job)).scalar_one() if "jobs" not in changes["tables"] else 0
        pending = len(changes["tables"]) + len(changes["columns"])
        note = f"{storage_status()['backend']} · {jobs} ilan"
        if pending:
            note += f" · {pending} eksik tablo/sütun var: uygulama açılışta yedek alıp ekler (hiçbir veri silinmez)"
        return _check("Veritabanı", True, note)
    except Exception as error:
        return _check("Veritabanı", False, f"{type(error).__name__}: {str(error)[:160]}", "DATABASE_URL ayarını ve dosya iznini kontrol edin")


def _env_file_values() -> dict[str, str]:
    """`.env` dosyasındaki ayarlar (yalnızca var/yok denetimi için; değerler hiçbir yere yazılmaz)."""
    values: dict[str, str] = {}
    path = ROOT / ".env"
    if path.is_file():
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, _, value = line.partition("=")
                values[key.strip()] = value.strip().strip("\"'")
    return values


def check_settings() -> list[dict]:
    env = {**_env_file_values(), **os.environ}
    password = bool(env.get("CAREERPILOT_PASSWORD"))
    secret = len(env.get("CAREERPILOT_SESSION_SECRET", "")) >= 16
    return [
        _check("Giriş şifresi (.env)", password, "ayarlı" if password else "CAREERPILOT_PASSWORD yok",
               ".env.example dosyasını .env olarak kopyalayıp CAREERPILOT_PASSWORD satırını doldurun"),
        _check("Oturum anahtarı (.env)", secret, "ayarlı" if secret else "CAREERPILOT_SESSION_SECRET yok ya da 16 karakterden kısa",
               f'{VENV_PYTHON} -c "import secrets; print(secrets.token_urlsafe(48))"  çıktısını .env içine CAREERPILOT_SESSION_SECRET= olarak yazın'),
    ]


def check_frontend() -> list[dict]:
    node = shutil.which("node")
    modules = (ROOT / "frontend" / "node_modules").is_dir()
    return [
        _check("Node.js (arayüz)", bool(node), node or "bulunamadı", "Node.js LTS kurun: https://nodejs.org/"),
        _check("Arayüz paketleri", modules, "frontend/node_modules var" if modules else "kurulmamış", "cd frontend && npm install"),
    ]


def run() -> list[dict]:
    results = [check_python(), *check_packages()]
    for check in (check_browser, check_ocr, check_database):
        try:
            results.append(check())
        except Exception as error:  # bir denetimin çökmesi diğerlerini engellemez
            results.append(_check(check.__name__, False, f"{type(error).__name__}: {str(error)[:160]}", "", True))
    for group in (check_settings, check_frontend):
        try:
            results.extend(group())
        except Exception as error:
            results.append(_check(group.__name__, False, f"{type(error).__name__}: {str(error)[:160]}", "", True))
    return results


def report(results: list[dict]) -> str:
    lines = ["CareerPilot kurulum denetimi", ""]
    for item in results:
        mark = "TAMAM " if item["ok"] else ("EKSİK " if item["required"] else "UYARI ")
        lines.append(f"[{mark}] {item['name']}: {item['detail']}")
        if item["fix"]:
            lines.append(f"         Çözüm: {item['fix']}")
    missing = [item for item in results if not item["ok"] and item["required"]]
    optional = [item for item in results if not item["ok"] and not item["required"]]
    lines.append("")
    if missing:
        lines.append(f"{len(missing)} zorunlu bileşen eksik. Yukarıdaki “Çözüm” satırlarını uygulayıp komutu yeniden çalıştırın.")
    elif optional:
        lines.append("Zorunlu bileşenler tamam. Uyarılar giderilmezse taranmış PDF'ler okunamaz ve “Okunamayanlar” listesinde kalır.")
    else:
        lines.append("Her şey tamam.")
    return "\n".join(lines)


if __name__ == "__main__":
    outcome = run()
    print(report(outcome))
    sys.exit(1 if any(not item["ok"] and item["required"] for item in outcome) else 0)

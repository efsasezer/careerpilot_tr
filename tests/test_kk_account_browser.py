"""Kariyer Kapısı hesap aktarımının tarayıcı akışı, yerel bir TAKLİT siteye karşı uçtan uca denenir.

Gerçek sitenin hesap sayfaları yalnızca e-Devlet girişiyle görülebildiği için burada gerçek site DEĞİL,
onun herkese açık sayfasından bilinen davranışını taklit eden küçük bir sunucu kullanılır:
- giriş bağlantısı başka bir alan adına (e-Devlet) götürür,
- giriş `/elogin` adresine döner ve oradan yine `/isealim` adresine yönlenir (adres girişten önceki ile AYNI),
- hesap menüsü Başvurularım / İptal Edilen Başvurularım / Sınavlarım bağlantılarını gösterir,
- tablolar sayfa açıldıktan sonra betikle doldurulur, "Kurum Bilgisi" tek hücrede üç satırdır.
Bu test giriş algılama, bekleme, bölüm okuma ve hata ayrımı mantığını doğrular; gerçek sitenin
oturum açıkken nasıl göründüğünü doğrulamaz.
"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import re
import threading

import pytest

from backend import kk_account

ROWS = [
    ("TÜRKİYE ŞEKER FABRİKALARI A.Ş. GENEL MÜDÜRLÜĞÜ / PERSONEL DAİRE BAŞKANLIĞI<br>SÖZLEŞMELİ MÜHENDİS VE TEKNİKER GİRİŞ SINAV İLANI<br>BİLGİSAYAR MÜHENDİSİ",
     "Aday KPSS Puan Sıralamasına Giremedi", "Değerlendirme Aşaması Yoktur"),
    ("NÜKLEER DÜZENLEME KURUMU BAŞKANLIĞI / İNSAN KAYNAKLARI GRUP BAŞKANLIĞI<br>SÖZLEŞMELİ BİLİŞİM PERSONELİ GİRİŞ SINAVI İLANI<br>YAZILIM UZMANI",
     "Başvuru Bekliyor<br>Başvuru tamamlanmıştır.", ""),
]


def _page(body: str) -> bytes:
    return f"<!doctype html><html lang='tr'><head><meta charset='utf-8'><title>Kariyer Kapısı</title></head><body>{body}</body></html>".encode("utf-8")


def _table(headers, rows, empty="") -> str:
    head = "".join(f"<th>{name}</th>" for name in headers)
    data = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows) or f"<tr><td colspan='{len(headers)}'>{empty}</td></tr>"
    # Satırlar, gerçek sitedeki gibi, sayfa yüklendikten sonra eklenir.
    return (f"<table id='t'><thead><tr>{head}</tr></thead><tbody></tbody></table>"
            f"<script>setTimeout(() => document.querySelector('#t tbody').innerHTML = {data!r}, 400)</script>")


class _Site(BaseHTTPRequestHandler):
    port = 0
    header_only_applications = False

    def log_message(self, *args):  # sessiz
        pass

    def _send(self, body: bytes, status=200, headers=()):
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        logged_in = "session=1" in (self.headers.get("Cookie") or "")
        if self.headers.get("Host", "").startswith("localhost"):  # "e-Devlet" (başka alan adı)
            return self._send(_page(f"<h1>e-Devlet Kapısı</h1><a id='tamam' href='http://127.0.0.1:{self.port}/elogin?code=abc'>Giriş Yap</a>"))
        if path == "/elogin":
            return self._send(b"", 302, [("Location", "/isealim"), ("Set-Cookie", "session=1; Path=/")])
        menu = ("<nav><a href='Basvurularim'>Başvurularım</a><a href='IptalEdilenBasvurularim'>İptal Edilen Başvurularım</a>"
                "<a href='Sinavlarim'>Sınavlarım</a><a href='/Logout'>Çıkış</a></nav>")
        if path == "/isealim":
            if logged_in:
                return self._send(_page(menu + "<a href='IlanDetay?i=1'>Başvur</a>"))
            return self._send(_page(f"<a href='http://localhost:{self.port}/giris'>e-Devlet ile Giriş</a><a href='IlanDetay?i=1'>Başvur</a>"))
        if not logged_in:
            return self._send(b"", 302, [("Location", "/isealim")])
        if path == "/Basvurularim":
            if self.header_only_applications:
                table = "<table><thead><tr><th>Kurum Bilgisi</th><th>Durum</th></tr></thead><tbody></tbody></table>"
                return self._send(_page(menu + table))
            return self._send(_page(menu + _table(["Kurum Bilgisi", "Durum", "Değerlendirme Sonuçları"], ROWS)))
        if path == "/IptalEdilenBasvurularim":
            return self._send(_page(menu + _table(["Kurum Bilgisi", "Durum"], [], "Kayıt bulunamadı")))
        if path == "/Sinavlarim":
            return self._send(_page(menu + _table(["Kurum Bilgisi", "Sınav Tarihi", "Sınav Yeri"],
                                                   [("AFAD<br>Denetçi Yardımcısı Giriş Sınavı", "12.12.2026 10:00", "Ankara")])))
        return self._send(_page("yok"), 404)


@pytest.fixture(scope="module")
def site():
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            playwright.chromium.launch(headless=True).close()
    except Exception as error:  # Chromium kurulu değilse bu dosya atlanır
        pytest.skip(f"Chromium çalıştırılamadı: {error}")
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Site)
    _Site.port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{_Site.port}/isealim"
    server.shutdown()


def _user(page):
    """Kullanıcının yaptığını taklit eder: giriş bağlantısına, sonra e-Devlet'te "Giriş Yap"a tıklar."""
    for selector in ("#tamam", "text=e-Devlet ile Giriş"):
        if page.locator(selector).count():
            page.locator(selector).first.click()
            return


def test_login_is_detected_although_the_address_is_the_same_as_before_login(site):
    messages = []
    outcome = kk_account.read_account(on_status=messages.append, login_wait=30, start_url=site, site_host="127.0.0.1", headless=True, on_tick=_user)
    assert outcome.get("error") is None and outcome["phase"] == "read"
    # Kök neden kanıtı: girişten sonra adres yine /isealim. Eski kod girişi "/isealim dışında bir adres"
    # görünce anlıyordu; bu adreste hiçbir zaman eşleşmediği için "Giriş yapılmadı ya da süre doldu" diyordu.
    assert outcome["path"][0] == "127.0.0.1/isealim" and "localhost/giris" in outcome["path"]
    assert outcome["path"][-1].startswith("127.0.0.1/")
    old_rule = re.compile(r"127\.0\.0\.1:\d+/(?!isealim|elogin)[^?#]+", re.I)
    assert old_rule.search(site) is None
    assert {name: info["status"] for name, info in outcome["sections"].items()} == {"applications": "ok", "cancelled": "empty", "exams": "ok"}
    assert outcome["sections"]["applications"]["columns"] == ["Kurum Bilgisi", "Durum", "Değerlendirme Sonuçları"]
    seker, nuclear, exam = outcome["records"]
    assert (seker["organization"], seker["position"], seker["status"], seker["result"]) == (
        "TÜRKİYE ŞEKER FABRİKALARI A.Ş. GENEL MÜDÜRLÜĞÜ", "BİLGİSAYAR MÜHENDİSİ", "Aday KPSS Puan Sıralamasına Giremedi", "Değerlendirme Aşaması Yoktur")
    assert (nuclear["title"], nuclear["status"], nuclear["status_detail"]) == ("SÖZLEŞMELİ BİLİŞİM PERSONELİ GİRİŞ SINAVI İLANI", "Başvuru Bekliyor", "Başvuru tamamlanmıştır.")
    assert exam["section"] == "exams" and exam["exam_date"].isoformat() == "2026-12-12" and exam["exam_time"] == "10:00"
    assert any("e-Devlet giriş sayfasındasın" in message for message in messages) and any("Başvurularım okunuyor" in message for message in messages)
    assert all("code=" not in step for step in outcome["path"])  # sorgu parametreleri kaydedilmez


def test_not_logging_in_is_reported_as_such_and_differs_from_an_unfinished_login(site):
    idle = kk_account.read_account(login_wait=3, start_url=site, site_host="127.0.0.1", headless=True)
    assert idle["error_code"] == "login_not_started" and "tıklanmadı" in idle["error"] and idle["records"] == []

    def only_open_login(page):
        if page.locator("text=e-Devlet ile Giriş").count():
            page.locator("text=e-Devlet ile Giriş").first.click()

    unfinished = kk_account.read_account(login_wait=4, start_url=site, site_host="127.0.0.1", headless=True, on_tick=only_open_login)
    assert unfinished["error_code"] == "login_not_completed" and "dönülmedi" in unfinished["error"]
    assert idle["error"] != unfinished["error"]


def test_closing_the_window_is_not_reported_as_a_timeout(site):
    closed = kk_account.read_account(login_wait=30, start_url=site, site_host="127.0.0.1", headless=True, on_tick=lambda page: page.close())
    assert closed["error_code"] == "window_closed" and "kapatıldı" in closed["error"]


def test_table_headers_without_records_are_not_reported_as_an_empty_account(site):
    _Site.header_only_applications = True
    try:
        outcome = kk_account.read_account(
            login_wait=30, start_url=site, site_host="127.0.0.1", headless=True, on_tick=_user,
        )
    finally:
        _Site.header_only_applications = False
    assert outcome["sections"]["applications"]["status"] == "unreadable"


class _CardAndModalSite(_Site):
    def do_GET(self):
        path = self.path.split("?")[0]
        logged_in = "session=1" in (self.headers.get("Cookie") or "")
        if path != "/" and path in ("/Basvurularim", "/IptalEdilenBasvurularim", "/Sinavlarim") and logged_in:
            menu = ("<nav><a href='Basvurularim'>Başvurularım</a><a href='IptalEdilenBasvurularim'>İptal Edilen Başvurularım</a>"
                    "<a href='Sinavlarim'>Sınavlarım</a><a href='/Logout'>Çıkış</a></nav>")
            if path == "/Basvurularim":
                # Gerçek sitede modal işlem geçmişi tablosu ve kart bazlı başvurular bir arada olabilir
                cards = """
                <div class='card'>
                  <div class='card-body'>
                    <h5>TÜRKİYE ŞEKER FABRİKALARI A.Ş. / PERSONEL DAİRESİ</h5>
                    <div>SÖZLEŞMELİ MÜHENDİS ALIM İLANI</div>
                    <div>BİLGİSAYAR MÜHENDİSİ</div>
                    <div>Başvuru Tarihi: 20.11.2026</div>
                    <span class='badge'>Başvuru Bekliyor</span>
                    <div>Değerleme Sonuçları: Sıralamaya Giremedi</div>
                  </div>
                </div>
                <div class='modal'><table><thead><tr><th>Durum</th><th>İşlemi Gerçekleştiren Birim</th><th>İşlemi Onaylayan Birim</th><th>İşlemin Onaylandığı Tarih/Saat</th><th>Açıklama</th></tr></thead><tbody></tbody></table></div>
                """
                return self._send(_page(menu + cards))
            if path == "/IptalEdilenBasvurularim":
                return self._send(_page(menu + "<table><thead><tr><th>Kurum Bilgisi</th><th>Durum</th><th>Değerleme Sonuçları</th><th></th></tr></thead><tbody><tr><td colspan='4'>Kayıt bulunamadı</td></tr></tbody></table>"))
            if path == "/Sinavlarim":
                exams_html = """
                <div class='card'>
                  <div class='card-header'>AFAD / BAŞKANLIK – Denetçi Yardımcısı Sınavı – Uzman</div>
                  <div class='card-body'>
                    <table>
                      <thead><tr><th>Aşama Adı</th><th>Tarih/Saat</th><th>Puan</th><th>Sınav/Mülakat Yeri</th><th></th></tr></thead>
                      <tbody><tr><td>Sözlü Sınav</td><td>15.12.2026 09:30</td><td>85</td><td>Ankara</td><td><button>Detay</button></td></tr></tbody>
                    </table>
                  </div>
                </div>
                """
                return self._send(_page(menu + exams_html))
        return super().do_GET()


def test_cards_modal_and_exam_stage_tables_are_parsed(site):
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            playwright.chromium.launch(headless=True).close()
    except Exception as error:
        pytest.skip(f"Chromium çalıştırılamadı: {error}")

    server = ThreadingHTTPServer(("127.0.0.1", 0), _CardAndModalSite)
    _CardAndModalSite.port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{_CardAndModalSite.port}/isealim"
        outcome = kk_account.read_account(login_wait=30, start_url=url, site_host="127.0.0.1", headless=True, on_tick=_user)
        assert {k: v["status"] for k, v in outcome["sections"].items()} == {"applications": "ok", "cancelled": "empty", "exams": "ok"}
        app_rec = next(r for r in outcome["records"] if r["section"] == "applications")
        assert app_rec["organization"] == "TÜRKİYE ŞEKER FABRİKALARI A.Ş."
        assert app_rec["status"] == "Başvuru Bekliyor"
        assert app_rec["applied_date"].isoformat() == "2026-11-20"
        exam_rec = next(r for r in outcome["records"] if r["section"] == "exams")
        assert exam_rec["organization"] == "AFAD"
        assert exam_rec["exam_date"].isoformat() == "2026-12-15"
        assert exam_rec["exam_time"] == "09:30"
        assert exam_rec["exam_place"] == "Ankara"
    finally:
        server.shutdown()

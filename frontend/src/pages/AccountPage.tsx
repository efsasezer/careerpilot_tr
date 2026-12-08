import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { ClipboardPaste, ExternalLink, MonitorUp } from "lucide-react";
import { AccountApplications } from "../components/shared/AccountApplications";
import { PageHeader } from "../components/shared/PageHeader";
import { EmptyState, QueryState } from "../components/shared/QueryState";
import { useAccount, useAccountImport, useAccountPaste } from "../services/api/hooks";
import { formatTimestamp } from "../utils/format";

const SECTION_LABEL: Record<string, string> = { applications: "Başvurularım", cancelled: "İptal Edilen Başvurularım", exams: "Sınavlarım" };
const SECTION_STATUS: Record<string, string> = { ok: "Okundu", empty: "Kayıt yok", not_found: "Menüde bulunamadı", unreadable: "Okunamadı", error: "Hata" };
type Section = "applications" | "cancelled" | "exams";

export default function AccountPage() {
  const query = useAccount();
  const start = useAccountImport();
  const paste = useAccountPaste();
  const queryClient = useQueryClient();
  const [section, setSection] = useState<Section>("applications");
  const [text, setText] = useState("");
  const [pasteMessage, setPasteMessage] = useState("");

  // Aktarım bittiğinde uyarıları, ilan listesini ve takvimi yenile.
  const running = query.data?.running ?? false;
  const wasRunning = useRef(false);
  useEffect(() => {
    if (wasRunning.current && !running) {
      for (const key of ["alerts", "matches", "calendar", "job:"]) {
        void queryClient.invalidateQueries({ predicate: (item) => String(item.queryKey[0]).startsWith(key) });
      }
    }
    wasRunning.current = running;
  }, [running, queryClient]);

  return (
    <QueryState isLoading={query.isLoading} error={query.error}>
      {query.data && (() => {
        const data = query.data;
        const attempt = data.last_attempt;
        const failed = attempt?.error ? attempt : null;
        return (
          <>
            <PageHeader
              title="Kariyer Kapısı hesabım"
              description="Başvurularım, İptal Edilen Başvurularım ve Sınavlarım bölümlerini kendi oturumunla aktarır."
              action={<button className="button button-primary" disabled={!data.can_import_here || data.running || start.isPending} onClick={() => start.mutate()}>
                <MonitorUp size={16} /> {data.running ? "Aktarım sürüyor…" : "Tarayıcıyı aç ve aktar"}
              </button>}
            />
            {data.running && <p className="notice notice-info" role="status"><strong>Şu an:</strong> {data.message}</p>}
            {!data.running && failed && (
              <div className="notice notice-bad" role="alert">
                <div>
                  <strong>{failed.phase === "read" ? "Giriş yapıldı ama bölümler okunamadı" : failed.phase === "start" ? "Tarayıcı açılamadı" : "Giriş tamamlanmadı"}</strong>
                  <p>{failed.error} (Son deneme: {formatTimestamp(failed.at)})</p>
                  {failed.path && failed.path.length > 0 && <p className="muted">Pencerenin uğradığı adresler: {failed.path.join(" → ")}</p>}
                  {failed.menu && failed.menu.length > 0 && <p className="muted">Sayfada görülen bağlantılar: {failed.menu.slice(0, 25).join(" · ")}</p>}
                  <p>Tarayıcı aktarımı çalışmazsa aşağıdaki “Yapıştırarak aktar” bölümünü kullanabilirsin.</p>
                </div>
              </div>
            )}
            {!data.running && data.stale && data.last_success && (
              <p className="notice notice-warn">
                Son aktarımdan beri {data.days_since_import} gün geçti; aşağıdaki durumlar güncel olmayabilir. Güncellemek için yeniden aktar.
              </p>
            )}
            {!data.verified && (
              <p className="notice notice-warn">
                Tarayıcıyla aktarım henüz gerçek bir hesapla baştan sona doğrulanmadı: hesap sayfaları yalnızca e-Devlet girişinden sonra görülebiliyor.
                Sayfa yapısı beklenenden farklı çıkarsa burada nedeniyle birlikte “okunamadı” yazar; hiçbir kayıt uydurulmaz.
              </p>
            )}
            {!data.can_import_here && <p className="notice notice-info">{data.cannot_import_reason}</p>}
            {start.error && <p className="field-error" role="alert">{start.error.message}</p>}

            {data.items.length
              ? <AccountApplications title="Aktarılan kayıtlar" />
              : <EmptyState title="Henüz aktarılmış kayıt yok">Aktarım yapılana kadar başvuruların ve sınav bilgilerin burada görünmez. Bu, başvurun olmadığı anlamına gelmez.</EmptyState>}

            <details className="panel account-guide">
              <summary><span>Aktarım ve gizlilik</span><small>Giriş, güvenlik ve son aktarım bilgileri</small></summary>
              <div className="account-guide-body">
                <ul className="plain-list">
                  <li>Bu bilgisayarda bir tarayıcı penceresi açılır; “e-Devlet ile Giriş”e tıklayıp girişini <strong>sen</strong> yaparsın. Şifren uygulamaya ulaşmaz ve hiçbir yere kaydedilmez.</li>
                  <li>Pencere, girişini tamamlaman için <strong>{data.login_wait_minutes} dakika</strong> bekler ve kendiliğinden kapanmaz; ne beklediği bu sayfada yazar.</li>
                  <li>Giriş algılanınca üç bölüm okunur, pencere kapanır ve oturum biter. Güvenlik doğrulamaları atlanmaz.</li>
                  <li>e-Devlet oturumu kısa sürdüğü için aktarım kendiliğinden yinelenemez; güncellemek için düğmeye yeniden basman gerekir.</li>
                  <li>Aynı kayıt ikinci kez eklenmez; durum ya da sonuç değişmişse “eski → yeni” olarak gösterilir. Elle verdiğin kararlar ve notlar değişmez.</li>
                </ul>
                <dl className="fact-list">
                  <div><dt>Son başarılı aktarım</dt><dd>{formatTimestamp(data.last_success, "Henüz yapılmadı")}</dd></div>
                  {attempt && <div><dt>Son deneme</dt><dd>{formatTimestamp(attempt.at)} · {attempt.source === "paste" ? "yapıştırarak" : "tarayıcıyla"}{attempt.stored ? ` · ${attempt.stored.new} yeni, ${attempt.stored.updated} güncellendi, ${attempt.stored.changed} durumu değişti` : ""}</dd></div>}
                  {attempt && Object.entries(attempt.sections).map(([name, info]) => (
                    <div key={name}><dt>{SECTION_LABEL[name] ?? name}</dt>
                      <dd>{SECTION_STATUS[info.status] ?? info.status}{info.count ? ` (${info.count})` : ""}{info.detail ? ` · ${info.detail}` : ""}</dd></div>
                  ))}
                </dl>
                <a className="text-link" href="https://kariyerkapisi.gov.tr/isealim" target="_blank" rel="noreferrer">Kariyer Kapısı'nı kendin aç <ExternalLink size={13} /></a>
              </div>
            </details>

            <details className="panel account-guide">
              <summary><span><ClipboardPaste size={17} aria-hidden /> Yapıştırarak aktar</span><small>Tarayıcı aktarımı çalışmazsa elle aktar</small></summary>
              <div className="account-guide-body">
                <p className="hint">
                  Kariyer Kapısı'nda ilgili bölümü aç, tablodaki satırları seçip kopyala ve buraya yapıştır.
                  Her satır bir kayıt; sütunlar sekme ya da “ | ” ile ayrılır: <code>Kurum / Birim – İlan – Pozisyon | Durum | Değerlendirme Sonuçları</code>
                </p>
                <div className="form-grid">
                  <label className="field">
                    <span>Bölüm</span>
                    <select value={section} onChange={(event) => setSection(event.target.value as Section)}>
                      <option value="applications">Başvurularım</option><option value="cancelled">İptal Edilen Başvurularım</option><option value="exams">Sınavlarım</option>
                    </select>
                  </label>
                  <label className="field field-wide">
                    <span>Tablo satırları</span>
                    <textarea rows={5} value={text} onChange={(event) => setText(event.target.value)}
                      placeholder="Kurum / İlan / Pozisyon | Başvuru durumu | Değerlendirme sonucu" />
                  </label>
                </div>
                <button className="button" disabled={paste.isPending || text.trim().length < 3}
                  onClick={() => { setPasteMessage(""); paste.mutate({ section, text }, { onSuccess: () => { setText(""); setPasteMessage("Aktarıldı. Kayıtlar aşağıda."); } }); }}>
                  {paste.isPending ? "Aktarılıyor…" : "Yapıştırılanı aktar"}
                </button>
                {paste.error && <p className="field-error" role="alert">{paste.error.message}</p>}
                {pasteMessage && <p className="hint" role="status">{pasteMessage}</p>}
              </div>
            </details>
          </>
        );
      })()}
    </QueryState>
  );
}

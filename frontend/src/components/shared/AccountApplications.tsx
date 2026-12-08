import { CalendarDays, Clock3, ExternalLink, History, Landmark } from "lucide-react";
import { Link } from "react-router-dom";
import { useOpenJob } from "../jobs/JobCard";
import { useAccount, useAcknowledgeAccount } from "../../services/api/hooks";
import type { AccountRecord } from "../../types/api";
import { formatDate, formatTimestamp } from "../../utils/format";

const MATCH_LABEL: Record<string, string> = {
  matched: "İlanı aç", confirmed: "İlanı aç", needs_review: "Eşleşmeyi doğrula", unmatched: "İlan havuzunda yok",
};
const SECTION_LABEL: Record<AccountRecord["section"], string> = {
  applications: "Başvurularım", cancelled: "İptal edilen başvurular", exams: "Sınavlarım",
};
type Tone = "positive" | "negative" | "pending" | "neutral";

function recordTone(item: AccountRecord): Tone {
  if (item.section === "cancelled") return "negative";
  const text = `${item.status} ${item.result}`.toLocaleLowerCase("tr-TR");
  if (["kazanamadı", "giremedi", "başarısız", "reddedildi", "yerleşemedi", "elenmiştir", "olumsuz", "iptal edildi"].some((word) => text.includes(word))) {
    return "negative";
  }
  if (["kazandı", "başarılı", "yerleşti", "hak kazandı", "kabul edildi"].some((word) => text.includes(word))) {
    return "positive";
  }
  if (["bekliyor", "incelen", "değerlendir", "başvuru tamamlandı"].some((word) => text.includes(word))) {
    return "pending";
  }
  return "neutral";
}

const TONE_LABEL: Record<Tone, string> = {
  positive: "Olumlu", negative: "Olumsuz", pending: "Süreçte", neutral: "Durum bildirimi",
};

/** Kariyer Kapısı kayıtlarını ilanla eşleşmese bile durum ve sonuçlarıyla gösterir. */
export function AccountApplications({ sections, title, compact = false }: { sections?: AccountRecord["section"][]; title?: string; compact?: boolean }) {
  const query = useAccount();
  const open = useOpenJob();
  const acknowledge = useAcknowledgeAccount();
  const data = query.data;
  if (!data) return null;
  const items = data.items.filter((item) => !sections || sections.includes(item.section));
  if (!items.length && compact) {
    return (
      <p className="notice notice-info">
        Kariyer Kapısı hesabından aktarılmış başvuru yok. Başvurularını görmek için{" "}
        <Link to="/kariyer-kapisi">hesabını aktar</Link>.
      </p>
    );
  }
  if (!items.length) return null;

  const sectionCounts = (["applications", "cancelled", "exams"] as const)
    .filter((section) => !sections || sections.includes(section))
    .map((section) => ({ section, count: items.filter((item) => item.section === section).length }));
  const unseenCount = items.filter((item) => item.unseen).length;

  return (
    <section className={`panel account-applications ${compact ? "account-applications-compact" : ""}`}>
      <div className="account-applications-head">
        <div>
          {title && <h2>{title}</h2>}
          <p className={`account-import-age ${data.stale ? "hint-warn" : ""}`}>
            Son aktarım: {formatTimestamp(data.last_success, "henüz yapılmadı")}
            {data.stale ? " · Bilgiler güncel olmayabilir." : ""}
            {" "}<Link to="/kariyer-kapisi">Yeniden aktar</Link>
          </p>
        </div>
        <span className="account-total"><strong>{items.length}</strong><span>kayıt</span></span>
      </div>

      <div className="account-summary-grid" aria-label="Aktarılan kayıt özeti">
        {sectionCounts.map(({ section, count }) => (
          <div className="account-summary-item" key={section}>
            <strong>{count}</strong><span>{SECTION_LABEL[section]}</span>
          </div>
        ))}
        <div className={`account-summary-item ${unseenCount ? "account-summary-unseen" : ""}`}>
          <strong>{unseenCount}</strong><span>Yeni / değişen</span>
        </div>
      </div>

      <div className="account-record-list">
        {items.map((item) => {
          const tone = recordTone(item);
          const jobId = item.job_id;
          return (
            <article className={`account-record account-record-${tone} ${item.unseen ? "account-record-unseen" : ""}`} key={item.id}>
              <div className="account-record-heading">
                <div className="account-record-identity">
                  <span className="account-record-section">{item.section_label || SECTION_LABEL[item.section]}</span>
                  <h3>{item.organization || "Kurum bilgisi yok"}</h3>
                  {item.unit && <span className="account-record-unit">{item.unit}</span>}
                </div>
                <div className="account-record-badges">
                  {item.unseen && <span className="chip chip-warn">{item.is_new ? "Yeni aktarıldı" : "Durum değişti"}</span>}
                  <span className={`chip account-tone-${tone}`}>{TONE_LABEL[tone]}</span>
                </div>
              </div>

              <div className="account-record-title">
                <strong>{item.title || "İlan başlığı yok"}</strong>
                {item.position && <span>{item.position}</span>}
              </div>

              <div className="account-record-facts">
                <div className="account-record-fact">
                  <span>Başvuru durumu</span>
                  <strong>{item.status || "Durum bilgisi yok"}</strong>
                  {item.status_detail && <small>{item.status_detail}</small>}
                  {item.previous_status && item.previous_status !== item.status && (
                    <small className="account-record-previous">Önceki durum: {item.previous_status}</small>
                  )}
                </div>
                <div className="account-record-fact account-record-result">
                  <span>Değerlendirme / sonuç</span>
                  <strong>{item.result || "Henüz sonuç kaydı yok"}</strong>
                  {item.previous_result && item.previous_result !== item.result && (
                    <small className="account-record-previous">Önceki sonuç: {item.previous_result}</small>
                  )}
                </div>
              </div>

              {(item.applied_date || item.exam_date || item.exam_place || item.changed_at) && (
                <div className="account-record-meta">
                  {item.applied_date && <span><CalendarDays size={14} aria-hidden /> Başvuru: {formatDate(item.applied_date)}</span>}
                  {item.exam_date && <span><Clock3 size={14} aria-hidden /> Sınav: {formatDate(item.exam_date)}{item.exam_time ? ` · ${item.exam_time}` : ""}</span>}
                  {item.exam_place && <span><Landmark size={14} aria-hidden /> {item.exam_place}</span>}
                  {item.changed_at && <span><History size={14} aria-hidden /> Son durum aktarımı: {formatTimestamp(item.changed_at)}</span>}
                </div>
              )}

              <div className="account-record-footer">
                {jobId !== null ? (
                  <button className="button button-small" onClick={() => open(jobId)}>
                    {MATCH_LABEL[item.match_status] ?? "İlanı aç"} <ExternalLink size={14} aria-hidden />
                  </button>
                ) : (
                  <span className="account-record-unmatched">{MATCH_LABEL[item.match_status] ?? MATCH_LABEL.unmatched}</span>
                )}
                {item.unseen && (
                  <button className="text-button" disabled={acknowledge.isPending} onClick={() => acknowledge.mutate(item.id)}>
                    Gördüm
                  </button>
                )}
              </div>
            </article>
          );
        })}
      </div>
    </section>
  );
}

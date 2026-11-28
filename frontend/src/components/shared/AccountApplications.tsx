import { Link } from "react-router-dom";
import { useOpenJob } from "../jobs/JobCard";
import { useAccount, useAcknowledgeAccount } from "../../services/api/hooks";
import type { AccountRecord } from "../../types/api";
import { formatDate, formatTimestamp } from "../../utils/format";

const MATCH_LABEL: Record<string, string> = {
  matched: "İlanı aç", confirmed: "İlanı aç", needs_review: "Olası ilan (doğrula)", unmatched: "İlan havuzunda yok",
};

/** Kariyer Kapısı hesabından aktarılan kayıtlar. İlan havuzunda karşılığı olmayanlar da burada görünür. */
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
        Kariyer Kapısı hesabından aktarılmış başvuru yok. Kariyer Kapısı'ndan yaptığın başvurular burada ancak aktarımdan sonra görünür:{" "}
        <Link to="/kariyer-kapisi">Kariyer Kapısı hesabım</Link>.
      </p>
    );
  }
  if (!items.length) return null;
  const age = data.days_since_import;

  return (
    <section className="panel account-applications">
      {title && <h2>{title}</h2>}
      <p className={`hint ${data.stale ? "hint-warn" : ""}`}>
        Son aktarım: {formatTimestamp(data.last_success, "henüz yapılmadı")}
        {age !== null && age > 0 ? ` (${age} gün önce)` : ""}.
        {data.stale ? " Güncel değil: durumlar o günden kalma olabilir. " : " "}
        <Link to="/kariyer-kapisi">Yeniden aktar</Link>
      </p>
      <div className="table-wrap">
        <table className="data-table">
          <thead><tr>{!sections || sections.length > 1 ? <th>Bölüm</th> : null}<th>Kurum</th><th>İlan / pozisyon</th><th>Durum</th><th>Değerlendirme sonucu</th><th>Sınav</th><th>İlan</th></tr></thead>
          <tbody>
            {items.map((item) => (
              <tr key={item.id} className={item.unseen ? "row-unseen" : ""}>
                {!sections || sections.length > 1 ? <td>{item.section_label}</td> : null}
                <td><strong>{item.organization}</strong>{item.unit ? <><br /><span className="muted">{item.unit}</span></> : null}</td>
                <td>{item.title}{item.position ? <><br /><strong>{item.position}</strong></> : null}</td>
                <td>
                  {item.unseen && <span className="chip chip-accent">{item.is_new ? "Yeni" : "Değişti"}</span>}{" "}
                  <strong>{item.status || "—"}</strong>
                  {item.previous_status && item.previous_status !== item.status ? <><br /><span className="muted">Önceki: {item.previous_status}</span></> : null}
                  {item.status_detail ? <><br /><span className="muted">{item.status_detail}</span></> : null}
                  {item.changed_at ? <><br /><span className="muted">Fark edildi: {formatTimestamp(item.changed_at)}</span></> : null}
                  {item.unseen && <><br /><button className="text-button" disabled={acknowledge.isPending} onClick={() => acknowledge.mutate(item.id)}>Gördüm</button></>}
                </td>
                <td>{item.result || "—"}{item.previous_result && item.previous_result !== item.result ? <><br /><span className="muted">Önceki: {item.previous_result}</span></> : null}</td>
                <td>{item.exam_date ? `${formatDate(item.exam_date)} ${item.exam_time}` : "—"}{item.exam_place ? <><br />{item.exam_place}</> : null}</td>
                <td>{item.job_id ? <button className="text-button" onClick={() => open(item.job_id as number)}>{MATCH_LABEL[item.match_status]}</button> : MATCH_LABEL[item.match_status]}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

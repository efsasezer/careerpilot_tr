import { BellRing, CalendarClock, ExternalLink, FileSearch, RefreshCw, Trophy } from "lucide-react";
import { Link } from "react-router-dom";
import { useOpenJob } from "../jobs/JobCard";
import { useAcknowledgeAccount, useAlerts, useResultSeen } from "../../services/api/hooks";
import type { Alert } from "../../types/api";

const ICON: Record<Alert["kind"], typeof BellRing> = {
  account_change: BellRing, result_today: Trophy, result_found: FileSearch, exam_soon: CalendarClock,
  result_overdue: FileSearch, opening_today: CalendarClock, import_stale: RefreshCw,
};

/** Uygulama açıldığında en üstte: başvurduğum ilanların sonuç, sınav ve durum değişikliği uyarıları. */
export function AlertsPanel() {
  const query = useAlerts();
  const open = useOpenJob();
  const acknowledge = useAcknowledgeAccount();
  const seen = useResultSeen();
  const alerts = query.data?.alerts ?? [];
  if (!alerts.length) return null;
  const changes = alerts.filter((alert) => alert.kind === "account_change").length;

  return (
    <section className="alerts" aria-label="Önemli uyarılar">
      <div className="section-head">
        <h2>Bakman gerekenler ({alerts.length})</h2>
        {changes > 1 && <button className="text-button" disabled={acknowledge.isPending} onClick={() => acknowledge.mutate(null)}>Durum değişikliklerinin hepsini gördüm</button>}
      </div>
      <ul className="alert-list">
        {alerts.map((alert) => {
          const Icon = ICON[alert.kind];
          return (
            <li key={alert.key} className={`alert alert-${alert.severity}`}>
              <Icon size={18} aria-hidden />
              <div className="alert-body">
                <strong>{alert.title}</strong>
                <p>{alert.detail}</p>
              </div>
              <div className="alert-actions">
                {alert.job_id !== null && <button className="button button-small" onClick={() => open(alert.job_id as number)}>İlanı aç</button>}
                {alert.url && <a className="button button-small" href={alert.url} target="_blank" rel="noreferrer">Kaynağa git <ExternalLink size={13} /></a>}
                {alert.kind === "account_change" && alert.job_id === null && <Link className="button button-small" to="/kariyer-kapisi">Kaydı gör</Link>}
                {alert.action === "import" && <Link className="button button-small button-primary" to="/kariyer-kapisi">Aktarım sayfası</Link>}
                {alert.action === "acknowledge" && alert.record_id !== null && (
                  <button className="button button-small" disabled={acknowledge.isPending} onClick={() => acknowledge.mutate(alert.record_id)}>Gördüm</button>
                )}
                {alert.action === "result_seen" && alert.job_id !== null && (
                  <button className="button button-small" disabled={seen.isPending} onClick={() => seen.mutate(alert.job_id as number)}>Sonuca baktım</button>
                )}
              </div>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

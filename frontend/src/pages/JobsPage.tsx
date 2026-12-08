import { useMemo, useState } from "react";
import { Search, Undo2, X } from "lucide-react";
import { useSearchParams } from "react-router-dom";
import { JobCard } from "../components/jobs/JobCard";
import { AccountApplications } from "../components/shared/AccountApplications";
import { PageHeader } from "../components/shared/PageHeader";
import { EmptyState, QueryState } from "../components/shared/QueryState";
import { useClearVerification, useMatches } from "../services/api/hooks";
import type { Decision, MatchCategory, MatchedPosition } from "../types/api";
import { CATEGORY_LABEL, groupByJob, sortGroups, type JobGroup, DECISION_CATEGORY, DECISION_LABEL } from "../utils/format";

const CATEGORIES: MatchCategory[] = ["UYGUN", "POTANSİYEL OLARAK UYGUN", "DEĞERLENDİRİLEMEDİ", "UYGUN DEĞİL"];
const PAGE_SIZE = 30;
type Mode = "all" | "tracked" | "saved" | "applied" | "hidden" | "unreadable";

const MODES: Record<Mode, { title: string; description: string; empty: string; keep: (job: MatchedPosition) => boolean }> = {
  all: {
    title: "İlanlar", description: "Bütün kaynaklardaki kamu ilanları, profilinize göre sınıflandırılmış halde.",
    empty: "Bu filtrelerle ilan bulunamadı", keep: (job) => !job.hidden,
  },
  tracked: {
    title: "Takip listem", description: "Kaydettiğiniz ve başvurduğunuz bütün ilanlar.",
    empty: "Henüz takip ettiğiniz ilan yok", keep: (job) => job.saved || job.applied,
  },
  saved: {
    title: "Kaydettiklerim", description: "Daha sonra bakmak için kaydettiğiniz ilanlar. Son başvurusu yaklaşınca bildirim alırsınız.",
    empty: "Kaydettiğiniz ilan yok", keep: (job) => job.saved,
  },
  applied: {
    title: "Başvurduklarım", description: "Başvurduğunuz ilanlar ve sonuç durumları. Sınav ve sonuç tarihleri takvimde öne çıkar.",
    empty: "Başvurduğunuz ilan yok", keep: (job) => job.applied,
  },
  unreadable: {
    title: "Okunamayan ilanlar", description: "Metni ya da ekleri otomatik okunamayan ilanlar. Bunlar hiçbir zaman “Uygun” gösterilmez; her birinin nedeni ve elle bakacağınız bağlantı kartta yazar.",
    empty: "Okunamayan ilan yok", keep: (job) => !job.hidden && job.parse_status !== "ok",
  },
  hidden: {
    title: "İlgilenmediklerim", description: "“İlgilenmiyorum” dediğiniz ilanlar. Genel listede görünmezler; buradan geri alabilirsiniz.",
    empty: "İlgilenmiyorum dediğiniz ilan yok", keep: (job) => job.hidden,
  },
};

export default function JobsPage({ mode = "all" }: { mode?: Mode }) {
  const query = useMatches();
  const clearVerification = useClearVerification();
  const [params, setParams] = useSearchParams();
  const tracked = mode !== "all";
  const requested = params.get("durum") as MatchCategory | null;
  const category: MatchCategory | "all" = tracked ? "all" : requested && CATEGORIES.includes(requested) ? requested : "UYGUN";
  const [search, setSearch] = useState("");
  const [source, setSource] = useState("");
  const [status, setStatus] = useState(tracked ? "all" : "active");
  const [onlyPreferred, setOnlyPreferred] = useState(false);
  const [hideAcademic, setHideAcademic] = useState(false);
  const [onlyUnread, setOnlyUnread] = useState(false);
  const [hideApplied, setHideApplied] = useState(false);
  const [onlyUnreadable, setOnlyUnreadable] = useState(false);
  const [order, setOrder] = useState<"relevance" | "deadline" | "newest">("deadline");
  const [limit, setLimit] = useState(PAGE_SIZE);
  const [lastDecision, setLastDecision] = useState<{ jobId: number; title: string; decision: Decision } | null>(null);
  const info = MODES[mode];

  const all = query.data?.jobs ?? [];
  const sources = useMemo(() => [...new Set(all.map((job) => job.source_name))].sort(), [all]);
  const hasPreference = all.some((job) => job.out_of_preference);
  // Okunamayan ilan sayısı: uygunluk kararından bağımsız (elle karar verilmiş olsa da sayılır).
  const unreadableCount = useMemo(
    () => new Set(all.filter((job) => info.keep(job) && (job.parse_status === "failed" || job.parse_status === "partial")).map((job) => job.parent_job_id)).size,
    [all, info],
  );

  const { groups, counts, unreadPotential } = useMemo(() => {
    const term = search.trim().toLocaleLowerCase("tr-TR");
    const visible = all.filter((job) => {
      if (!info.keep(job)) return false;
      if (status === "active" && job.is_expired) return false;
      if (status === "open" && job.application_status !== "Başvuru Açık") return false;
      if (status === "upcoming" && job.application_status !== "Başvuru Başlamadı") return false;
      if (source && job.source_name !== source) return false;
      if (onlyPreferred && job.out_of_preference) return false;
      if (hideAcademic && job.match.kind === "academic") return false;
      if (hideApplied && job.applied) return false;
      if (onlyUnread && job.viewed) return false;
      if (onlyUnreadable && (job.parse_status === "ok" || job.parse_status === "ocr")) return false;
      if (term && !`${job.organization} ${job.title} ${job.position} ${job.city ?? ""} ${job.education_requirement}`.toLocaleLowerCase("tr-TR").includes(term)) return false;
      return true;
    });
    const grouped = groupByJob(visible);
    const counts = Object.fromEntries(CATEGORIES.map((key) => [key, grouped.filter((group) => group.category === key).length])) as Record<MatchCategory, number>;
    const unreadPotential = grouped.filter((group) => group.category === "POTANSİYEL OLARAK UYGUN" && !group.positions.some((p) => p.viewed)).length;
    let selected: JobGroup[] = category === "all" ? grouped : grouped.filter((group) => group.category === category);
    return { groups: sortGroups(selected, tracked ? "deadline" : order), counts, unreadPotential };
  }, [all, search, source, status, onlyPreferred, hideAcademic, hideApplied, onlyUnread, onlyUnreadable, order, category, tracked, info]);

  function selectCategory(next: MatchCategory) {
    const updated = new URLSearchParams(params);
    updated.set("durum", next);
    setParams(updated);
    setLimit(PAGE_SIZE);
  }

  return (
    <QueryState isLoading={query.isLoading} error={query.error}>
      <PageHeader title={info.title} description={info.description} />
      {mode === "applied" && <AccountApplications sections={["applications", "cancelled"]} title="Kariyer Kapısı hesabından aktarılan başvurular" compact />}

      {!tracked && (
        <div className="tabs" role="tablist" aria-label="Uygunluk durumu">
          {CATEGORIES.map((key) => (
            <button key={key} role="tab" aria-selected={category === key} className={category === key ? "tab tab-active" : "tab"} onClick={() => selectCategory(key)}>
              {CATEGORY_LABEL[key]} <span>{counts[key]}</span>
            </button>
          ))}
        </div>
      )}

      {category === "POTANSİYEL OLARAK UYGUN" && (
        <div className="review-hint review-hint-row">
          <span>
            İçine girdikleriniz <strong>İncelendi</strong> olarak işaretlenir.{" "}
            {unreadPotential > 0 ? <>Henüz bakılmamış <strong>{unreadPotential}</strong> ilan var.</> : "Bu listedeki tüm ilanlara baktınız."}
          </span>
          {unreadPotential > 0 && (
            <button type="button" className={`button button-small ${onlyUnread ? "button-active" : ""}`} onClick={() => { setOnlyUnread(!onlyUnread); setLimit(PAGE_SIZE); }}>
              {onlyUnread ? "Tümünü göster" : `Sadece bakılmadıklar (${unreadPotential})`}
            </button>
          )}
        </div>
      )}

      {lastDecision && (
        <div className="notice notice-info undo-banner" role="status">
          <div>
            <strong>“{lastDecision.title}”</strong> → {DECISION_LABEL[lastDecision.decision]} olarak işaretlendi.
          </div>
          <div className="undo-banner-actions">
            <button
              type="button"
              className="button button-small"
              disabled={clearVerification.isPending}
              onClick={() => {
                clearVerification.mutate(
                  { jobId: lastDecision.jobId },
                  { onSuccess: () => setLastDecision(null) },
                );
              }}
            >
              <Undo2 size={14} /> Geri al
            </button>
            <button
              type="button"
              className="button button-small"
              onClick={() => {
                selectCategory(DECISION_CATEGORY[lastDecision.decision]);
                setLastDecision(null);
              }}
            >
              {CATEGORY_LABEL[DECISION_CATEGORY[lastDecision.decision]]} sekmesine git
            </button>
            <button type="button" className="icon-button" aria-label="Bildirimi kapat" onClick={() => setLastDecision(null)}>
              <X size={15} />
            </button>
          </div>
          {clearVerification.error && <p className="field-error" role="alert">{clearVerification.error.message}</p>}
        </div>
      )}

      <div className="filter-bar">
        <label className="search-field">
          <Search size={17} aria-hidden />
          <span className="sr-only">İlanlarda ara</span>
          <input value={search} onChange={(event) => { setSearch(event.target.value); setLimit(PAGE_SIZE); }} placeholder="Kurum, pozisyon, şehir veya bölüm ara" />
          {search && <button type="button" className="icon-button" onClick={() => setSearch("")} aria-label="Aramayı temizle"><X size={16} /></button>}
        </label>
        <label className="select-field">
          <span>Başvuru</span>
          <select value={status} onChange={(event) => setStatus(event.target.value)}>
            <option value="active">Açık ve açılacak</option>
            <option value="open">Yalnızca açık</option>
            <option value="upcoming">Henüz açılmadı</option>
            <option value="all">Tümü (süresi dolanlar dahil)</option>
          </select>
        </label>
        <label className="select-field">
          <span>Kaynak</span>
          <select value={source} onChange={(event) => setSource(event.target.value)}>
            <option value="">Tüm kaynaklar</option>
            {sources.map((name) => <option key={name}>{name}</option>)}
          </select>
        </label>
        {!tracked && (
          <label className="select-field">
            <span>Sıralama</span>
            <select value={order} onChange={(event) => setOrder(event.target.value as typeof order)}>
              <option value="deadline">Son başvuru tarihi</option>
              <option value="newest">En yeni ilan</option>
            </select>
          </label>
        )}
        {!tracked && (
          <label className="check-field">
            <input type="checkbox" checked={onlyUnread} onChange={(event) => { setOnlyUnread(event.target.checked); setLimit(PAGE_SIZE); }} />
            Yalnızca bakmadıklarım
          </label>
        )}
        {mode !== "unreadable" && (
          <label className="check-field">
            <input type="checkbox" checked={onlyUnreadable} onChange={(event) => { setOnlyUnreadable(event.target.checked); setLimit(PAGE_SIZE); }} />
            Yalnızca okunamayanlar ({unreadableCount})
          </label>
        )}
        {!tracked && (
          <label className="check-field">
            <input type="checkbox" checked={hideApplied} onChange={(event) => { setHideApplied(event.target.checked); setLimit(PAGE_SIZE); }} />
            Başvurduklarımı gizle
          </label>
        )}
        {!tracked && (
          <label className="check-field">
            <input type="checkbox" checked={hideAcademic} onChange={(event) => setHideAcademic(event.target.checked)} />
            Akademik ilanları gizle
          </label>
        )}
        {hasPreference && (
          <label className="check-field">
            <input type="checkbox" checked={onlyPreferred} onChange={(event) => setOnlyPreferred(event.target.checked)} />
            Tercih dışı olanları gizle
          </label>
        )}
      </div>

      {groups.length ? (
        <>
          <p className="result-count">{groups.length} ilan</p>
          <div className="job-list">{groups.slice(0, limit).map((group) => (
            <JobCard key={group.jobId} group={group}
              onDecision={(decision) => setLastDecision({ jobId: group.jobId, title: group.positions.length > 1 ? group.title : group.primary.position, decision })} />
          ))}</div>
          {groups.length > limit && (
            <button className="button load-more" onClick={() => setLimit(limit + PAGE_SIZE)}>Daha fazla göster ({groups.length - limit})</button>
          )}
        </>
      ) : (
        <EmptyState title={info.empty}>
          {tracked ? "Bir ilanı açıp “Kaydet” veya “Başvurdum” dediğinizde burada görünür." : "Aramayı veya filtreleri değiştirip yeniden deneyin."}
        </EmptyState>
      )}

      {!tracked && (query.data?.education_opportunities.length ?? 0) > 0 && (
        <section className="panel opportunities">
          <h2>Eğitim ve burs duyuruları</h2>
          <ul className="link-list">
            {query.data!.education_opportunities.map((item) => (
              <li key={item.id}>
                {item.source_url ? <a href={item.source_url} target="_blank" rel="noreferrer">{item.title}</a> : item.title}
                <span>{item.organization} · {item.application_status}</span>
              </li>
            ))}
          </ul>
        </section>
      )}
    </QueryState>
  );
}

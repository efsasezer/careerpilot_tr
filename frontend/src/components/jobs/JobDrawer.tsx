import { useEffect, useRef, useState } from "react";
import { Bell, BellOff, Bookmark, CalendarPlus, CheckCheck, ExternalLink, Eye, EyeOff, FileText, Trash2, X } from "lucide-react";
import { useSearchParams } from "react-router-dom";
import { CategoryBadge, DataStatusChip, DeadlineChip, STATUS_LABEL, StatusDot } from "../shared/Badges";
import { QueryState } from "../shared/QueryState";
import { VerifyButtons } from "./VerifyButtons";
import { getApiUrl } from "../../services/api/client";
import {
  useAcknowledgeUpdate, useAddEvent, useDeleteEvent, useJobDetail, useRetryReading, useSetTracking, useSetVerification, useVerifyEvent,
  useCheckJobResults, useDecideResult, useSetResultSource,
} from "../../services/api/hooks";
import type { JobDetail, MatchedPosition, Tracking } from "../../types/api";
import { CATEGORY_LABEL, TRACKING_LABEL, formatDate, formatTimestamp, DECISION_LABEL } from "../../utils/format";

interface Flags { saved: boolean; applied: boolean; hidden: boolean; viewed: boolean; stage: "" | "awaiting" | "won" | "lost" }

const ORDER = { UYGUN: 0, "POTANSİYEL OLARAK UYGUN": 1, "DEĞERLENDİRİLEMEDİ": 2, "UYGUN DEĞİL": 3 } as const;
const APPLIED_FLOW: Tracking[] = ["applied", "awaiting", "won", "lost"];

export function JobDrawer() {
  const [params, setParams] = useSearchParams();
  const raw = params.get("ilan");
  const jobId = raw && /^\d+$/.test(raw) ? Number(raw) : null;
  const detail = useJobDetail(jobId);

  function close() {
    const next = new URLSearchParams(params);
    next.delete("ilan");
    setParams(next);
  }

  useEffect(() => {
    if (jobId === null) return;
    const onKey = (event: KeyboardEvent) => event.key === "Escape" && close();
    document.addEventListener("keydown", onKey);
    document.body.style.overflow = "hidden";
    return () => {
      document.removeEventListener("keydown", onKey);
      document.body.style.overflow = "";
    };
  });

  if (jobId === null) return null;
  return (
    <div className="drawer-backdrop" onClick={close} role="presentation">
      <aside className="drawer" role="dialog" aria-modal="true" aria-label="İlan ayrıntısı" onClick={(event) => event.stopPropagation()}>
        <button className="icon-button drawer-close" onClick={close} aria-label="Kapat"><X size={20} /></button>
        <QueryState isLoading={detail.isLoading} error={detail.error}>
          {detail.data && <DrawerBody key={detail.data.id} job={detail.data} />}
        </QueryState>
      </aside>
    </div>
  );
}

function DrawerBody({ job }: { job: JobDetail }) {
  const tracking = useSetTracking();
  const verify = useSetVerification();
  const acknowledge = useAcknowledgeUpdate();
  const retry = useRetryReading();
  const [notes, setNotes] = useState(job.notes);
  const [verifyNote, setVerifyNote] = useState(job.job_verification?.note ?? "");
  const [pdfUrl, setPdfUrl] = useState<string | null>(null);
  const [pdfError, setPdfError] = useState("");
  const [sourceText, setSourceText] = useState(job.description);
  const [sourceTextError, setSourceTextError] = useState("");
  const [sourceTextLoading, setSourceTextLoading] = useState(false);
  const [sourceTextOpen, setSourceTextOpen] = useState(false);
  const previewRef = useRef<HTMLElement>(null);
  const sourceTextRef = useRef<HTMLDetailsElement>(null);
  const positions = [...job.positions].sort((a, b) => ORDER[a.category] - ORDER[b.category]);
  const [selectedId, setSelectedId] = useState(positions[0].id);
  const selected = positions.find((item) => item.id === selectedId) ?? positions[0];
  const documents = job.document_review?.documents ?? [];
  const application = selected.sources.find((source) => source.application) ?? null;
  // Düğmeler tıklandığı anda yerelde değişir. Yerel değer, sunucu aynı değeri döndürene kadar geçerlidir;
  // böylece yanıt beklenirken yapılan ikinci tıklama eski duruma göre değil, ekranda görünen duruma göre işler.
  const [overrides, setOverrides] = useState<Partial<Flags>>({});
  const flags: Flags = {
    saved: overrides.saved ?? job.saved, applied: overrides.applied ?? job.applied,
    hidden: overrides.hidden ?? job.hidden, viewed: overrides.viewed ?? Boolean(job.viewed),
    stage: overrides.stage ?? job.stage,
  };
  useEffect(() => {
    setOverrides((previous) => {
      const server: Flags = { saved: job.saved, applied: job.applied, hidden: job.hidden, viewed: Boolean(job.viewed), stage: job.stage };
      const remaining = Object.fromEntries(Object.entries(previous).filter(([key, value]) => server[key as keyof Flags] !== value));
      return Object.keys(remaining).length === Object.keys(previous).length ? previous : remaining;
    });
  }, [job.saved, job.applied, job.hidden, job.viewed, job.stage]);
  // İstekler sırayla gider: biri sürerken gelen tıklamalar birleştirilir ve yalnızca istenen SON değer gönderilir.
  const wanted = useRef<Partial<Flags>>({});
  const sending = useRef(false);
  async function flush() {
    if (sending.current) return;
    sending.current = true;
    try {
      while (Object.keys(wanted.current).length) {
        const body = wanted.current;
        wanted.current = {};
        try {
          await tracking.mutateAsync({ jobId: job.id, ...body });
        } catch {
          wanted.current = {};
          setOverrides({});  // kaydedilemedi: ekran sunucudaki duruma döner, hata aşağıda gösterilir
        }
      }
    } finally {
      sending.current = false;
    }
  }
  // Aynı anda gelen tıklamalar (ekran yeniden çizilmeden) da en son duruma göre işlesin.
  const latest = useRef(flags);
  latest.current = { ...flags, ...wanted.current };
  function change(next: Partial<Flags>) {
    latest.current = { ...latest.current, ...next };
    setOverrides((previous) => ({ ...previous, ...next }));
    wanted.current = { ...wanted.current, ...next };
    void flush();
  }
  const stale = positions.find((item) => item.verification?.stale)?.verification ?? null;
  const needsManual = selected.data_status === "listing_only" || selected.data_status === "ocr" || selected.parse_status !== "ok";
  const hasResultDate = job.events.some((event) => event.kind === "result");

  useEffect(() => () => { if (pdfUrl) URL.revokeObjectURL(pdfUrl); }, [pdfUrl]);
  const autoViewed = useRef(false);
  useEffect(() => {
    if (!autoViewed.current && !job.viewed) {
      autoViewed.current = true;
      change({ viewed: true });
    }
  }, [job.id]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (pdfUrl || pdfError || sourceTextError) previewRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
  }, [pdfUrl, pdfError, sourceTextError]);
  useEffect(() => {
    if (sourceTextOpen) sourceTextRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
  }, [sourceTextOpen, sourceText]);

  function toggle(flag: "saved" | "applied" | "hidden" | "viewed") {
    const value = !latest.current[flag];
    change({
      [flag]: value,
      // Kaydet ile İlgilenmiyorum aynı anda olmaz (son basılan geçerli); Başvurdum hiçbirini etkilemez.
      ...(flag === "saved" && value ? { hidden: false } : {}),
      ...(flag === "hidden" && value ? { saved: false } : {}),
      ...(flag === "applied" && !value ? { stage: "" as const } : {}),
    });
  }

  function setStage(stage: Flags["stage"]) {
    change({ applied: true, stage });
  }

  async function showPdf() {
    setPdfError("");
    try {
      const response = await fetch(`${getApiUrl()}/jobs/${job.id}/document.pdf`, { credentials: "include" });
      if (!response.ok) throw new Error((await response.json().catch(() => null))?.detail ?? "PDF alınamadı.");
      setPdfUrl(URL.createObjectURL(await response.blob()));
    } catch (error) {
      setPdfError(error instanceof Error ? error.message : "PDF alınamadı.");
    }
  }

  async function showSourceText() {
    setSourceTextError("");
    if (!sourceText) {
      setSourceTextLoading(true);
      try {
        const response = await fetch(`${getApiUrl()}/jobs/${job.id}/source-text`, { credentials: "include" });
        const data = await response.json().catch(() => null);
        if (!response.ok) throw new Error(data?.detail ?? "İlan metni alınamadı.");
        setSourceText(String(data?.text ?? ""));
      } catch (error) {
        setSourceTextError(error instanceof Error ? error.message : "İlan metni alınamadı.");
        return;
      } finally {
        setSourceTextLoading(false);
      }
    }
    setSourceTextOpen(true);
  }

  return (
    <div className="drawer-body">
      <p className="drawer-org">{job.organization}</p>
      <h2>{job.title}</h2>
      <div className="drawer-chips">
        <CategoryBadge category={selected.category} />
        {flags.applied && <span className="chip chip-applied"><CheckCheck size={13} aria-hidden /> {TRACKING_LABEL[flags.stage || "applied"]}</span>}
        {!flags.applied && flags.viewed && <span className="chip chip-viewed"><Eye size={13} aria-hidden /> İncelendi</span>}
        {selected.category === "UYGUN" && selected.out_of_preference && <span className="chip">Tercih dışı</span>}
        <DeadlineChip daysLeft={selected.days_left} status={selected.application_status} />
        <DataStatusChip status={selected.data_status} always />
        {selected.review_required && <span className="chip chip-warn">İnceleme gerekli</span>}
      </div>

      {selected.cancellation_notice && (
        <p className="notice notice-warn drawer-notice">
          {selected.application_status === "İptal Edildi"
            ? `Bu ilan iptal edildi (${selected.cancellation_notice}).`
            : `Bu kurum bir iptal duyurusu yayımladı (${selected.cancellation_notice}). Hangi alımı kapsadığı otomatik belirlenemedi; ilanın geçerli olup olmadığını resmî kaynaktan doğrulayın.`}
        </p>
      )}

      {stale && (
        <div className="notice notice-warn drawer-notice">
          <div>
            <strong>İlan güncellendi, doğrulamanı gözden geçir</strong>
            <p>Değişen: {stale.changes.join(", ")}. Kararınız korunuyor ve siz değiştirmedikçe değişmez.</p>
          </div>
          <button className="button button-small" disabled={acknowledge.isPending} onClick={() => acknowledge.mutate(job.id)}>Gözden geçirdim, karar geçerli</button>
        </div>
      )}

      <div className="drawer-actions">
        <button className={`button ${flags.saved ? "button-active" : ""}`} aria-pressed={flags.saved} onClick={() => toggle("saved")}>
          <Bookmark size={16} /> {flags.saved ? "Kaydedildi" : "Kaydet"}
        </button>
        <button className={`button ${flags.applied ? "button-applied" : ""}`} aria-pressed={flags.applied} onClick={() => toggle("applied")}>
          <CheckCheck size={16} /> {flags.applied ? "Başvuruldu" : "Başvurdum"}
        </button>
        <button className={`button ${flags.viewed ? "button-active" : ""}`} aria-pressed={flags.viewed} onClick={() => toggle("viewed")}>
          <Eye size={16} /> {flags.viewed ? "İncelendi (okunmadı yap)" : "İncelendi say"}
        </button>
        <button className={`button ${flags.hidden ? "button-active" : ""}`} aria-pressed={flags.hidden} onClick={() => toggle("hidden")}>
          <EyeOff size={16} /> {flags.hidden ? "İlgilenmiyorum (geri al)" : "İlgilenmiyorum"}
        </button>
        <button className={`button ${job.muted ? "button-active" : ""}`} disabled={tracking.isPending}
          onClick={() => tracking.mutate({ jobId: job.id, muted: !job.muted })}>
          {job.muted ? <BellOff size={16} /> : <Bell size={16} />} {job.muted ? "Bildirimler kapalı" : "Bildirimler açık"}
        </button>
        {job.has_pdf && <button className="button" onClick={showPdf}><FileText size={16} /> Resmî PDF'i oku</button>}
        {(job.description || job.source_url) && <button className="button" disabled={sourceTextLoading} onClick={showSourceText}><FileText size={16} /> {sourceTextLoading ? "İlan metni alınıyor…" : "İlan metnini oku"}</button>}
        {application?.source_url && (
          <a className="button button-primary" href={application.source_url} target="_blank" rel="noreferrer">
            Kariyer Kapısı'nda aç / başvur <ExternalLink size={15} />
          </a>
        )}
        {job.source_url && job.source_url !== application?.source_url && (
          <a className={`button ${application?.source_url ? "" : "button-primary"}`} href={job.source_url} target="_blank" rel="noreferrer">
            Resmî ilana git <ExternalLink size={15} />
          </a>
        )}
      </div>
      {tracking.error && <p className="field-error" role="alert">{tracking.error.message}</p>}
      {flags.applied && flags.hidden && (
        <p className="hint">Bu ilana başvurduğun için “İlgilenmiyorum” desen de Başvurduklarım'da kalır ve sınav/sonuç uyarıları sürer.</p>
      )}
      {flags.applied && (
        <div className="flow">
          <span>Başvuru durumu:</span>
          {APPLIED_FLOW.map((step) => (
            <button key={step} className={`chip chip-button ${(flags.stage || "applied") === step ? "chip-accent" : ""}`}
              onClick={() => setStage(step === "applied" ? "" : step as "awaiting" | "won" | "lost")}>
              {TRACKING_LABEL[step]}
            </button>
          ))}
        </div>
      )}
      {flags.applied && !hasResultDate && <AddEvent jobId={job.id} prompt="Sonuç tarihi eklemek ister misin?" kind="result" />}

      <section className="drawer-section">
        <h3>Kendi kararınız</h3>
        <p className="muted">
          Sistem: {CATEGORY_LABEL[selected.system_category]} · Siz: {job.job_verification ? DECISION_LABEL[job.job_verification.decision] : "Henüz bakmadım"}
          {job.job_verification?.verified_at ? ` (${formatTimestamp(job.job_verification.verified_at)})` : ""}
        </p>
        <VerifyButtons jobId={job.id} verification={job.job_verification} note={verifyNote} />
        <label className="field verify-note">
          <span>Kısa not (isteğe bağlı)</span>
          <input value={verifyNote} onChange={(event) => setVerifyNote(event.target.value)} placeholder="Neye bakarak karar verdiniz?"
            onBlur={() => job.job_verification && verifyNote !== job.job_verification.note
              && verify.mutate({ jobId: job.id, decision: job.job_verification.decision, note: verifyNote })} />
        </label>
        <p className="hint">Kararınız sistemin hesabından ayrı saklanır; yeniden tarama ve profil değişikliği kararınızı değiştirmez.</p>
      </section>

      {(needsManual || job.has_pdf || job.description || job.source_url) && (
        <section className="drawer-section" ref={previewRef}>
          <h3>Resmî belge ve ilan metni</h3>
          {selected.parse_reasons.length > 0 && (
            <div className="notice notice-warn">
              <strong>OKUNAMADI – ELLE KONTROL ET: {selected.parse_status === "failed" ? "ilan metni okunamadı" : "ilanın bir bölümü ya da eki okunamadı"}</strong>
              <ul className="plain-list">{selected.parse_reasons.map((reason) => <li key={reason}>{reason}</li>)}</ul>
              <p>Nasıl bakarım: aşağıdaki bağlantıdan belgeyi açın, şartları okuyun ve yukarıdaki “Uygun / Potansiyel uygun / Uygun değil” düğmeleriyle kararınızı verin. Bu ilan otomatik olarak “Uygun” gösterilmez.</p>
              {selected.manual_links.length > 0 && (
                <ul className="link-list">{selected.manual_links.map((link) => <li key={link.url}><a href={link.url} target="_blank" rel="noreferrer">{link.label} <ExternalLink size={13} /></a></li>)}</ul>
              )}
            </div>
          )}
          {selected.parse_notes.length > 0 && (
            <div className="notice notice-info">
              <strong>Okuma notları (karar değişmedi)</strong>
              <ul className="plain-list">{selected.parse_notes.map((note) => <li key={note}>{note}</li>)}</ul>
            </div>
          )}
          {selected.data_status === "listing_only" && <p className="notice notice-warn">İlan metni otomatik okunamadı (taranmış PDF olabilir). Tahminle karar verilmedi; PDF'i açıp yukarıdan elle doğrulayın.</p>}
          {selected.data_status === "ocr" && <p className="notice notice-warn">Bu ilan taranmış PDF'ten OCR ile okundu (güven %{Math.round((selected.ocr_confidence ?? 0) * 100)}). Harf ve sayılar hatalı olabilir; PDF ile karşılaştırıp elle doğrulayın.</p>}
          <div className="button-row">
            {needsManual && <button className="button" disabled={retry.isPending} onClick={() => retry.mutate(job.id)}>{retry.isPending ? "Okunuyor…" : "Yeniden oku ve değerlendir (gerekirse OCR)"}</button>}
          </div>
          {retry.data && <p className="hint">{retry.data.status === "failed" ? `Okunamadı: ${retry.data.error}` : retry.data.status === "ocr" ? "OCR ile okundu; şartları kontrol edin." : "Belge okundu."}</p>}
          {pdfError && <p className="field-error" role="alert">{pdfError}</p>}
          {sourceTextError && <p className="field-error" role="alert">{sourceTextError}</p>}
          {pdfUrl && <iframe className="pdf-frame" src={pdfUrl} title="Resmî ilan PDF'i" />}
        </section>
      )}

      {positions.length > 1 && (
        <section className="drawer-section">
          <h3>Kadrolar ({positions.length})</h3>
          <div className="position-list">
            {positions.map((item) => (
              <button key={item.id} className={`position-row ${item.id === selected.id ? "position-row-active" : ""}`} onClick={() => setSelectedId(item.id)}>
                <span>{item.position}{item.quota ? ` · ${item.quota} kişi` : ""}</span>
                <CategoryBadge category={item.category} />
              </button>
            ))}
          </div>
        </section>
      )}

      <PositionDetail jobId={job.id} position={selected} multiple={positions.length > 1} />

      <ResultSection jobId={job.id} results={job.results} records={job.account_records} />

      <section className="drawer-section">
        <h3>Tarihler</h3>
        {job.events.length ? (
          <ul className="event-list">
            {job.events.map((event) => <EventRow key={event.id} event={event} />)}
          </ul>
        ) : <p className="muted">İlan metninde tarih belirtilmemiş. Tahmini tarih üretilmez.</p>}
        <AddEvent jobId={job.id} prompt="Tarih ekle" kind="exam" />
      </section>

      <section className="drawer-section">
        <h3>Notlarım</h3>
        <label className="sr-only" htmlFor="job-notes">İlan notu</label>
        <textarea id="job-notes" rows={3} value={notes} onChange={(event) => setNotes(event.target.value)}
          onBlur={() => notes !== job.notes && tracking.mutate({ jobId: job.id, notes })}
          placeholder="Hazırlanacak belgeler, hatırlatmalar…" />
      </section>

      <section className="drawer-section">
        <h3>Kaynaklar ve belgeler</h3>
        <ul className="link-list">
          {selected.sources.map((source) => (
            <li key={`${source.source_name}-${source.job_id}`} className={source.application ? "link-list-primary" : ""}>
              {source.source_url
                ? <a href={source.source_url} target="_blank" rel="noreferrer">{source.source_name} <ExternalLink size={13} /></a>
                : source.source_name}
              <span>{source.application ? "Başvuru buradan yapılır" : selected.sources.length > 1 ? "Aynı ilan bu kaynakta da yayımlandı" : "İlanın kaynağı"}</span>
            </li>
          ))}
          {documents.map((document) => (
            <li key={document.id}>
              <a href={document.url} target="_blank" rel="noreferrer">{document.title || "Resmî belge"} <ExternalLink size={13} /></a>
              <span>{document.status === "read" ? "Okundu" : document.status === "ocr" ? "OCR ile okundu, kontrol edin" : document.status === "partially_read" ? "Kısmen okundu" : "Otomatik okunamadı, bağlantıdan açın"}</span>
            </li>
          ))}
        </ul>
        {!selected.sources.some((source) => source.application) && (
          <p className="hint">Bu ilanın Kariyer Kapısı kaydı bulunamadı; başvuru yolu için resmî ilan metnine bakın.</p>
        )}
      </section>

      {sourceText && (
        <details ref={sourceTextRef} open={sourceTextOpen} onToggle={(event) => setSourceTextOpen(event.currentTarget.open)} className="drawer-section drawer-text">
          <summary>Resmî ilan metni</summary>
          <pre>{sourceText}</pre>
        </details>
      )}
      <p className="hint">Bu değerlendirme otomatik bir ön elemedir; başvurmadan önce resmî ilanı mutlaka okuyun.</p>
    </div>
  );
}

const RESULT_TONE: Record<string, string> = {
  found: "notice-ok", needs_review: "notice-warn", error: "notice-bad", no_source: "notice-warn",
};

function ResultSection({ jobId, results, records }: { jobId: number; results: JobDetail["results"]; records: JobDetail["account_records"] }) {
  const decide = useDecideResult();
  const setSource = useSetResultSource();
  const check = useCheckJobResults();
  const [url, setUrl] = useState(results.manual_url ?? "");
  return (
    <section className="drawer-section">
      <h3>Sonuç takibi</h3>
      <p className={`notice ${RESULT_TONE[results.status] ?? "notice-info"}`}>{results.message}</p>
      {results.announcements.length > 0 && (
        <ul className="event-list">
          {results.announcements.map((item) => (
            <li key={item.id}>
              <div>
                <strong>{item.kind_label}{item.match_status === "matched" ? "" : " · eşleşme doğrulanmalı"}</strong>
                <span>{item.published_date ? `Yayım: ${formatDate(item.published_date)}` : "Yayım tarihi duyuruda bulunamadı"} · bulundu: {formatTimestamp(item.found_at)}</span>
                <a href={item.url} target="_blank" rel="noreferrer">{item.title} <ExternalLink size={12} /></a>
                {item.document_url && <a href={item.document_url} target="_blank" rel="noreferrer">Ekli belge / liste <ExternalLink size={12} /></a>}
                {item.reasons.length > 0 && <details><summary>Neden bu ilanla eşleşti?</summary><p>{item.reasons.join(" · ")}</p></details>}
              </div>
              <div className="button-row">
                {item.match_status !== "matched" && <button className="button button-small" disabled={decide.isPending} onClick={() => decide.mutate({ id: item.id, decision: "confirmed" })}>Bu ilanın sonucu</button>}
                {item.user_confirmed && <span className="chip chip-accent">Onayladın</span>}
                <button className="button button-small" disabled={decide.isPending} onClick={() => decide.mutate({ id: item.id, decision: "rejected" })}>Bu ilana ait değil</button>
              </div>
            </li>
          ))}
        </ul>
      )}
      {records.map((record) => (
        <p className="hint" key={record.id}>
          Kariyer Kapısı hesabın ({record.section_label}): {record.status || "durum yok"}{record.result ? ` · sonuç: ${record.result}` : ""}
          {record.exam_date ? ` · sınav ${formatDate(record.exam_date)} ${record.exam_time}` : ""}
        </p>
      ))}
      <dl className="fact-list">
        <div><dt>Kontrol edilen adres</dt><dd>{results.source_url ? <a href={results.source_url} target="_blank" rel="noreferrer">{results.source_url.replace(/^https?:\/\//, "")}</a> : "Bilinmiyor"}</dd></div>
        <div><dt>Son kontrol</dt><dd>{formatTimestamp(results.last_checked_at, "Henüz yapılmadı")}</dd></div>
        {results.expected_date && <div><dt>İlana göre sonuç tarihi</dt><dd>{formatDate(results.expected_date)}</dd></div>}
      </dl>
      <form className="inline-form" onSubmit={(event) => { event.preventDefault(); setSource.mutate({ jobId, url }); }}>
        <input aria-label="Sonuçların yayımlanacağı resmî adres" value={url} onChange={(event) => setUrl(event.target.value)} placeholder="Kurumun duyuru sayfası (ör. www.kurum.gov.tr/duyurular)" />
        <button className="button button-small" disabled={setSource.isPending}>Adresi kaydet</button>
        <button type="button" className="button button-small" disabled={check.isPending} onClick={() => check.mutate(jobId)}>{check.isPending ? "Kontrol ediliyor…" : "Şimdi kontrol et"}</button>
      </form>
      {(setSource.error ?? check.error ?? decide.error) && <p className="field-error" role="alert">{(setSource.error ?? check.error ?? decide.error)?.message}</p>}
    </section>
  );
}

const METHOD_LABEL: Record<string, string> = {
  listing: "Kaynağın ilan listesindeki tarih alanı.", label: "İlan metnindeki açık etiket (ör. “Sınav Tarihi: …”). Güven: yüksek.",
  sentence: "İlan metnindeki cümlenin bağlamından çıkarıldı. Güven: orta; resmî metinle karşılaştır.", user: "Sen ekledin.",
};

function EventRow({ event }: { event: JobDetail["events"][number] }) {
  const remove = useDeleteEvent();
  const verifyEvent = useVerifyEvent();
  return (
    <li>
      <div>
        <strong>{event.label}</strong>
        <span>
          {formatDate(event.date)}{event.end_date ? ` – ${formatDate(event.end_date)}` : ""}{event.time ? ` · ${event.time}` : " · tüm gün"}
          {event.previous_date ? ` (önceki: ${formatDate(event.previous_date)})` : ""}
        </span>
        {event.url && <a href={event.url} target="_blank" rel="noreferrer">{event.url.replace(/^https?:\/\//, "")} <ExternalLink size={12} /></a>}
        {event.evidence && (
          <details>
            <summary>Bu bilgi nereden alındı?{event.confidence === "medium" ? " (cümleden çıkarıldı, doğrula)" : ""}</summary>
            <p>{event.evidence}</p>
            <p className="hint">{METHOD_LABEL[event.method ?? ""] ?? "İlan metni"}</p>
          </details>
        )}
      </div>
      <div className="button-row">
        {!event.verified && <button className="button button-small" disabled={verifyEvent.isPending} onClick={() => verifyEvent.mutate(event.id)}>Tarihi doğrula</button>}
        {event.verified && <span className="chip chip-accent">Doğrulandı</span>}
        <button className="icon-button" aria-label={`${event.label} olayını sil`} disabled={remove.isPending} onClick={() => remove.mutate(event.id)}><Trash2 size={16} /></button>
      </div>
    </li>
  );
}

function AddEvent({ jobId, prompt, kind }: { jobId: number; prompt: string; kind: string }) {
  const add = useAddEvent();
  const [open, setOpen] = useState(false);
  const [selectedKind, setSelectedKind] = useState(kind);
  const [day, setDay] = useState("");
  const [time, setTime] = useState("");
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [url, setUrl] = useState("");
  if (!open) return <button className="text-button" onClick={() => setOpen(true)}><CalendarPlus size={15} /> {prompt}</button>;
  return (
    <form className="inline-form event-form" onSubmit={(event) => { event.preventDefault(); if (day) add.mutate({ jobId, kind: selectedKind, event_date: day, event_time: time, title, evidence: description, url }, { onSuccess: () => { setOpen(false); setDay(""); setTime(""); setTitle(""); setDescription(""); setUrl(""); } }); }}>
      <select aria-label="Olay türü" value={selectedKind} onChange={(event) => setSelectedKind(event.target.value)}>
        <option value="application_start">Başvuru başlangıcı</option><option value="application_deadline">Son başvuru tarihi</option>
        <option value="exam">Sınav</option><option value="interview">Sözlü / mülakat</option><option value="result">Sonuç açıklanacak</option>
        <option value="documents">Evrak teslimi</option><option value="appointment">Atama</option><option value="start_work">Göreve başlama</option>
      </select>
      <input type="date" aria-label="Tarih" value={day} onChange={(event) => setDay(event.target.value)} required />
      <input type="time" aria-label="Saat (isteğe bağlı)" value={time} onChange={(event) => setTime(event.target.value)} />
      <input aria-label="Başlık (isteğe bağlı)" value={title} onChange={(event) => setTitle(event.target.value)} placeholder="Etkinlik başlığı" />
      <input aria-label="Açıklama (isteğe bağlı)" value={description} onChange={(event) => setDescription(event.target.value)} placeholder="Açıklama" />
      <input type="url" aria-label="Kaynak bağlantısı (isteğe bağlı)" value={url} onChange={(event) => setUrl(event.target.value)} placeholder="Kaynak bağlantısı" />
      <button className="button button-small button-primary" disabled={add.isPending}>Ekle</button>
      <button type="button" className="button button-small" onClick={() => setOpen(false)}>Vazgeç</button>
      {add.error && <span className="field-error" role="alert">{add.error.message}</span>}
    </form>
  );
}

function PositionDetail({ jobId, position, multiple }: { jobId: number; position: MatchedPosition; multiple: boolean }) {
  const facts: Array<[string, string | null]> = [
    ["Başvuru", position.application_start || position.application_deadline
      ? `${formatDate(position.application_start, "?")} – ${formatDate(position.application_deadline, "?")}` : null],
    ["Kontenjan", position.quota],
    ["Görev yeri", position.city],
    ["KPSS", position.kpss_score_type ? `${position.kpss_score_type.replace(/\//g, ", ")}${position.kpss_min_score !== null ? ` · en az ${position.kpss_min_score}` : ""}` : null],
    ["Alım yöntemi", position.recruitment_method === "Kaynakta belirtilmedi" ? null : position.recruitment_method],
    ["İstihdam türü", position.employment_type === "Kaynakta belirtilmedi" ? null : position.employment_type],
  ];
  const checked = position.match.requirements.filter((item) => item.status !== "not_required");
  const notRequired = position.match.requirements.filter((item) => item.status === "not_required");
  return (
    <>
      <section className="drawer-section">
        <h3>{multiple ? `${position.position}: şartlar ve profiliniz` : "Şartlar ve profiliniz"}</h3>
        {multiple && (
          <div className="position-verify">
            <span className="muted">Bu kadro için kararınız:</span>
            <VerifyButtons jobId={jobId} positionId={position.id} verification={position.verification?.scope === "position" ? position.verification : null} compact />
          </div>
        )}
        <ul className="requirement-list">
          {checked.map((item, index) => (
            <li key={`${item.name}-${index}`}>
              <StatusDot status={item.status} />
              <div>
                <strong>{item.name} <span className={`status-text status-${item.status}`}>{STATUS_LABEL[item.status]}</span></strong>
                <p>{item.detail}</p>
                {item.evidence && <blockquote>“{item.evidence}”</blockquote>}
                {item.evidence && item.source && (
                  <p className="evidence-source">Kaynak: {item.source_url ? <a href={item.source_url} target="_blank" rel="noreferrer">{item.source}</a> : item.source}</p>
                )}
              </div>
            </li>
          ))}
        </ul>
        {notRequired.length > 0 && <p className="hint">İlan metninde aranmıyor: {notRequired.map((item) => item.name).join(", ")}.</p>}
        {position.basis && (
          <p className="hint">
            Dayanak: <a href={position.basis.document_url} target="_blank" rel="noreferrer">{position.basis.document_title}</a>, kadro tablosu {position.basis.table_row}. satır.
          </p>
        )}
        {position.match.kpss.status === "met" && (
          <p className="hint">
            Taban puanı karşılamak yalnızca başvuru şartıdır; sınava çağrılma{position.written_exam_invite_count ? ` (kontenjanın ${position.written_exam_invite_count} katı aday)` : ""} ve yerleşme puan sıralamasına bağlıdır.
          </p>
        )}
        {position.match.general_conditions.length > 0 && <p className="hint">Genel şartlar: {position.match.general_conditions.join(", ")}.</p>}
      </section>
      <section className="drawer-section">
        <h3>İlan bilgileri</h3>
        <dl className="fact-grid">
          {facts.filter(([, value]) => value).map(([label, value]) => (
            <div key={label}><dt>{label}</dt><dd>{value}</dd></div>
          ))}
        </dl>
        {position.education_requirement && (
          <div className="quote"><span>Aranan öğrenim</span><p>{position.education_requirement}</p></div>
        )}
      </section>
    </>
  );
}

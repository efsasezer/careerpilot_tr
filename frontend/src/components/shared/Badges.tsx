import { CircleAlert, CircleCheck, CircleMinus, CircleX, Clock3, FileText, FileWarning } from "lucide-react";
import type { MatchCategory, RequirementStatus } from "../../types/api";
import { CATEGORY_LABEL, deadlineLabel } from "../../utils/format";

const TONE: Record<MatchCategory, string> = {
  UYGUN: "ok",
  "POTANSİYEL OLARAK UYGUN": "warn",
  "DEĞERLENDİRİLEMEDİ": "unread",
  "UYGUN DEĞİL": "bad",
};

export function CategoryBadge({ category }: { category: MatchCategory }) {
  const Icon = category === "UYGUN" ? CircleCheck : category === "UYGUN DEĞİL" ? CircleX : category === "DEĞERLENDİRİLEMEDİ" ? FileWarning : CircleAlert;
  return (
    <span className={`badge badge-${TONE[category]}`}>
      <Icon size={14} aria-hidden /> {CATEGORY_LABEL[category]}
    </span>
  );
}

/** Okuma durumu rozeti: uygunluk kararından bağımsızdır (kullanıcı elle karar vermiş olsa da görünür). */
export function ParseBadge({ status }: { status: "ok" | "partial" | "failed" | "ocr" }) {
  if (status === "ok" || status === "ocr") return null;
  return (
    <span className="badge badge-unread" title={status === "failed" ? "İlan metni okunamadı" : "İlanın bir bölümü ya da eki okunamadı"}>
      <FileWarning size={14} aria-hidden /> OKUNAMADI – ELLE KONTROL ET
    </span>
  );
}

export function DeadlineChip({ daysLeft, status }: { daysLeft: number | null; status: string }) {
  const closed = status === "Başvuru Sona Erdi" || status === "İptal Edildi";
  const urgent = !closed && status === "Başvuru Açık" && daysLeft !== null && daysLeft <= 3;
  return (
    <span className={`chip ${closed ? "chip-muted" : urgent ? "chip-urgent" : ""}`}>
      <Clock3 size={13} aria-hidden /> {deadlineLabel(daysLeft, status)}
    </span>
  );
}

const DATA_LABEL = {
  read: "Resmî metin okundu",
  partial: "Yarım okundu – ekleri elle kontrol et",
  listing_only: "Ayrıştırılamadı – elle kontrol gerekli",
  ocr: "OCR ile okundu, kontrol et",
} as const;

export function DataStatusChip({ status, always = false }: { status: keyof typeof DATA_LABEL; always?: boolean }) {
  if (status === "read" && !always) return null;
  return <span className={`chip ${status === "read" ? "" : "chip-warn"}`}><FileText size={13} aria-hidden /> {DATA_LABEL[status]}</span>;
}

export const STATUS_LABEL: Record<RequirementStatus, string> = {
  met: "Karşılıyor", not_met: "Karşılamıyor", unknown: "Bilgi yok / doğrulanmalı", not_required: "Aranmıyor", informational: "Bilgi notu", unread: "Okunamadı",
};

export function StatusDot({ status }: { status: RequirementStatus }) {
  const Icon = status === "met" ? CircleCheck : status === "not_met" ? CircleX : status === "not_required" ? CircleMinus : CircleAlert;
  const label = STATUS_LABEL[status] ?? status;
  return <Icon size={17} className={`status-${status}`} aria-label={label} />;
}

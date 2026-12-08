import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import JobsPage from "./JobsPage";
import type { MatchedPosition, MatchCategory } from "../types/api";

function position(jobId: number, organization: string, category: MatchCategory, extra: Partial<MatchedPosition> = {}): MatchedPosition {
  return {
    id: String(jobId), parent_job_id: jobId, title: `${organization} ilanı`, position: `${organization} pozisyonu`, organization,
    city: null, quota: null, source_url: null, source_name: "SBB Kamu İlanları", also_listed: [], sources: [{ source_name: "SBB Kamu İlanları", source_url: null, primary: true, application: false, job_id: jobId }], announcement_date: null,
    application_start: null, application_deadline: "2099-01-10", days_left: 5, application_status: "Başvuru Açık", is_expired: false,
    employment_type: "", recruitment_method: "", education_requirement: "", qualification_codes: "", kpss_score_type: "P3",
    kpss_min_score: 70, location_match: null, tracking: "", saved: false, applied: false, hidden: false, viewed: false, stage: "", category, system_category: category, verification: null, out_of_preference: false, ocr_confidence: null, data_status: "read", parse_status: "ok", parse_reasons: [], parse_notes: [], evaluation: "complete", manual_links: [], review_required: false, cancellation_notice: "", basis: null, notes: "", first_seen: null,
    match: {
      category, reason: "gerekçe", kind: "standard", data_quality: "full", met_conditions: [], failed_conditions: [], unknown_conditions: [],
      general_conditions: [], requirements: [{ name: "Eğitim", status: category === "UYGUN" ? "met" : "not_met", detail: `${organization} eğitim gerekçesi`, evidence: "" }],
      education: { label: "", status: "met", basis: "" },
      kpss: { score_types: ["P3"], minimum_score: 70, candidate_score_type: "P3", candidate_score: 80, status: "met" },
    },
    ...extra,
  };
}

const jobs = [
  position(1, "Uygun Kurum", "UYGUN"),
  position(2, "Başka Kurum", "UYGUN DEĞİL"),
  position(3, "Gizli Kurum", "UYGUN", { tracking: "hidden", hidden: true }),
  position(4, "Kayıtlı Kurum", "UYGUN DEĞİL", { tracking: "saved", saved: true }),
];

const mutationMocks = vi.hoisted(() => ({ clear: vi.fn(), clearError: null as Error | null }));

vi.mock("../services/api/hooks", () => {
  const mutation = () => ({ mutate: (_input: unknown, options?: { onSuccess?: () => void }) => options?.onSuccess?.(), isPending: false, error: null });
  return {
    useMatches: () => ({ data: { jobs, education_opportunities: [] }, isLoading: false, error: null }),
    useSetVerification: mutation,
    useClearVerification: () => ({ mutate: mutationMocks.clear, isPending: false, error: mutationMocks.clearError }),
  };
});

describe("JobsPage", () => {
  beforeEach(() => {
    mutationMocks.clear.mockReset();
    mutationMocks.clearError = null;
  });

  it("keeps the undo confirmation visible until it succeeds and reports failures", async () => {
    jobs.push(position(13, "Geri Alma Kurumu", "POTANSİYEL OLARAK UYGUN"));
    try {
      const view = render(<MemoryRouter><JobsPage /></MemoryRouter>);
      await userEvent.click(screen.getByRole("tab", { name: /Doğrulanmalı/ }));
      await userEvent.click(screen.getByRole("button", { name: /^Uygun$/ }));
      expect(screen.getByRole("status")).toHaveTextContent("Uygun olarak işaretlendi");

      await userEvent.click(screen.getByRole("button", { name: /Geri al/ }));
      expect(screen.getByRole("status")).toHaveTextContent("Uygun olarak işaretlendi");

      mutationMocks.clearError = new Error("Geri alma kaydedilemedi");
      view.rerender(<MemoryRouter><JobsPage /></MemoryRouter>);
      expect(within(screen.getByRole("status")).getByRole("alert")).toHaveTextContent("Geri alma kaydedilemedi");

      mutationMocks.clear.mockImplementation((_input, options) => options?.onSuccess?.());
      await userEvent.click(screen.getByRole("button", { name: /Geri al/ }));
      expect(screen.queryByRole("status")).not.toBeInTheDocument();
    } finally {
      jobs.pop();
    }
  });

  it("keeps unreadable listings in their own tab, badge, filter and count, apart from eligibility", async () => {
    jobs.push(
      position(20, "Okunamayan Kurum", "DEĞERLENDİRİLEMEDİ", { parse_status: "failed", evaluation: "incomplete", parse_reasons: ["Ek-1: 3 sayfanın 2 tanesinde metin yok (sayfa 2-3)"] }),
      // Okunan bölümde kesin uyumsuzluk var: karar "Uygun değil", ama okuma rozeti yine görünür.
      position(21, "Yarım Okunan Kurum", "UYGUN DEĞİL", { parse_status: "partial", evaluation: "incomplete" }),
      position(22, "Doğrulanacak Kurum", "POTANSİYEL OLARAK UYGUN"),
    );
    try {
      render(<MemoryRouter><JobsPage /></MemoryRouter>);
      // Okunamayan ilan "Doğrulanmalı" sekmesine karışmaz.
      await userEvent.click(screen.getByRole("tab", { name: /Doğrulanmalı/ }));
      expect(screen.getByText("Doğrulanacak Kurum")).toBeInTheDocument();
      expect(screen.queryByText("Okunamayan Kurum")).not.toBeInTheDocument();
      // Kendi sekmesi ve sayısı var; ilan listeden kaybolmaz.
      const tab = screen.getByRole("tab", { name: /Okunamadı/ });
      expect(tab).toHaveTextContent("1");
      await userEvent.click(tab);
      expect(screen.getByText("Okunamayan Kurum")).toBeInTheDocument();
      // Filtre ve sayı, uygunluk kararından bağımsızdır: iki ilan da okunamayan sayılır.
      const filter = screen.getByRole("checkbox", { name: /Yalnızca okunamayanlar \(2\)/ });
      await userEvent.click(screen.getByRole("tab", { name: /Uygun değil/ }));
      expect(screen.getByText("Başka Kurum")).toBeInTheDocument();
      await userEvent.click(filter);
      expect(screen.queryByText("Başka Kurum")).not.toBeInTheDocument();
      const card = screen.getByText("Yarım Okunan Kurum").closest("article") as HTMLElement;
      expect(within(card).getByText(/OKUNAMADI – ELLE KONTROL ET/)).toBeInTheDocument();
    } finally {
      jobs.splice(-3, 3);
    }
  });

  it("distinguishes viewed, unviewed potential, and applied listings visually and via filters", async () => {
    jobs.push(
      position(10, "Bakılmamış Kurum", "POTANSİYEL OLARAK UYGUN", { viewed: false }),
      position(11, "İncelenmiş Kurum", "POTANSİYEL OLARAK UYGUN", { viewed: true }),
      position(12, "Başvurulan Kurum", "UYGUN", { applied: true, viewed: true }),
    );
    try {
      render(<MemoryRouter><JobsPage /></MemoryRouter>);

      // Başvurulan ilan belirgin rozet ve sınıf alır, ve filtrelenebilir
      const appliedTitle = screen.getByText("Başvurulan Kurum pozisyonu");
      expect(appliedTitle.closest("article")).toHaveClass("job-card-applied");
      await userEvent.click(screen.getByLabelText(/Başvurduklarımı gizle/));
      expect(screen.queryByText("Başvurulan Kurum pozisyonu")).not.toBeInTheDocument();

      // Doğrulanmalı sekmesinde okunan ve okunmayanlar ayrışır
      await userEvent.click(screen.getByRole("tab", { name: /Doğrulanmalı/ }));
      const unreadCard = screen.getByText("Bakılmamış Kurum pozisyonu").closest("article")!;
      const viewedCard = screen.getByText("İncelenmiş Kurum pozisyonu").closest("article")!;
      expect(unreadCard).toHaveClass("job-card-unread");
      expect(viewedCard).toHaveClass("job-card-viewed");
      expect(within(viewedCard).getByText("İncelendi")).toBeInTheDocument();
      expect(within(unreadCard).getByText("Bakılmadı")).toBeInTheDocument();

      await userEvent.click(screen.getByLabelText(/Yalnızca bakmadıklarım/));
      expect(screen.getByText("Bakılmamış Kurum pozisyonu")).toBeInTheDocument();
      expect(screen.queryByText("İncelenmiş Kurum pozisyonu")).not.toBeInTheDocument();
    } finally {
      jobs.splice(-3, 3);
    }
  });
  it("shows a manually verified listing under its chosen category", async () => {
    jobs.push(position(5, "Elle Kurum", "POTANSİYEL OLARAK UYGUN", {
      category: "UYGUN",
      verification: { decision: "eligible", scope: "job", note: "", verified_at: null, stale: false, changes: [] },
    }));
    render(<MemoryRouter><JobsPage /></MemoryRouter>);

    expect(screen.getByRole("tab", { name: /^Uygun 2$/ })).toBeInTheDocument();
    expect(screen.getByText("Elle doğrulandı")).toBeInTheDocument();
    expect(screen.getByText("Sistem: Doğrulanmalı · Siz: Uygun")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("tab", { name: /Doğrulanmalı/ }));
    expect(screen.queryByText("Elle Kurum pozisyonu")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("tab", { name: /^Uygun 2$/ }));
    expect(screen.getByText("Elle Kurum pozisyonu")).toBeInTheDocument();
    jobs.pop();
  });

  it("shows suitable listings first and hides the ones the user dismissed", async () => {
    render(<MemoryRouter><JobsPage /></MemoryRouter>);

    expect(screen.getByRole("tab", { name: /^Uygun 1$/ })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByText("Uygun Kurum pozisyonu")).toBeInTheDocument();
    expect(screen.getByText("Uygun Kurum eğitim gerekçesi")).toBeInTheDocument();
    expect(screen.queryByText("Gizli Kurum pozisyonu")).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("tab", { name: /Uygun değil/ }));
    expect(screen.getByText("Başka Kurum pozisyonu")).toBeInTheDocument();

    await userEvent.type(screen.getByPlaceholderText(/Kurum, pozisyon/), "kayıtlı");
    expect(screen.queryByText("Başka Kurum pozisyonu")).not.toBeInTheDocument();
    expect(screen.getByText("Kayıtlı Kurum pozisyonu")).toBeInTheDocument();
  });

  it("lists only saved or applied listings on the tracking page", () => {
    render(<MemoryRouter><JobsPage mode="tracked" /></MemoryRouter>);

    expect(screen.getByText("Kayıtlı Kurum pozisyonu")).toBeInTheDocument();
    expect(screen.queryByText("Uygun Kurum pozisyonu")).not.toBeInTheDocument();
  });
});

import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { AccountApplications } from "./AccountApplications";

vi.mock("../../services/api/hooks", () => {
  const record = (id: number, status: string, result: string, section = "applications") => ({
    id, section, section_label: section === "cancelled" ? "İptal Edilen Başvurularım" : "Başvurularım",
    title: "Uzman yardımcısı alım ilanı", organization: `Test Kurumu ${id}`, unit: "", position: "Uzman yardımcısı",
    status, status_detail: "", result, previous_status: "", previous_result: "",
    is_new: false, unseen: false, change: status, changed_at: "2026-12-01T10:00:00",
    source: "paste", first_seen_at: "2026-12-01T10:00:00", applied_date: "2026-11-20",
    exam_date: null, exam_time: "", exam_place: "", job_id: null, job_title: null,
    match_status: "unmatched", last_seen_at: "2026-12-01T10:00:00",
  });
  return {
    useAccount: () => ({
      data: {
        items: [
          record(1, "Kazanamadı", "Değerlendirme sonucu olumsuz"),
          record(2, "Sınava girmeye hak kazandı", ""),
          record(3, "Başarılı", "Kadroya yerleşti", "cancelled"),
        ],
        last_success: "2026-12-01T10:00:00", days_since_import: 0, stale: false,
      },
    }),
    useAcknowledgeAccount: () => ({ mutate: vi.fn(), isPending: false }),
  };
});

describe("AccountApplications", () => {
  it("shows imported outcomes as readable cards with distinct positive and negative states", () => {
    render(<MemoryRouter><AccountApplications title="Aktarılan kayıtlar" /></MemoryRouter>);

    expect(screen.getByText("Kazanamadı")).toBeInTheDocument();
    expect(screen.getByText("Değerlendirme sonucu olumsuz")).toBeInTheDocument();
    expect(screen.getByText("Sınava girmeye hak kazandı")).toBeInTheDocument();
    expect(screen.getByText("İptal Edilen Başvurularım")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Test Kurumu 3" }).closest(".account-record")).toHaveClass("account-record-negative");
    expect(screen.getAllByText("Olumsuz")).toHaveLength(2);
    expect(screen.getAllByText("Olumlu")).toHaveLength(1);
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });
});

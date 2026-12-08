import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { UpcomingList } from "./UpcomingList";

vi.mock("../../services/api/hooks", () => ({
  useCalendar: () => ({
    data: {
      events: [{
        id: -3_000_001, job_id: null, kind: "account_update",
        label: "Kariyer Kapısı sonucu güncellendi · aktarımda fark edildi",
        date: "2099-01-01", end_date: null, time: "10:30",
        evidence: "Durum: Kazanamadı · Sonuç: Değerlendirme tamamlandı",
        url: "", source: "account", user_edited: false, verified: true, previous_date: null,
        organization: "Örnek Kurum", job_title: "Uzman yardımcısı ilanı",
        category: "UYGUN DEĞİL", tracking: "applied", cancelled: false, readonly: true,
      }],
      tasks: [],
    },
    isLoading: false,
    error: null,
  }),
  useCompleteTask: () => ({ mutate: vi.fn() }),
}));

describe("UpcomingList", () => {
  it("shows imported account outcomes regardless of eligibility and supports hiding their filter", () => {
    const { rerender } = render(
      <MemoryRouter><UpcomingList includeAll={false} hiddenFilters={[]} /></MemoryRouter>,
    );
    expect(screen.getByText(/Kariyer Kapısı sonucu güncellendi · aktarımda fark edildi/)).toBeInTheDocument();
    expect(screen.getByText("Durum: Kazanamadı · Sonuç: Değerlendirme tamamlandı")).toBeInTheDocument();

    rerender(<MemoryRouter><UpcomingList includeAll={false} hiddenFilters={["account"]} /></MemoryRouter>);
    expect(screen.queryByText(/Kariyer Kapısı sonucu güncellendi · aktarımda fark edildi/)).not.toBeInTheDocument();
  });
});

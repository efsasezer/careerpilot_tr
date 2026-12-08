import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError, apiRequest } from "./client";
import { useAuth } from "./auth";
import { DECISION_CATEGORY } from "../../utils/format";
import type {
  Decision,
  AccountOverview, Alert, DiagnoseReport, SystemStatus, CalendarData, EventInput, JobDetail, ResultsOverview, YlsyOverview, MatchResponse, NotificationList, NotificationSettings,
  Profile, ProfileUpdate, Source, SyncStatus, Task, TaskInput, Verification,
} from "../../types/api";

interface QueryOptions {
  enabled?: boolean;
  refetchInterval?: number | false | ((query: { state: { data: unknown } }) => number | false);
}

export function useApiQuery<T>(key: string, path: string, options: QueryOptions = {}) {
  const { authenticated } = useAuth();
  return useQuery({
    queryKey: [key],
    queryFn: () => apiRequest<T>(path),
    enabled: authenticated && options.enabled !== false,
    staleTime: 30_000,
    refetchInterval: options.refetchInterval as never,
    retry: (count, error) => count < 1 && !(error instanceof ApiError && error.status === 401),
  });
}

function useApiMutation<TInput, TResult>(
  request: (input: TInput) => { path: string; method: string; body?: unknown },
  invalidate: string[],
) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (input: TInput) => {
      const { path, method, body } = request(input);
      return apiRequest<TResult>(path, { method, body: body === undefined ? undefined : JSON.stringify(body) });
    },
    onSuccess: () => {
      void Promise.all(invalidate.map((key) => queryClient.invalidateQueries({ predicate: (query) => String(query.queryKey[0]).startsWith(key) })))
        .catch(() => undefined);
    },
  });
}

const JOB_KEYS = ["matches", "job:", "calendar", "notifications", "alerts"];

export const useProfile = () => useApiQuery<Profile>("profile", "/profile");
export const useMatches = () => useApiQuery<MatchResponse>("matches", "/matches");
export const useSources = () => useApiQuery<Source[]>("sources", "/sources");
export const useJobDetail = (jobId: number | null) =>
  useApiQuery<JobDetail>(`job:${jobId}`, `/jobs/${jobId}/detail`, { enabled: jobId !== null });
export const useNotifications = () =>
  useApiQuery<NotificationList>("notifications", "/notifications?limit=100", { refetchInterval: 5 * 60_000 });
export const useNotificationSettings = () =>
  useApiQuery<NotificationSettings>("notification-settings", "/notifications/settings");
export const useSyncStatus = () =>
  useApiQuery<SyncStatus>("sync-status", "/sync/status", {
    refetchInterval: (query) => ((query.state.data as SyncStatus | undefined)?.running ? 2_500 : 60_000),
  });
export const useCalendar = (start: string, end: string) =>
  useApiQuery<CalendarData>(`calendar:${start}:${end}`, `/calendar?start=${start}&end=${end}`);
export const useTasks = () => useApiQuery<Task[]>("tasks", "/tasks");

export const useUpdateProfile = () =>
  useApiMutation<ProfileUpdate, Profile>((body) => ({ path: "/profile", method: "PUT", body }), ["profile", ...JOB_KEYS]);
export const useStartSync = () =>
  useApiMutation<void, SyncStatus>(() => ({ path: "/sync", method: "POST" }), ["sync-status"]);
type TrackingInput = {
  jobId: number; saved?: boolean; applied?: boolean; hidden?: boolean; viewed?: boolean;
  stage?: "" | "awaiting" | "won" | "lost"; notes?: string; muted?: boolean;
};

function recomputeCounts(jobs: MatchResponse["jobs"], previous: MatchResponse["counts"]): MatchResponse["counts"] {
  const next = { ...previous, UYGUN: 0, "POTANSİYEL OLARAK UYGUN": 0, "DEĞERLENDİRİLEMEDİ": 0, "UYGUN DEĞİL": 0, total: jobs.length };
  for (const job of jobs) next[job.category] += 1;
  return next;
}

export const useSetTracking = () => {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ jobId, ...body }: TrackingInput) =>
      apiRequest(`/jobs/${jobId}/tracking`, { method: "PATCH", body: JSON.stringify(body) }),
    onMutate: async (input) => {
      const detailKey = [`job:${input.jobId}`];
      await Promise.all([
        queryClient.cancelQueries({ queryKey: ["matches"] }),
        queryClient.cancelQueries({ queryKey: detailKey }),
      ]);
      const previousMatches = queryClient.getQueryData<MatchResponse>(["matches"]);
      const previousDetail = queryClient.getQueryData<JobDetail>(detailKey);
      const applyPatch = <T extends { saved: boolean; applied: boolean; hidden: boolean; viewed?: boolean; stage: "" | "awaiting" | "won" | "lost"; notes: string }>(item: T): T => {
        const saved = input.saved !== undefined ? input.saved : (input.hidden ? false : item.saved);
        const hidden = input.hidden !== undefined ? input.hidden : (input.saved ? false : item.hidden);
        const applied = input.stage ? true : (input.applied !== undefined ? input.applied : item.applied);
        const stage = input.applied === false ? "" : (input.stage !== undefined ? input.stage : item.stage);
        const viewed = input.viewed !== undefined ? input.viewed : item.viewed;
        const notes = input.notes !== undefined ? input.notes : item.notes;
        return { ...item, saved, hidden, applied, stage, viewed, notes };
      };
      if (previousMatches) {
        queryClient.setQueryData<MatchResponse>(["matches"], {
          ...previousMatches,
          jobs: previousMatches.jobs.map((pos) => (pos.parent_job_id === input.jobId ? applyPatch(pos) : pos)),
        });
      }
      if (previousDetail) {
        queryClient.setQueryData<JobDetail>(detailKey, {
          ...applyPatch(previousDetail),
          muted: input.muted !== undefined ? input.muted : previousDetail.muted,
          positions: previousDetail.positions.map((pos) => applyPatch(pos)),
        });
      }
      return { previousMatches, previousDetail, detailKey };
    },
    onError: (_error, _input, context) => {
      if (context?.previousMatches) queryClient.setQueryData(["matches"], context.previousMatches);
      if (context?.previousDetail) queryClient.setQueryData(context.detailKey, context.previousDetail);
    },
    onSettled: (_data, _error, input) => {
      const onlyViewed = Object.keys(input).every((k) => k === "jobId" || k === "viewed");
      const keys = onlyViewed ? ["matches", `job:${input.jobId}`] : JOB_KEYS;
      void Promise.all(keys.map((key) => queryClient.invalidateQueries({
        predicate: (query) => String(query.queryKey[0]).startsWith(key),
      }))).catch(() => undefined);
    },
  });
};
interface VerificationInput { jobId: number; decision: Decision; position_id?: string; note?: string }

export const useSetVerification = () => {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ jobId, ...body }: VerificationInput) =>
      apiRequest(`/jobs/${jobId}/verification`, { method: "PUT", body: JSON.stringify(body) }),
    onMutate: async (input) => {
      const detailKey = [`job:${input.jobId}`];
      await Promise.all([
        queryClient.cancelQueries({ queryKey: ["matches"] }),
        queryClient.cancelQueries({ queryKey: detailKey }),
      ]);
      const previous = queryClient.getQueryData<MatchResponse>(["matches"]);
      const previousDetail = queryClient.getQueryData<JobDetail>(detailKey);
      const category = DECISION_CATEGORY[input.decision];
      const verification: Verification = {
        decision: input.decision,
        scope: input.position_id ? "position" : "job",
        note: input.note ?? "",
        verified_at: new Date().toISOString(),
        stale: false,
        changes: [],
      };
      if (previous) {
        const nextJobs = previous.jobs.map((position) => {
          if (position.parent_job_id !== input.jobId) return position;
          if (input.position_id && position.id !== input.position_id) return position;
          if (!input.position_id && position.verification?.scope === "position") return position;
          return { ...position, category, verification, review_required: false };
        });
        queryClient.setQueryData<MatchResponse>(["matches"], {
          ...previous,
          counts: recomputeCounts(nextJobs, previous.counts),
          jobs: nextJobs,
        });
      }
      if (previousDetail) {
        queryClient.setQueryData<JobDetail>(detailKey, {
          ...previousDetail,
          job_verification: input.position_id ? previousDetail.job_verification : verification,
          positions: previousDetail.positions.map((position) => {
            if (input.position_id && position.id !== input.position_id) return position;
            if (!input.position_id && position.verification?.scope === "position") return position;
            return { ...position, category, verification, review_required: false };
          }),
        });
      }
      return { previous, previousDetail, detailKey };
    },
    onError: (_error, _input, context) => {
      if (context?.previous) queryClient.setQueryData(["matches"], context.previous);
      if (context?.previousDetail) queryClient.setQueryData(context.detailKey, context.previousDetail);
    },
    onSettled: (_data, _error, input) => {
      const keys = ["matches", `job:${input.jobId}`, "calendar", "notifications", "sources"];
      void Promise.all(keys.map((key) => queryClient.invalidateQueries({
        predicate: (query) => String(query.queryKey[0]).startsWith(key),
      }))).catch(() => undefined);
    },
  });
};
export const useClearVerification = () => {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ jobId, position_id }: { jobId: number; position_id?: string }) =>
      apiRequest(`/jobs/${jobId}/verification?position_id=${encodeURIComponent(position_id ?? "")}`, { method: "DELETE" }),
    onMutate: async (input) => {
      const detailKey = [`job:${input.jobId}`];
      await Promise.all([
        queryClient.cancelQueries({ queryKey: ["matches"] }),
        queryClient.cancelQueries({ queryKey: detailKey }),
      ]);
      const previous = queryClient.getQueryData<MatchResponse>(["matches"]);
      const previousDetail = queryClient.getQueryData<JobDetail>(detailKey);
      const posId = input.position_id ?? "";
      if (previous) {
        const nextJobs = previous.jobs.map((position) => {
          if (position.parent_job_id !== input.jobId) return position;
          if (posId && position.id !== posId) return position;
          if (!posId && position.verification?.scope === "position") return position;
          return { ...position, category: position.system_category, verification: null };
        });
        queryClient.setQueryData<MatchResponse>(["matches"], {
          ...previous,
          counts: recomputeCounts(nextJobs, previous.counts),
          jobs: nextJobs,
        });
      }
      if (previousDetail) {
        queryClient.setQueryData<JobDetail>(detailKey, {
          ...previousDetail,
          job_verification: posId ? previousDetail.job_verification : null,
          positions: previousDetail.positions.map((position) => {
            if (posId && position.id !== posId) return position;
            if (!posId && position.verification?.scope === "position") return position;
            return { ...position, category: position.system_category, verification: null };
          }),
        });
      }
      return { previous, previousDetail, detailKey };
    },
    onError: (_error, _input, context) => {
      if (context?.previous) queryClient.setQueryData(["matches"], context.previous);
      if (context?.previousDetail) queryClient.setQueryData(context.detailKey, context.previousDetail);
    },
    onSettled: (_data, _error, input) => {
      const keys = ["matches", `job:${input.jobId}`, "calendar", "notifications", "sources"];
      void Promise.all(keys.map((key) => queryClient.invalidateQueries({
        predicate: (query) => String(query.queryKey[0]).startsWith(key),
      }))).catch(() => undefined);
    },
  });
};
export const useAcknowledgeUpdate = () =>
  useApiMutation<number, unknown>((jobId) => ({ path: `/jobs/${jobId}/verification/acknowledge`, method: "POST" }), JOB_KEYS);
export const useRetryReading = () =>
  useApiMutation<number, { status: string; error?: string; ocr_confidence?: number | null }>(
    (jobId) => ({ path: `/jobs/${jobId}/ocr`, method: "POST" }), ["sources", ...JOB_KEYS],
  );
export const useAddEvent = () =>
  useApiMutation<{ jobId: number } & EventInput, unknown>(({ jobId, ...body }) => ({ path: `/jobs/${jobId}/events`, method: "POST", body }), JOB_KEYS);
export const useEditEvent = () =>
  useApiMutation<{ id: number } & EventInput, unknown>(({ id, ...body }) => ({ path: `/events/${id}`, method: "PATCH", body }), JOB_KEYS);
export const useDeleteEvent = () =>
  useApiMutation<number, unknown>((id) => ({ path: `/events/${id}`, method: "DELETE" }), JOB_KEYS);
export const useVerifyEvent = () =>
  useApiMutation<number, unknown>((id) => ({ path: `/events/${id}/verify`, method: "POST" }), JOB_KEYS);
export const useSaveTask = () =>
  useApiMutation<TaskInput & { id?: number }, Task>(
    ({ id, ...body }) => ({ path: id ? `/tasks/${id}` : "/tasks", method: id ? "PATCH" : "POST", body }), ["tasks", "calendar", "notifications"],
  );
export const useCompleteTask = () =>
  useApiMutation<{ id: number; day: string; done: boolean }, Task>(
    ({ id, ...body }) => ({ path: `/tasks/${id}/complete`, method: "POST", body }), ["tasks", "calendar", "notifications"],
  );
export const useDeleteTask = () =>
  useApiMutation<number, unknown>((id) => ({ path: `/tasks/${id}`, method: "DELETE" }), ["tasks", "calendar", "notifications"]);
export const useReadNotification = () =>
  useApiMutation<number, unknown>((id) => ({ path: `/notifications/${id}/read`, method: "POST" }), ["notifications"]);
export const useReadAllNotifications = () =>
  useApiMutation<void, unknown>(() => ({ path: "/notifications/read-all", method: "POST" }), ["notifications"]);
export const useSaveNotificationSettings = () =>
  useApiMutation<NotificationSettings, NotificationSettings>(
    (body) => ({ path: "/notifications/settings", method: "PUT", body }), ["notification-settings", "notifications"],
  );
export const useTestNotification = () =>
  useApiMutation<void, { channels: Record<string, string> }>(() => ({ path: "/notifications/test", method: "POST" }), []);

const RESULT_KEYS = ["results", "job:", "calendar", "notifications"];

export const useResults = () => useApiQuery<ResultsOverview>("results", "/results");
export const useYlsy = () => useApiQuery<YlsyOverview>("ylsy", "/ylsy");
export const useAccount = () =>
  useApiQuery<AccountOverview>("account", "/account/kariyer-kapisi", {
    refetchInterval: (query) => ((query.state.data as AccountOverview | undefined)?.running ? 2_000 : false),
  });
export const useDecideResult = () =>
  useApiMutation<{ id: number; decision: "" | "confirmed" | "rejected" }, unknown>(
    ({ id, decision }) => ({ path: `/results/${id}/decision`, method: "POST", body: { decision } }), RESULT_KEYS,
  );
export const useSetResultSource = () =>
  useApiMutation<{ jobId: number; url: string }, unknown>(({ jobId, url }) => ({ path: `/jobs/${jobId}/result-source`, method: "PUT", body: { url } }), RESULT_KEYS);
export const useCheckJobResults = () =>
  useApiMutation<number, unknown>((jobId) => ({ path: `/jobs/${jobId}/results/check`, method: "POST" }), RESULT_KEYS);
export const useYlsySync = () =>
  useApiMutation<void, unknown>(() => ({ path: "/ylsy/sync", method: "POST" }), ["ylsy", "notifications", "calendar"]);
export const useAccountImport = () =>
  useApiMutation<void, unknown>(() => ({ path: "/account/kariyer-kapisi/import", method: "POST" }), ["account"]);
export const useAccountPaste = () =>
  useApiMutation<{ section: "applications" | "cancelled" | "exams"; text: string }, unknown>(
    (body) => ({ path: "/account/kariyer-kapisi/paste", method: "POST", body }), ["account", "alerts", ...JOB_KEYS],
  );
export const useAcknowledgeAccount = () =>
  useApiMutation<number | null, unknown>(
    (recordId) => ({ path: `/account/applications/acknowledge${recordId === null ? "" : `?record_id=${recordId}`}`, method: "POST" }), ["account", "alerts"],
  );
export const useAlerts = () => useApiQuery<{ alerts: Alert[] }>("alerts", "/alerts", { refetchInterval: 5 * 60_000 });
export const useResultSeen = () =>
  useApiMutation<number, unknown>((jobId) => ({ path: `/jobs/${jobId}/result-seen`, method: "POST" }), ["alerts", "job:"]);

export const useSystemStatus = () => useApiQuery<SystemStatus>("system-status", "/system/status");
export const useDiagnose = () =>
  useApiMutation<void, DiagnoseReport>(() => ({ path: "/sources/diagnose", method: "POST" }), []);

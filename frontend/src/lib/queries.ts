import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query"
import { api } from "./api"
import type { ScrapeStatus, JobScrapeStatus, BreakerLens, LibraryWindow, LibraryPlatform, CreatorRef, CampaignDetail } from "./types"

// Query keys
export const keys = {
  campaigns: ["campaigns"] as const,
  // Split keys share the "campaigns" prefix so every existing
  // invalidateQueries({ queryKey: keys.campaigns }) call refetches
  // these too (React Query invalidation matches by prefix).
  campaignsActive: ["campaigns", "active"] as const,
  campaignsFinished: ["campaigns", "finished"] as const,
  campaign: (slug: string) => ["campaign", slug] as const,
  campaignLinks: (slug: string) => ["campaign", slug, "links"] as const,
  removedPosts: (slug: string) => ["campaign", slug, "removed-posts"] as const,
  cobrandStats: (slug: string) => ["campaign", slug, "cobrand"] as const,
  search: (q: string) => ["search", q] as const,
  creators: ["creators"] as const,
  creatorProfile: (username: string) => ["creators", username] as const,
  internalCreators: ["internal", "creators"] as const,
  internalResults: ["internal", "results"] as const,
  internalScrapeStatus: ["internal", "scrape-status"] as const,
  internalScrapeJob: (jobId: string) =>
    ["internal", "scrape-job", jobId] as const,
  internalCreator: (username: string) =>
    ["internal", "creator", username] as const,
  internalGroups: ["internal", "groups"] as const,
  internalGroup: (slug: string) => ["internal", "groups", slug] as const,
  // days is part of the key: omitting it made the stats period picker serve
  // the first-fetched window forever (cache hit on every range change).
  internalGroupStats: (slug: string, days: number) => ["internal", "groups", slug, "stats", days] as const,
  internalFreshness: ["internal", "freshness"] as const,
  inbox: (status?: string) => ["inbox", status ?? "all"] as const,
  paypal: (username: string) => ["paypal", username] as const,
  network: ["network"] as const,
  outreach: (slug: string) => ["outreach", slug] as const,
  outreachStatus: (slug: string) => ["outreach", slug, "status"] as const,
  trackers: ["trackers"] as const,
  trackerGroups: ["tracker-groups"] as const,
  shareTokens: ["share-tokens"] as const,
  scrapeTaskQueue: (params?: { campaign?: string; since?: string }) =>
    ["scrape-tasks", "queue", params?.campaign ?? "", params?.since ?? ""] as const,
  scrapeTaskHealth: ["scrape-tasks", "health"] as const,
}

// --- Campaigns ---

export function useCampaigns() {
  return useQuery({ queryKey: keys.campaigns, queryFn: api.getCampaigns })
}

// Split hooks for the campaigns list page: active is small and fast (~37
// rows, ~200ms), finished is the big slow set (~285 rows). Fetching them
// independently lets the page render the Active tab as soon as it lands
// instead of blocking on the slowest request.
export function useActiveCampaigns() {
  return useQuery({ queryKey: keys.campaignsActive, queryFn: api.getActiveCampaigns })
}

export function useFinishedCampaigns() {
  return useQuery({ queryKey: keys.campaignsFinished, queryFn: api.getFinishedCampaigns })
}

export function useCampaign(slug: string) {
  return useQuery({
    queryKey: keys.campaign(slug),
    queryFn: () => api.getCampaign(slug),
    enabled: !!slug,
  })
}

export function useCampaignLinks(slug: string) {
  return useQuery({
    queryKey: keys.campaignLinks(slug),
    queryFn: () => api.getCampaignLinks(slug),
    enabled: !!slug,
  })
}

export function useRemovedPosts(slug: string) {
  return useQuery({
    queryKey: keys.removedPosts(slug),
    queryFn: () => api.getRemovedPosts(slug),
    enabled: !!slug,
  })
}

export function useRestoreRemovedPost(slug: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (id: number) => api.restoreRemovedPost(slug, id),
    onSuccess: () => {
      // The campaign prefix covers the removed list, the link lists and the
      // campaign itself; the restored post is also back in the Scrape Tasks queue.
      qc.invalidateQueries({ queryKey: keys.campaign(slug) })
      qc.invalidateQueries({ queryKey: ["scrape-tasks", "queue"] })
    },
  })
}

export function useSearch(q: string) {
  return useQuery({
    queryKey: keys.search(q),
    queryFn: () => api.searchCampaigns(q),
    enabled: q.length > 0,
  })
}

export function useCreateCampaign() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: api.createCampaign,
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.campaigns }),
  })
}

export function useSetCreatorBrief(slug: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (brief: string) => api.setCreatorBrief(slug, brief),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.campaign(slug) }),
  })
}

export function useEditCampaign(slug: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (data: Record<string, unknown>) =>
      api.editCampaign(slug, data),
    onSuccess: async () => {
      await Promise.all([
        qc.invalidateQueries({ queryKey: keys.campaign(slug) }),
        qc.invalidateQueries({ queryKey: keys.campaigns }),
      ])
      void qc.invalidateQueries({ queryKey: ["popScore", slug] })
    },
  })
}

export function useSetCampaignSoundLink(slug: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (data: Parameters<typeof api.setCampaignSoundLink>[1]) =>
      api.setCampaignSoundLink(slug, data),
    onSuccess: (data) => {
      qc.setQueryData<CampaignDetail>(keys.campaign(slug), (campaign) =>
        campaign ? { ...campaign, official_sound: data.official_sound, sound_id: data.sound_id } : campaign)
      qc.invalidateQueries({ queryKey: keys.campaign(slug) })
      qc.invalidateQueries({ queryKey: keys.campaigns })
    },
  })
}

export function useRefreshStats(slug: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: () => api.refreshStats(slug),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.campaign(slug) })
      qc.invalidateQueries({ queryKey: keys.campaignLinks(slug) })
      qc.invalidateQueries({ queryKey: keys.campaigns })
    },
  })
}

// --- Creators ---

export function useAddCreator(slug: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (data: Parameters<typeof api.addCreator>[1]) =>
      api.addCreator(slug, data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.campaign(slug) })
      qc.invalidateQueries({ queryKey: keys.campaigns })
    },
  })
}

export function useEditCreator(slug: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({
      creator,
      data,
    }: {
      creator: CreatorRef
      data: Record<string, unknown>
    }) => api.editCreator(slug, creator, data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.campaign(slug) })
      qc.invalidateQueries({ queryKey: keys.campaigns })
    },
  })
}

export function useTogglePaid(slug: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (creator: CreatorRef) => api.togglePaid(slug, creator),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.campaign(slug) })
      qc.invalidateQueries({ queryKey: keys.campaigns })
    },
  })
}

export function useRemoveCreator(slug: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (creator: CreatorRef) => api.removeCreator(slug, creator),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.campaign(slug) })
      qc.invalidateQueries({ queryKey: keys.campaigns })
    },
  })
}

export function usePaypal(username: string) {
  return useQuery({
    queryKey: keys.paypal(username),
    queryFn: () => api.getPaypal(username),
    enabled: !!username,
  })
}

// --- Creator Database ---

export function useCreators() {
  return useQuery({ queryKey: keys.creators, queryFn: api.getCreators })
}

export function useCreatorProfile(username: string) {
  return useQuery({
    queryKey: keys.creatorProfile(username),
    queryFn: () => api.getCreatorProfile(username),
    enabled: !!username,
  })
}

export function useUpdateCreatorNiches(username: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (niches: string[]) => api.updateCreatorNiches(username, niches),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.creatorProfile(username) })
      qc.invalidateQueries({ queryKey: keys.creators })
    },
  })
}

// --- TidesTracker ---

export function useCreateTracker(slug: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: () => api.createTracker(slug),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.campaign(slug) })
      qc.invalidateQueries({ queryKey: keys.trackers })
    },
  })
}

export function useTrackers(includeArchived = false) {
  return useQuery({
    queryKey: [...keys.trackers, includeArchived ? "all" : "active"] as const,
    queryFn: () => api.listTrackers(includeArchived),
  })
}

export function useTrackerGroups() {
  return useQuery({ queryKey: keys.trackerGroups, queryFn: api.listTrackerGroups })
}

export function useCreateStandaloneTracker() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: api.createStandaloneTracker,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.trackers })
      qc.invalidateQueries({ queryKey: keys.trackerGroups })
    },
  })
}

export function useSetTrackerGroup() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ trackerId, groupId }: { trackerId: string; groupId: number | null }) =>
      api.setTrackerGroup(trackerId, groupId),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.trackers })
      qc.invalidateQueries({ queryKey: keys.trackerGroups })
    },
  })
}

export function useSetTrackerName() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ trackerId, name }: { trackerId: string; name: string | null }) =>
      api.setTrackerName(trackerId, name),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.trackers })
    },
  })
}

export function useSetTrackerCampaign() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({
      trackerId,
      campaignSlug,
    }: {
      trackerId: string
      campaignSlug: string | null
    }) => api.setTrackerCampaign(trackerId, campaignSlug),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.trackers })
    },
  })
}

export function useArchiveTracker() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (trackerId: string) => api.archiveTracker(trackerId),
    onSuccess: () => {
      // Invalidate both active and archived variants of the trackers query,
      // plus campaign detail (auto-suggestions surface archived trackers).
      qc.invalidateQueries({ queryKey: keys.trackers })
      qc.invalidateQueries({ queryKey: keys.campaigns })
      qc.invalidateQueries({ queryKey: keys.trackerGroups })
    },
  })
}

export function useRestoreTracker() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (trackerId: string) => api.restoreTracker(trackerId),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.trackers })
      qc.invalidateQueries({ queryKey: keys.campaigns })
      qc.invalidateQueries({ queryKey: keys.trackerGroups })
    },
  })
}

export function useCreateTrackerGroup() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: api.createTrackerGroup,
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.trackerGroups }),
  })
}

export function useDeleteTrackerGroup() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (id: number) => api.deleteTrackerGroup(id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.trackerGroups })
      qc.invalidateQueries({ queryKey: keys.trackers })
    },
  })
}

// --- Cobrand ---

export function useCobrandStats(slug: string, enabled = true) {
  return useQuery({
    queryKey: keys.cobrandStats(slug),
    queryFn: () => api.getCobrandStats(slug),
    enabled: enabled && !!slug,
    staleTime: 5 * 60 * 1000, // Cache for 5 minutes
    retry: false, // Don't retry if Cobrand link not set
  })
}

export function useSetCobrandLinks(slug: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (data: { share_url?: string; upload_url?: string }) =>
      api.setCobrandLinks(slug, data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.campaign(slug) })
      qc.invalidateQueries({ queryKey: keys.cobrandStats(slug) })
    },
  })
}

// --- Dashboard sent to point of contact ---

export function useSetDashboardSent(slug: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (sent: boolean) => api.setDashboardSent(slug, sent),
    // Optimistic: flip the campaign page immediately, roll back on failure.
    onMutate: async (sent: boolean) => {
      await qc.cancelQueries({ queryKey: keys.campaign(slug) })
      const previous = qc.getQueryData<CampaignDetail>(keys.campaign(slug))
      qc.setQueryData<CampaignDetail>(keys.campaign(slug), (c) =>
        c ? { ...c, dashboard_sent_at: sent ? new Date().toISOString() : "" } : c
      )
      return { previous }
    },
    onError: (_err, _sent, ctx) => {
      if (ctx?.previous) qc.setQueryData(keys.campaign(slug), ctx.previous)
    },
    onSuccess: (res) => {
      qc.setQueryData<CampaignDetail>(keys.campaign(slug), (c) =>
        c ? { ...c, dashboard_sent_at: res.dashboard_sent_at } : c
      )
      // Keep the campaigns list checkbox in sync.
      qc.invalidateQueries({ queryKey: keys.campaigns })
    },
  })
}

// --- Chartmetric pop score ---

export function usePopScore(slug: string) {
  return useQuery({
    queryKey: ["popScore", slug] as const,
    queryFn: () => api.getPopScore(slug),
    enabled: !!slug,
    staleTime: 30 * 60 * 1000, // Chartmetric updates popularity daily
    refetchInterval: 30 * 60 * 1000,
    refetchIntervalInBackground: false,
    retry: false,
  })
}

export function useSetPopScoreTrack(slug: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (link: string) => api.setPopScoreTrack(slug, link),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["popScore", slug] }),
  })
}

export function useOverridePopScore(slug: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (body: { metric: "streams" | "ugc"; date: string; action: "include" | "exclude" | "auto" }) => api.overridePopScore(slug, body),
    onSuccess: async () => { await qc.invalidateQueries({ queryKey: ["popScore", slug] }) },
  })
}

// --- Internal ---

export function useInternalCreators() {
  return useQuery({
    queryKey: keys.internalCreators,
    queryFn: api.getInternalCreators,
  })
}

export function useAddInternalCreators() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (username: string) => api.addInternalCreators(username),
    onSuccess: () =>
      qc.invalidateQueries({ queryKey: keys.internalCreators }),
  })
}

export function useRemoveInternalCreator() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (username: string) => api.removeInternalCreator(username),
    onSuccess: () =>
      qc.invalidateQueries({ queryKey: keys.internalCreators }),
  })
}

export function useTriggerInternalScrape() {
  return useMutation({
    mutationFn: (hours: number) => api.triggerInternalScrape(hours),
  })
}

export function useInternalScrapeStatus(enabled = false) {
  return useQuery({
    queryKey: keys.internalScrapeStatus,
    queryFn: api.getInternalScrapeStatus,
    enabled,
    refetchInterval: (query) => {
      const data = query.state.data
      // Keep polling while running OR while we haven't seen the done signal yet
      if (data?.running) return 2000
      if (enabled && !data?.done) return 2000
      return false
    },
  })
}

export function useInternalResults() {
  return useQuery({
    queryKey: keys.internalResults,
    queryFn: api.getInternalResults,
  })
}

export function useInternalCreator(username: string) {
  return useQuery({
    queryKey: keys.internalCreator(username),
    queryFn: () => api.getInternalCreator(username),
    enabled: !!username,
  })
}

export function useInternalGroups() {
  return useQuery({
    queryKey: keys.internalGroups,
    queryFn: api.getInternalGroups,
  })
}

export function useInternalGroup(slug: string) {
  return useQuery({
    queryKey: keys.internalGroup(slug),
    queryFn: () => api.getInternalGroup(slug),
    enabled: !!slug,
  })
}

export function useInternalGroupStats(slug: string, days = 30) {
  return useQuery({
    queryKey: keys.internalGroupStats(slug, days),
    queryFn: () => api.getInternalGroupStats(slug, days),
    enabled: !!slug,
  })
}

export function useCreateInternalGroup() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (data: { slug: string; title: string; kind: string }) => {
      const res = await fetch("/api/internal/groups", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      })
      if (!res.ok) {
        const body = await res.json().catch(() => ({}))
        throw new Error(body.error || `Create failed (${res.status})`)
      }
      return res.json()
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.internalGroups }),
  })
}

export function useDeleteInternalGroup() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (id: number) => {
      const res = await fetch(`/api/internal/groups/${id}`, { method: "DELETE" })
      if (!res.ok) {
        const body = await res.json().catch(() => ({}))
        throw new Error(body.error || `Delete failed (${res.status})`)
      }
      return res.json()
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.internalGroups }),
  })
}


export function useInternalFreshness() {
  return useQuery({
    queryKey: keys.internalFreshness,
    queryFn: () => api.getInternalFreshness(),
    staleTime: 60_000,
  })
}

export function useTriggerGroupScrape() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (params: {
      hours?: number
      group?: string
      username?: string
      start_date?: string
      end_date?: string
    }) => api.triggerInternalScrapeAdvanced(params),
    onMutate: () => {
      // Clear any stale "done" state from a previous scrape so the
      // status query starts polling again and ScrapeProgress doesn't
      // immediately fire its completion handler against old data.
      qc.setQueryData<ScrapeStatus>(keys.internalScrapeStatus, {
        running: true,
        done: false,
        progress: "Starting...",
        accounts_total: 0,
        accounts_completed: 0,
        accounts_failed: 0,
        videos_so_far: 0,
        current_accounts: [],
        log: [],
      })
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.internalScrapeStatus })
    },
  })
}

// --- RTA-16: Per-group scrape trigger + per-job status polling ---

/** Trigger a scrape for a single group via the RTA-16 endpoint.
 * Returns { job_id, started_at, debounced? }.
 * Debounced=true means the backend returned an existing in-flight job
 * for the same group; callers should poll that job_id, not treat it
 * as an error. */
export function useStartInternalScrape() {
  return useMutation({
    mutationFn: (params: { group: string; hours?: number }) =>
      api.startInternalScrape(params),
  })
}

/** Poll the per-job scrape status every 2s until state !== "running".
 * Pass jobId = null/undefined to disable. On completion, the caller
 * is responsible for invalidating results queries and showing toasts. */
export function useInternalScrapeJobStatus(jobId: string | null | undefined) {
  return useQuery<JobScrapeStatus>({
    queryKey: keys.internalScrapeJob(jobId ?? ""),
    queryFn: () => api.getInternalScrapeJobStatus(jobId as string),
    enabled: !!jobId,
    refetchInterval: (query) => {
      // Stop polling as soon as we see a terminal state.
      const state = query.state.data?.state
      if (state === "done" || state === "error") return false
      return 2000
    },
    // Avoid showing stale "done" snapshots from a previous job_id under
    // the same key shape; keys are job-id-scoped so this is belt-and-
    // suspenders.
    staleTime: 0,
    refetchOnWindowFocus: false,
  })
}

// --- Inbox ---

export function useInbox(status?: string) {
  return useQuery({
    queryKey: keys.inbox(status),
    queryFn: () => api.getInbox(status),
  })
}

export function useApproveInbox() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({
      id,
      data,
    }: {
      id: string
      data: Parameters<typeof api.approveInbox>[1]
    }) => api.approveInbox(id, data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["inbox"] })
      qc.invalidateQueries({ queryKey: ["campaigns"] })
      qc.invalidateQueries({ queryKey: ["campaign"] })
    },
  })
}

export function useDismissInbox() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (id: string) => api.dismissInbox(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["inbox"] }),
  })
}

// --- Notion ---

export function useSyncNotion() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: api.syncNotion,
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.campaigns }),
  })
}

// --- Network ---

export function useNetwork() {
  return useQuery({ queryKey: keys.network, queryFn: api.getNetwork })
}

export function useAddNetworkCreator() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (data: Record<string, unknown>) => api.addNetworkCreator(data),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.network }),
  })
}

export function useEditNetworkCreator() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ username, data }: { username: string; data: Record<string, unknown> }) =>
      api.editNetworkCreator(username, data),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.network }),
  })
}

export function useRemoveNetworkCreator() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (username: string) => api.removeNetworkCreator(username),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.network }),
  })
}

// --- Outreach ---

export function useOutreach(slug: string) {
  return useQuery({
    queryKey: keys.outreach(slug),
    queryFn: () => api.getOutreach(slug),
    enabled: !!slug,
  })
}

export function useAddToOutreach(slug: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (creators: Array<{ username: string; rate: number; posts: number }>) =>
      api.addToOutreach(slug, creators),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.outreach(slug) }),
  })
}

export function useRemoveFromOutreach(slug: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (username: string) => api.removeFromOutreach(slug, username),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.outreach(slug) }),
  })
}

export function useMarkOutreachSent(slug: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (data: { usernames: string[]; message_template: string }) =>
      api.markOutreachSent(slug, data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.outreach(slug) })
      qc.invalidateQueries({ queryKey: keys.outreachStatus(slug) })
    },
  })
}

export function useOutreachStatus(slug: string, enabled = false) {
  return useQuery({
    queryKey: keys.outreachStatus(slug),
    queryFn: () => api.getOutreachStatus(slug),
    enabled: enabled && !!slug,
    refetchInterval: enabled ? 10000 : false,
  })
}

export function useConfirmOutreach(slug: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (username: string) => api.confirmOutreach(slug, username),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.outreach(slug) })
      qc.invalidateQueries({ queryKey: keys.outreachStatus(slug) })
      qc.invalidateQueries({ queryKey: keys.campaign(slug) })
      qc.invalidateQueries({ queryKey: keys.campaigns })
    },
  })
}

// --- Share Tokens ---

export function useCreateShareToken(slug: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (data: { label?: string; expires_days?: number }) =>
      api.createShareToken(slug, data),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.shareTokens }),
  })
}

export function useShareTokens() {
  return useQuery({
    queryKey: keys.shareTokens,
    queryFn: api.listShareTokens,
  })
}

export function useRevokeShareToken() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (token: string) => api.revokeShareToken(token),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.shareTokens }),
  })
}

// --- Scrape Tasks ---

export function useScrapeTaskQueue(params?: { campaign?: string; since?: string; limit?: number }) {
  return useQuery({
    queryKey: keys.scrapeTaskQueue(params),
    queryFn: () => api.getScrapeTaskQueue(params),
    refetchOnWindowFocus: true,
    staleTime: 30_000,
  })
}

export function useScrapeTaskHealth() {
  return useQuery({
    queryKey: keys.scrapeTaskHealth,
    queryFn: api.getScrapeTaskHealth,
    refetchInterval: 60_000,
    refetchOnWindowFocus: true,
  })
}

export function useMarkVideosTracked() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ ids, tracked_by }: { ids: number[]; tracked_by?: string }) =>
      api.markVideosTracked(ids, tracked_by),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["scrape-tasks"] })
    },
  })
}

export function useUnmarkVideosTracked() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (ids: number[]) => api.unmarkVideosTracked(ids),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["scrape-tasks"] })
    },
  })
}

export function useMarkCampaignTracked() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ slug, tracked_by }: { slug: string; tracked_by?: string }) =>
      api.markCampaignTracked(slug, tracked_by),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["scrape-tasks"] })
    },
  })
}

export function useDismissVideos() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({
      ids,
      dismissed_by,
      reason,
    }: {
      ids: number[]
      dismissed_by?: string
      reason?: string
    }) => api.dismissVideos(ids, { dismissed_by, reason }),
    onSuccess: () => {
      // Dismissing affects campaign totals + creator aggregates too, so
      // invalidate the broader caches not just scrape-tasks.
      qc.invalidateQueries({ queryKey: ["scrape-tasks"] })
      qc.invalidateQueries({ queryKey: ["campaign"] })
      qc.invalidateQueries({ queryKey: keys.campaigns })
      qc.invalidateQueries({ queryKey: keys.creators })
    },
  })
}

export function useUndismissVideos() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (ids: number[]) => api.undismissVideos(ids),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["scrape-tasks"] })
      qc.invalidateQueries({ queryKey: ["campaign"] })
      qc.invalidateQueries({ queryKey: keys.campaigns })
      qc.invalidateQueries({ queryKey: keys.creators })
    },
  })
}

export function useTriggerCron() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (job_type: "campaign_refresh" | "internal_scrape") =>
      api.triggerCron(job_type),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["scrape-tasks"] })
    },
  })
}

// ---- Creator Intelligence ----
export function useBreakers(lens: BreakerLens = "balanced", minPosts = 5) {
  return useQuery({
    queryKey: ["intelligence", "breakers", lens, minPosts],
    queryFn: () => api.getBreakers(lens, 100, minPosts),
    staleTime: 5 * 60 * 1000,
  })
}

export function useCreatorIntel(account: string | null) {
  return useQuery({
    queryKey: ["intelligence", "creator", account],
    queryFn: () => api.getCreatorIntel(account as string),
    enabled: !!account,
    staleTime: 5 * 60 * 1000,
  })
}

// Cobrand outcome enrichment — slower (network calls to Cobrand), loaded
// on demand when the user opens a creator dossier.
export function useCreatorOutcomes(account: string | null, enabled: boolean) {
  return useQuery({
    queryKey: ["intelligence", "creator", account, "outcomes"],
    queryFn: () => api.getCreatorIntel(account as string, true),
    enabled: !!account && enabled,
    staleTime: 10 * 60 * 1000,
  })
}

// Sound-fit — the sound-first entry point.
export function useSounds() {
  return useQuery({
    queryKey: ["intelligence", "sounds"],
    queryFn: () => api.getSounds(),
    staleTime: 10 * 60 * 1000,
  })
}

export function useSoundFit(soundId: string | null, campaignSlug?: string, limit?: number) {
  return useQuery({
    queryKey: ["intelligence", "sound-fit", soundId, campaignSlug ?? null, limit ?? 40],
    queryFn: () => api.getSoundFit(soundId as string, campaignSlug, limit),
    enabled: !!soundId,
    staleTime: 5 * 60 * 1000,
  })
}

// Client-facing campaign report (CAMP-84)
export function useCampaignReport(slug: string) {
  return useQuery({
    queryKey: ["campaign", slug, "report"],
    queryFn: () => api.getCampaignReport(slug),
    enabled: !!slug,
    staleTime: 5 * 60 * 1000,
  })
}

// Re-book suggestions (CAMP-87)
export function useRebookSuggestions() {
  return useQuery({
    queryKey: ["intelligence", "rebook"],
    queryFn: () => api.getRebookSuggestions(),
    staleTime: 5 * 60 * 1000,
  })
}

// Attribution rollups (CAMP-34 / CAMP-38)
export function useLabelStats(days = 3650) {
  return useQuery({ queryKey: ["internal", "labels", days], queryFn: () => api.getLabelStats(days), staleTime: 5 * 60 * 1000 })
}
export function usePosters(days = 3650) {
  return useQuery({ queryKey: ["internal", "posters", days], queryFn: () => api.getPosters(days), staleTime: 5 * 60 * 1000 })
}
export function useBookers(days = 3650) {
  return useQuery({ queryKey: ["internal", "bookers", days], queryFn: () => api.getBookers(days), staleTime: 5 * 60 * 1000 })
}
export function useBookerStats(slug: string | null, days = 3650) {
  return useQuery({ queryKey: ["internal", "booker", slug, days], queryFn: () => api.getBookerStats(slug as string, days), enabled: !!slug, staleTime: 5 * 60 * 1000 })
}

// Per-creator unified rollup (CAMP-34 endpoint #1)
export function useCreatorRollup(username: string | null, days = 90) {
  return useQuery({
    queryKey: ["creator", username, "rollup", days],
    queryFn: () => api.getCreatorRollup(username as string, days),
    enabled: !!username,
    staleTime: 5 * 60 * 1000,
  })
}

// On-demand scrape trigger (CAMP-24/22) — fires + polls the job
export function useTriggerScrape() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (body: { all_active?: boolean; campaign_id?: string }) =>
      api.triggerScrape(body),
    onSuccess: () => {
      // refresh the queue + health after a scrape kicks off
      qc.invalidateQueries({ queryKey: ["scrape-tasks"] })
    },
  })
}

// Poll a scrape trigger job's live progress (CAMP-21). Polls every 1.5s
// while a job_id is set and the job is still running.
export function useScrapeJobStatus(jobId: string | null) {
  return useQuery({
    queryKey: ["scrape-tasks", "trigger-status", jobId],
    queryFn: () => api.scrapeTriggerStatus(jobId as string),
    enabled: !!jobId,
    refetchInterval: (q) => {
      const s = q.state.data?.state
      return s === "running" ? 1500 : false
    },
  })
}

// ── Creator Library ────────────────────────────────────────────────────
// Every mutation invalidates the roster; tagging also invalidates the
// vocabulary so usage counts in the picker stay honest.

export const libraryKeys = {
  all: ["library"] as const,
  creators: (window: LibraryWindow, platform?: LibraryPlatform) => platform
    ? ["library", "creators", window, platform] as const
    : ["library", "creators", window] as const,
  niches: ["library", "niches"] as const,
  rate: (username: string, platform?: LibraryPlatform) => platform
    ? ["library", "rate", username, platform] as const
    : ["library", "rate", username] as const,
}

export function useLibrary(window: LibraryWindow = "w60", platform?: LibraryPlatform) {
  return useQuery({
    queryKey: libraryKeys.creators(window, platform),
    queryFn: () => api.getLibrary(window, platform),
    // Windows are cheap to switch between and the payload is a few hundred
    // rows; keeping previous data avoids a full-page spinner on every toggle.
    // Rates from another platform must never stand in while this one loads.
    placeholderData: (prev, previousQuery) => previousQuery?.queryKey[3] === platform ? prev : undefined,
  })
}

export function useNiches() {
  return useQuery({
    queryKey: libraryKeys.niches,
    queryFn: () => api.getNiches(),
  })
}

export function useLibraryRate(username: string, enabled = true, platform?: LibraryPlatform) {
  return useQuery({
    queryKey: libraryKeys.rate(username, platform),
    queryFn: () => api.getLibraryRate(username, platform),
    enabled: enabled && Boolean(username),
  })
}

function useLibraryMutation<TArgs, TResult>(
  fn: (args: TArgs) => Promise<TResult>,
  opts: { touchesNiches?: boolean } = {}
) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: fn,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: libraryKeys.all })
      if (opts.touchesNiches) {
        qc.invalidateQueries({ queryKey: libraryKeys.niches })
      }
    },
  })
}

export function useAddLibraryCreator() {
  return useLibraryMutation(
    (data: Parameters<typeof api.addLibraryCreator>[0]) =>
      api.addLibraryCreator(data),
    { touchesNiches: true }
  )
}

export function useUpdateLibraryCreator() {
  return useLibraryMutation(
    (args: {
      username: string
      data: Parameters<typeof api.updateLibraryCreator>[1]
    }) => api.updateLibraryCreator(args.username, args.data)
  )
}

export function useSetLibraryNiches() {
  return useLibraryMutation(
    (args: { username: string; niches: string[] }) =>
      api.setLibraryNiches(args.username, args.niches),
    { touchesNiches: true }
  )
}

export function useCreateNiche() {
  return useLibraryMutation((name: string) => api.createNiche(name), {
    touchesNiches: true,
  })
}

export function useRenameNiche() {
  return useLibraryMutation(
    (args: { id: number; name: string }) => api.renameNiche(args.id, args.name),
    { touchesNiches: true }
  )
}

export function useDeleteNiche() {
  return useLibraryMutation((id: number) => api.deleteNiche(id), {
    touchesNiches: true,
  })
}

export function useMergeNiche() {
  return useLibraryMutation(
    (args: { id: number; into: number }) => api.mergeNiche(args.id, args.into),
    { touchesNiches: true }
  )
}

export function useApplyNiche() {
  return useLibraryMutation(
    (args: { id: number; usernames: string[] }) =>
      api.applyNiche(args.id, args.usernames),
    { touchesNiches: true }
  )
}

/** Kicks off the refresh (202) and polls until the server reports it done,
 *  then invalidates the roster so the new numbers appear. */
export function useRefreshLibraryStats() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async () => {
      await api.refreshLibraryStats()
      // Poll for up to 5 minutes. The walk is a few hundred trackers and
      // finishes in well under a minute, but a slow tracker shouldn't make
      // the UI claim failure while the job is still working.
      const deadline = Date.now() + 5 * 60_000
      while (Date.now() < deadline) {
        await new Promise((r) => setTimeout(r, 4000))
        const status = await api.getLibraryRefreshStatus()
        if (!status.running) {
          if (status.error) throw new Error(status.error)
          return status.last
        }
      }
      throw new Error("Refresh is taking longer than expected — check back shortly")
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: libraryKeys.all }),
  })
}

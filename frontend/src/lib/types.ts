// Controlled vocabulary for creator niches.
// Extend this list to add new niches — the UI derives its picker options from here.
export const NICHE_VOCAB = [
  "trucks",
  "country face",
  "anime",
  "movie edits",
  "naturetok",
] as const

export type Niche = typeof NICHE_VOCAB[number]

// Campaign types
export interface CampaignBudget {
  total: number
  booked: number
  paid: number
  left: number
  pct: number
}

export interface CampaignStats {
  /** Posts actually collected — from the Tides Tracker where there is one,
   *  otherwise the scraper's per-creator counts. */
  live_posts: number
  /** Posts booked across active creators: the delivery denominator. */
  posts_expected: number
  total_views: number
  cpm: number | null
}

export interface CampaignSummary {
  slug: string
  title: string
  artist: string
  song: string
  start_date: string
  end_date: string
  end_date_auto?: boolean
  completion_status: "none" | "booked" | "completed"
  // ISO timestamp the client dashboard went to the point of contact; "" = not yet.
  dashboard_sent_at?: string
  budget: CampaignBudget
  stats: CampaignStats
  creator_count: number
}

export interface Creator {
  username: string
  posts_owed: number
  posts_done: number
  posts_matched: number
  total_rate: number
  per_post_rate: number
  paypal_email: string
  paid: string
  payment_date: string
  platform: string
  added_date: string
  status: string
  notes: string
  niches: string[]
  account_check?: AccountCheck | null
}

export interface AccountCheck {
  label: string
  message: string
  current_handle: string
  last_ok_at: string | null
}

export interface CampaignDetail {
  slug: string
  title: string
  artist: string
  song: string
  sound_id: string
  official_sound: string
  tt_artist_label: string
  tt_track_name: string
  additional_sounds: string[]
  creator_brief?: string
  cobrand_link: string
  cobrand_share_url: string
  cobrand_upload_url: string
  start_date: string
  end_date: string
  end_date_auto?: boolean
  budget: CampaignBudget
  stats: CampaignStats
  creators: Creator[]
  matched_videos: MatchedVideo[]
  platform: string
  status: string
  source: string
  label: string
  round: string
  campaign_stage: string
  project_lead: string[]
  client_email: string
  platform_split: Record<string, number>
  content_types: string[]
  tracker_campaign_id?: string
  tracker_url?: string
  // ISO timestamp the client dashboard went to the point of contact; "" = not yet.
  dashboard_sent_at?: string
}

// A post taken out of this campaign's tracker. It stays out until restored.
export interface RemovedPost {
  id: number
  platform: string
  post_id: string
  url: string
  removed_at: string
  removed_by: string
  reason: string
}

export interface MatchedVideo {
  id?: number
  url: string
  song: string
  artist: string
  account: string
  views: number
  likes: number
  upload_date: string
  timestamp: string
  music_id: string
  platform: string
  extracted_sound_id: string
  extracted_song_title: string
  dismissed_at?: string
  dismissed_by?: string
  dismissed_reason?: string
}

// Cobrand types
export interface CobrandSound {
  id_platform: string
  platform: string
  title: string
}

export interface CobrandActivation {
  id: string
  name: string
  artist_name: string
  artist_image_url: string
  social_sounds: CobrandSound[]
  created_at: string
  draft_submission_due_at: string | null
  final_submission_due_at: string | null
  tags: string[]
}

export interface CobrandStats {
  promotion_id: string
  name: string
  status: string
  live_submission_count: number
  draft_submission_count: number
  comment_count: number
  activation_count: number
  created_at: string
  activations: CobrandActivation[]
}

// Internal TikTok types
export interface InternalCreator {
  username: string
  total_videos: number
  total_views: number
}

export interface InternalGroup {
  id: number
  slug: string
  title: string
  kind: string
  sort_order: number
  member_count: number
  tracker_id: string
  created_at: string
}

export interface InternalGroupDetail extends InternalGroup {
  members: string[]
}

export interface InternalGroupStats {
  group: InternalGroup
  days: number
  total_posts: number
  total_views: number
  total_likes: number
  creators: { username: string; posts: number; views: number; likes: number }[]
  top_songs: { song: string; artist: string; posts: number; views: number }[]
}

export interface InternalVideo {
  url: string
  song: string
  artist: string
  account: string
  views: number
  likes: number
  upload_date: string
}

export interface InternalSongResult {
  key: string
  song: string
  artist: string
  total_views: number
  total_likes: number
  accounts: string[]
  videos: InternalVideo[]
}

export interface InternalScrapeResults {
  scraped_at: string
  hours: number
  start_dt: string
  end_dt: string
  accounts_total: number
  accounts_successful: number
  accounts_failed: number
  total_videos: number
  total_videos_unfiltered: number
  unique_songs: number
  songs: InternalSongResult[]
}

export interface ScrapeAccountLog {
  username: string
  status: "ok" | "failed"
  video_count: number
  error?: string
}

export interface ScrapeStatus {
  running: boolean
  progress: string
  done: boolean
  accounts_total: number
  accounts_completed: number
  accounts_failed: number
  videos_so_far: number
  current_accounts: string[]
  log: ScrapeAccountLog[]
}

// --- Per-group scrape trigger (RTA-16: POST /api/internal/scrape/start) ---

export interface ScrapeStartResponse {
  job_id: string
  started_at: string
  /** Present (and true) when the backend returned an already-running job
   * for this group instead of starting a new one. */
  debounced?: boolean
}

export type JobScrapeState = "running" | "done" | "error"

export interface JobScrapeProgress {
  /** Accounts completed so far. */
  n: number
  /** Total accounts in this job. */
  m: number
}

export interface JobScrapeStatus {
  state: JobScrapeState
  progress: JobScrapeProgress
  last_log: string
  /** Populated only when state === "error". */
  error?: string | null
  /** Echoed by the backend snapshot for client-side display. */
  job_id?: string
  group?: string
  started_at?: string
}

// Inbox types
export interface InboxCreator {
  username: string
  posts_owed: number
  total_rate: number
  paypal_email?: string
  paid?: string
  notes?: string
}

export interface InboxItem {
  id: string
  created_at: string
  status: string
  source: string
  raw_message: string
  campaign_name: string
  campaign_slug: string
  campaign_suggested: boolean
  creators: InboxCreator[]
  notes: string
  approved_at?: string
  dismissed_at?: string
  creators_added?: string[]
}

// Creator Database types
export interface CreatorProfile {
  username: string
  platform: string
  paypal_email: string
  niches: string[]
  stats: {
    campaigns_count: number
    total_posts_owed: number
    total_posts_done: number
    total_spend: number
    total_payout: number
    total_views: number
    total_likes: number
    avg_cpm: number | null
  }
  campaigns: CreatorCampaignEntry[]
  videos: CreatorVideo[]
}

export interface CreatorCampaignEntry {
  slug: string
  title: string
  artist: string
  song: string
  posts_owed: number
  posts_done: number
  total_rate: number
  paid: string
  payment_date: string
  status: string
  notes: string
}

export interface CreatorVideo {
  url: string
  campaign_slug: string
  campaign_title: string
  views: number
  likes: number
  upload_date: string
}

/** Most recent booking with a real rate for a creator, used to pre-fill the add form. */
export interface LastRate {
  platform?: string
  total_rate: number
  posts_owed: number
  campaign: string
  added_date: string
}

export interface CreatorSummary {
  username: string
  campaigns_count: number
  total_posts_owed: number
  total_posts_done: number
  total_spend: number
  total_payout: number
  total_views: number
  avg_cpm: number | null
  avg_recent_views: number | null
  platform: string
  paypal_email: string
  niches: string[]
}

// Network & Outreach types
export interface NetworkCreator {
  username: string
  platform: string
  default_rate: number
  default_posts: number
  paypal_email: string
  niches: string[]
  notes: string
  added_at: string
  in_outreach?: boolean
}

export interface OutreachMessage {
  id: number
  campaign_id: number
  username: string
  rate_offered: number
  posts_offered: number
  message_text: string
  status: "draft" | "sending" | "sent" | "unknown" | "responded" | "accepted" | "declined" | "expired" | "posted" | "verified"
  sent_at: string
  responded_at: string
  reply_text: string
  notes: string
}

export interface OutreachResponse {
  campaign: Record<string, unknown>
  messages: OutreachMessage[]
  network_creators: NetworkCreator[]
  templates: Record<string, string>
}

export interface OutreachStatusResponse {
  messages: OutreachMessage[]
  counts: Record<string, number>
}

// Public Dashboard types
export interface PublicStats {
  total_views: number
  total_likes: number
  total_shares: number
  total_comments: number
  engagement_pct: number
  live_post_count: number
}

export interface PublicCreator {
  username: string
  profile_pic_url: string
  posts_done: number
  total_views: number
}

export interface PublicPost {
  url: string
  thumbnail_url: string
  account: string
  views: number
  likes: number
  shares: number
  comments: number
  upload_date: string
  platform: string
  round: string
}

export interface StatsHistoryPoint {
  date: string
  views: number
  likes: number
  posts: number
}

export interface PublicDashboardData {
  title: string
  artist: string
  song: string
  created_at: string
  rounds: string[]
  stats: PublicStats
  creators: PublicCreator[]
  posts: PublicPost[]
  stats_history: StatsHistoryPoint[]
}

export interface ShareToken {
  id: number
  campaign_id: number | null
  token: string
  label: string
  campaign_slugs: string[]
  round_filter: string
  created_at: string
  expires_at: string | null
  is_active: boolean
  last_accessed: string | null
  access_count: number
}

// API response wrappers
export interface ApiOk {
  ok: boolean
  message: string
}

export interface SearchResult {
  query: string
  results: CampaignSummary[]
}

export interface BudgetResponse {
  title: string
  slug: string
  budget_total: number
  budget_booked: number
  budget_paid: number
  budget_remaining: number
  budget_pct_used: number
  message: string
}

// TidesTrackers
export interface TrackerGroup {
  id: number
  slug: string
  title: string
  sort_order: number
  created_at: string
  tracker_count: number
}

export interface TrackerClient {
  id: string
  name: string
  slug: string
}

export interface TrackerCampaignRef {
  slug: string
  title: string
}

export interface Tracker {
  id: string                       // TidesTracker UUID
  name: string                     // local override if set, else original
  original_name: string            // raw name from TidesTracker
  slug: string
  cobrand_share_url: string
  tracker_url: string
  is_active: boolean
  created_at: string
  client: TrackerClient | null
  group_id: number | null          // local overlay
  campaign_slug: string | null     // local overlay
  campaign: TrackerCampaignRef | null
  // Sound-ID auto-suggestions: campaigns whose sound_ids overlap with
  // this tracker's. UI surfaces these so the user can one-click link.
  auto_suggested_campaigns: TrackerCampaignSuggestion[]
  // ISO timestamp set when a tracker has been soft-deleted (archived).
  // Archived trackers are hidden from the default list and from
  // campaign→tracker dropdowns but can be restored.
  archived_at: string | null
}

export interface TrackerCampaignSuggestion {
  slug: string
  title: string
  matched_sound_ids: string[]
}

// Scrape Tasks tab — the dedicated tracking workflow
export interface ScrapeTaskVideo {
  id: number
  url: string
  account: string
  views: number
  likes: number
  song: string
  match_strategy: string
  extracted_sound_id: string
  first_seen_at: string
  timestamp: string
  upload_date: string
}

export interface ScrapeTaskCampaign {
  slug: string
  title: string
  artist: string
  song: string
  match_strategy: "fuzzy" | "strict"
  completion_status: "none" | "booked" | "completed"
  round: string
  untracked_count: number
  videos: ScrapeTaskVideo[]
}

export interface ScrapeTaskQueue {
  total_untracked: number
  campaigns: ScrapeTaskCampaign[]
}

export interface ScrapeTaskHealthRun {
  id: number
  status: string
  started_at: string
  finished_at: string
  degraded: boolean
  campaigns_refreshed: number
  total_new_matches: number
  empty_creator_rate: number
}

export interface ScrapeTaskHealth {
  last_run: {
    id?: number
    job_type?: string
    status?: string
    started_at?: string
    finished_at?: string
    summary?: Record<string, unknown>
  } | null
  history: ScrapeTaskHealthRun[]
}

// ---- Creator Intelligence (sound-breaking analytics) ----
export type BreakerLens = "ceiling" | "volume" | "balanced"

export interface BreakerRow {
  account: string
  posts: number
  avg_views: number
  median_views: number
  peak_views: number
  viral_rate: number
  millionaires: number
  distinct_sounds: number
  total_views: number
  score_ceiling: number
  score_volume: number
  score_balanced: number
}

export interface BreakerResponse {
  lens: BreakerLens
  count: number
  min_posts: number
  breakers: BreakerRow[]
}

export type SoundTiming = "scout" | "early" | "mid" | "late" | "unknown"

export interface CreatorSound {
  sound_id: string
  sound_title: string
  artist: string
  campaign_slug: string
  posts: number
  total_views: number
  peak_views: number
  days_after_start: number | null
  timing: SoundTiming
}

export interface ViewBand {
  band: string
  count: number
}

export interface CreatorOutcomes {
  views: number
  likes: number
  comments: number
  shares: number
  posts: number
  campaigns: number
  follower_count: number
  shares_per_1k_followers: number
  avatar_url?: string
  engagement_rate: number
  outcome_score: number
}

export interface CreatorDrilldown {
  account: string
  posts: number
  avg_views: number
  median_views: number
  peak_views: number
  viral_rate: number
  millionaires: number
  distinct_sounds: number
  early_adopter_rate: number
  sounds: CreatorSound[]
  view_distribution: ViewBand[]
  score_balanced: number
  outcomes: CreatorOutcomes | null
}

// ---- Sound-fit (rank creators for a specific sound) ----
export type SoundFreshness = "fresh" | "warm" | "saturated"

export interface TargetSound {
  sound_id: string
  artist: string
  song: string
  campaign_slug: string
  round?: string
  start_date?: string
  post_count: number
  freshness: SoundFreshness
}

export interface SoundFitCreator {
  account: string
  fit_score: number
  breaker_score: number
  viral_rate: number
  avg_views: number
  millionaires: number
  distinct_sounds: number
  on_sound_avg: number | null
  posted_this_sound: boolean
  posted_this_artist: boolean
  reasons: string[]
}

export interface SoundFitResponse {
  sound_id: string
  artist: string
  song: string
  campaign_slug: string
  creators: SoundFitCreator[]
}

// ---- Campaign Report (client-facing, CAMP-84) ----
export interface ReportTopPost {
  url: string
  account: string
  views: number
  likes: number
  upload_date: string
  cover_url?: string
}

export interface ReportCreatorRow {
  username: string
  posts: number
  views: number
  likes: number
  shares: number
  comments: number
}

export interface CampaignReport {
  slug: string
  title: string
  artist: string
  song: string
  start_date: string
  headline: {
    total_views: number
    total_likes: number
    post_count: number
    creator_count: number
  }
  top_posts: ReportTopPost[]
  creators: ReportCreatorRow[]
  source: string
  stale_since: string
}

// Re-book suggestions (CAMP-87)
export interface RebookSuggestion {
  account: string
  breaker_score: number
  viral_rate: number
  avg_views: number
  millionaires: number
  campaigns_booked: number
  posts_owed: number
  posts_done: number
  repeat_rate: number
  days_since_booked: number | null
  opportunity_score: number
}

// ---- Attribution rollups (CAMP-38 labels + CAMP-34 bookers) ----
export interface LabelTopAccount {
  account: string
  views: number
  likes: number
  posts: number
}
export interface LabelStats {
  label: string
  slug: string
  days: number
  account_count: number
  accounts_with_videos: number
  total_views: number
  total_likes: number
  post_count: number
  top_accounts: LabelTopAccount[]
}
export interface BookerSummary {
  slug: string
  booker: string
  account_count: number
  total_views: number
  post_count: number
}
// Canonical name for the person axis on internal pages: posters run our
// pages (Notion `Poster` column); creators are external people we book.
export interface PosterSummary {
  slug: string
  poster: string
  account_count: number
  total_views: number
  post_count: number
}
export interface BookerLabelSplit {
  label: string
  views: number
  likes: number
  posts: number
}
export interface BookerStats {
  slug: string
  booker: string
  days: number
  account_count: number
  accounts_with_videos: number
  total_views: number
  total_likes: number
  post_count: number
  by_label: BookerLabelSplit[]
  top_accounts: Array<{ account: string; label: string; views: number; likes: number; posts: number }>
}

// Per-creator unified rollup (CAMP-34 endpoint #1)
export interface CreatorRollupCampaign {
  campaign_id: number
  slug: string
  views: number
  likes: number
  posts: number
}
export interface CreatorRollup {
  username: string
  days: number
  label: string | null
  totals: { views: number; likes: number; posts: number }
  internal: { views: number; likes: number; posts: number; label: string | null }
  external: { views: number; likes: number; posts: number; campaigns: CreatorRollupCampaign[] }
}

// ---------------------------------------------------------------------------
// Creator Library
//
// The person-level view: tags that follow a creator between campaigns, a
// remembered rate, and performance measured over a recent window rather
// than all time.
// ---------------------------------------------------------------------------

export type LibraryWindow = "w30" | "w60" | "w90" | "wall"

export const LIBRARY_WINDOW_LABELS: Record<LibraryWindow, string> = {
  w30: "30d",
  w60: "60d",
  w90: "90d",
  wall: "All",
}

/** One performance window. `null` where the creator has no posts in it —
 *  which must render as a dash, never as a zero. */
export interface LibraryWindowStats {
  posts: number
  total: number
  median: number
  avg: number
  p25: number
  peak: number
  /** Share of posts at or above 100k views. */
  viral_rate: number
  /** Current rate ÷ typical views. Null when either is unknown. */
  pcpm: number | null
  /** Same sum against a bottom-quartile post: the downside case. */
  floor: number | null
}

export interface LibraryNiche {
  id: number
  name: string
  count: number
  created_at: string
}

export type LibraryPlatform = "tiktok" | "instagram"

export interface LibraryCreator {
  /** Display casing. */
  username: string
  /** Lowercased join key — use this for lookups and mutations. */
  key: string
  niches: string[]
  rate: number | null
  rate_source: "override" | "booking" | "none"
  rate_override: number | null
  slow: boolean
  note: string
  paypal_email: string
  platform: string
  followers: number
  /** Cover of their most recent tracked post — stands in for a profile
   *  picture. Empty when we have no tracked posts for them. */
  avatar_url: string
  campaigns: number
  posts_owed: number
  posts_done: number
  spend: number
  last_booked_at: string
  /** Never booked — show dashes for performance. */
  scouted: boolean
  stats: Partial<Record<LibraryWindow, LibraryWindowStats | null>>
  stats_updated_at: string
}

export interface LibraryResponse {
  window: LibraryWindow
  windows: LibraryWindow[]
  count: number
  creators: LibraryCreator[]
}

export interface LibraryRate {
  username: string
  rate: number | null
  source: "override" | "booking" | "none"
  last_rate: number | null
  last_booked_at: string
  campaigns: number
}

export interface LibraryRefreshSummary {
  trackers: number
  failed: number
  creators: number
  posts: number
  updated_at: string
}

/** The refresh walks every tracker server-side, so the UI polls rather
 *  than holding a request open. */
export interface LibraryRefreshStatus {
  running: boolean
  started_at: string
  last: LibraryRefreshSummary | null
  error: string
}

// A creator booking is identified by handle + platform: the same handle can
// be booked for both TikTok and Instagram on one campaign.
export interface CreatorRef {
  username: string
  platform: string
}

// --- Chartmetric pop score (Spotify popularity) ---

export interface PopScorePoint {
  date: string
  value: number
  smoothed?: boolean
}

export interface AttributionStreamsPoint {
  date: string
  total: number
  daily: number | null
  smoothed?: boolean
}
export interface AttributionRecount { date: string; change: number; source: "auto" | "manual"; with?: string; choice_date?: string }
export interface AttributionUnusual { date: string; change: number; source: "auto" | "manual"; with?: string; choice_date?: string }
export interface AttributionStaleOverride { metric: "streams" | "ugc"; date: string; action: "include" | "exclude" }

export type AttributionPhase = "not_started" | "live" | "followup" | "complete" | "no_start" | "finished_no_end"

export interface PopScore {
  linked: boolean
  link_status?: "linked_auto" | "manual" | "pending" | "not_released" | "artist_not_found" | "ambiguous" | "generic_title" | "no_song_info" | ""
  link_detail?: string
  next_check?: string | null
  link?: string
  error?: string
  chartmetric_track_id?: number
  track?: { name: string; artists: string[]; image_url: string }
  spotify_popularity?: number | null
  chartmetric_score?: number | null
  spotify_streams?: number | null
  baseline?: number | null
  change_since_start?: number | null
  start_date?: string
  end_date?: string
  end_date_auto?: boolean
  followup_days?: number
  followup_end?: string
  followup_day?: number | null
  streams_error?: string
  ugc_error?: string
  ugc?: {
    start?: number | null; end?: number | null; followup?: number | null
    start_total: number | null; end_total: number | null; followup_total: number | null
    now: number | null; now_date: string | null; change_since_start: number | null; change_since_end: number | null
    baseline_daily: number | null; campaign_daily: number | null; followup_daily: number | null
    gained_campaign: number | null; gained_followup: number | null; growth_pct_campaign?: number | null; lift_pct_campaign: number | null; lift_pct_followup?: number | null
    end_is_to_date: boolean; followup_is_to_date: boolean
    recounts?: AttributionRecount[]
    unusual?: AttributionUnusual[]
    adjusted?: boolean
  }
  phase?: AttributionPhase
  popularity?: {
    start: number | null
    end: number | null
    end_is_to_date: boolean
    followup: number | null
    followup_is_to_date: boolean
    change_campaign: number | null
    change_followup: number | null
    now?: number | null; now_date?: string | null; change_since_start?: number | null; change_since_end?: number | null
  }
  streams?: {
    start_total: number | null
    end_total: number | null
    end_is_to_date: boolean
    followup_total: number | null
    followup_is_to_date: boolean
    gained_campaign: number | null
    gained_followup: number | null
    growth_pct_campaign: number | null
    baseline_daily: number | null
    campaign_daily: number | null
    followup_daily: number | null
    lift_pct_campaign: number | null
    lift_pct_followup: number | null
    recounts?: AttributionRecount[]
    unusual?: AttributionUnusual[]
    adjusted?: boolean
    now?: number | null; now_date?: string | null; change_since_start?: number | null; change_since_end?: number | null
  }
  streams_history?: AttributionStreamsPoint[]
  ugc_history?: AttributionStreamsPoint[]
  data_as_of?: string
  history?: PopScorePoint[]
  post_events?: { date: string; count: number }[]
  stale_overrides?: AttributionStaleOverride[]
}

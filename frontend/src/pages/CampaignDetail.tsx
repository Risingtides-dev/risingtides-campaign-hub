import { useState } from "react"
import { useParams, Link } from "react-router-dom"
import {
  useCampaign,
  useEditCampaign,
  useRefreshStats,
  useSetCampaignSoundLink,
  useAddCreator,
  useEditCreator,
  useTogglePaid,
  useRemoveCreator,
  useCobrandStats,
  useCreateTracker,
  useSetDashboardSent,
  useSetCobrandLinks,
} from "@/lib/queries"
import { CampaignHeader } from "@/components/campaigns/CampaignHeader"
import { StatCards } from "@/components/campaigns/StatCards"
import { CobrandStatsCard, CobrandLinkInput, CobrandUploadSection } from "@/components/campaigns/CobrandSection"
import { ShareTokenSection } from "@/components/campaigns/ShareTokenSection"
import { AddCreatorForm } from "@/components/campaigns/AddCreatorForm"
import { CreatorsTable } from "@/components/campaigns/CreatorsTable"
import { PopScoreCard } from "@/components/campaigns/PopScoreCard"
import { CreatorBriefCard } from "@/components/campaigns/CreatorBriefCard"
import { RemovedPostsSection } from "@/components/campaigns/RemovedPostsSection"
import { ChevronRight, Loader2 } from "lucide-react"
import { campaignEditWiring } from "./campaignEditWiring"

export default function CampaignDetail() {
  const { slug } = useParams<{ slug: string }>()
  const [cobrandVisible, setCobrandVisible] = useState(false)

  // Data fetching
  const { data: campaign, isLoading, isError, error } = useCampaign(slug!)
  const hasCobrandShare = !!campaign?.cobrand_share_url
  const cobrandStats = useCobrandStats(slug!, hasCobrandShare)

  // Mutations
  const editCampaign = useEditCampaign(slug!)
  const setCampaignSoundLink = useSetCampaignSoundLink(slug!)
  const refreshStats = useRefreshStats(slug!)
  const addCreator = useAddCreator(slug!)
  const editCreator = useEditCreator(slug!)
  const togglePaid = useTogglePaid(slug!)
  const removeCreator = useRemoveCreator(slug!)
  const createTracker = useCreateTracker(slug!)
  const setDashboardSent = useSetDashboardSent(slug!)
  const setCobrandLinks = useSetCobrandLinks(slug!)

  // Loading state
  if (isLoading) {
    return (
      <div className="flex items-center justify-center py-20">
        <Loader2 className="size-6 animate-spin text-rt-fg-tertiary" />
        <span className="ml-2 text-rt-fg-tertiary text-sm">Loading campaign...</span>
      </div>
    )
  }

  // Error state
  if (isError || !campaign) {
    return (
      <div className="bg-rt-bg-card border border-white/8 rounded-[10px] p-10 text-center">
        <p className="text-red-600 text-sm">
          {error?.message || "Failed to load campaign"}
        </p>
        <Link to="/" className="text-rt-magenta text-sm mt-2 inline-block hover:underline">
          Back to campaigns
        </Link>
      </div>
    )
  }

  return (
    <div className="space-y-4">
      {/* Breadcrumb */}
      <div className="flex items-center gap-1.5 text-[13px] text-rt-fg-tertiary">
        <Link to="/" className="hover:text-rt-fg transition-colors">
          Promotions
        </Link>
        <ChevronRight className="size-3.5" />
        <span className="text-rt-fg font-medium">{campaign.title}</span>
      </div>

      {/* Campaign Header */}
      <CampaignHeader
        campaign={campaign}
        {...campaignEditWiring(editCampaign)}
        onRefresh={() => refreshStats.mutate()}
        isRefreshing={refreshStats.isPending}
        onDropLink={(url, expectedUrl) => setCampaignSoundLink.mutateAsync({
          url,
          expected_url: expectedUrl,
        })}
        isDroppingLink={setCampaignSoundLink.isPending}
        onToggleCobrand={() => {
          setCobrandVisible((v) => !v)
        }}
        onCreateTracker={() => createTracker.mutate()}
        isCreatingTracker={createTracker.isPending}
        onToggleDashboardSent={(sent) => setDashboardSent.mutate(sent)}
      />

      {/* Refresh stats feedback */}
      {refreshStats.isSuccess && (
        <div className="bg-green-50 border border-green-200 rounded-[10px] px-4 py-2 text-green-700 text-sm">
          Stats refresh triggered. Data will update shortly.
        </div>
      )}
      {refreshStats.isError && (
        <div className="bg-red-50 border border-red-200 rounded-[10px] px-4 py-2 text-red-600 text-sm">
          {refreshStats.error?.message || "Failed to refresh stats"}
        </div>
      )}

      {/* Tracker feedback */}
      {createTracker.isSuccess && (
        <div className="bg-purple-50 border border-purple-200 rounded-[10px] px-4 py-2 text-purple-700 text-sm">
          Tracker created successfully.{" "}
          {createTracker.data?.tracker_url && (
            <a
              href={createTracker.data.tracker_url}
              target="_blank"
              rel="noopener noreferrer"
              className="underline font-medium"
            >
              Open Tracker
            </a>
          )}
        </div>
      )}
      {createTracker.isError && (
        <div className="bg-red-50 border border-red-200 rounded-[10px] px-4 py-2 text-red-600 text-sm">
          {createTracker.error?.message || "Failed to create tracker"}
        </div>
      )}

      {/* Stat Cards */}
      <StatCards budget={campaign.budget} stats={campaign.stats} />

      {/* Cobrand Tracking Link + Stats */}
      <CobrandLinkInput
        currentShareUrl={campaign.cobrand_share_url}
        onSave={(data) => setCobrandLinks.mutate(data)}
        isPending={setCobrandLinks.isPending}
      />
      {hasCobrandShare && (
        <CobrandStatsCard
          stats={cobrandStats.data}
          isLoading={cobrandStats.isLoading}
          isError={cobrandStats.isError}
          error={cobrandStats.error as Error | null}
        />
      )}

      {/* Pop Score (Spotify popularity via Chartmetric) */}
      <PopScoreCard key={slug} slug={slug!} tracker_url={campaign.tracker_url} />

      {/* Creator-facing brief (shown on creator dashboards) */}
      <CreatorBriefCard key={`brief-${slug}`} slug={slug!} brief={campaign.creator_brief ?? ""} />

      {/* Share with Client */}
      <ShareTokenSection slug={slug!} />

      {/* Add Creator Form */}
      <AddCreatorForm
        onAdd={(data) => addCreator.mutate(data)}
        isPending={addCreator.isPending}
      />

      {/* Add creator feedback */}
      {addCreator.isError && (
        <div className="bg-red-50 border border-red-200 rounded-[10px] px-4 py-2 text-red-600 text-sm">
          {addCreator.error?.message || "Failed to add creator"}
        </div>
      )}

      {/* Creators Table */}
      <CreatorsTable
        key={slug}
        slug={slug!}
        creators={campaign.creators}
        onTogglePaid={(creator) => togglePaid.mutate(creator)}
        onEditCreator={(creator, data) =>
          editCreator.mutate({ creator, data })
        }
        onRemoveCreator={(creator) => removeCreator.mutate(creator)}
        isToggling={togglePaid.isPending}
        isEditing={editCreator.isPending}
        isRemoving={removeCreator.isPending}
      />

      {/* Posts taken out of this campaign's tracker; Restore is the only way back */}
      <RemovedPostsSection slug={slug!} />

      {/* Cobrand Upload Section (toggle via Cobrand button in header) */}
      {campaign.cobrand_link && (
        <CobrandUploadSection
          cobrandLink={campaign.cobrand_link}
          matchedVideos={(campaign.matched_videos || []).filter(
            (v) => !v.dismissed_at
          )}
          visible={cobrandVisible}
        />
      )}
    </div>
  )
}

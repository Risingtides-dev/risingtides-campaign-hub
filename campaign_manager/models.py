"""SQLAlchemy models for the Warner Campaign Manager."""
from __future__ import annotations

from datetime import date, datetime, timezone as _timezone

from sqlalchemy import (
    BigInteger, Boolean, Column, Date, DateTime, Float, ForeignKey, Index,
    Integer, String, Text, UniqueConstraint, create_engine, func, text
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, relationship, sessionmaker


class Base(DeclarativeBase):
    pass


class SoundOperatorLoginState(Base):
    """Cross-worker failed-login limit scoped to a verified client source."""

    __tablename__ = "sound_operator_login_state"
    source_key = Column(String(64), primary_key=True)
    window_started_at = Column(BigInteger, nullable=False, default=0)
    failed_count = Column(Integer, nullable=False, default=0)
    locked_until = Column(BigInteger, nullable=False, default=0)
    __table_args__ = (Index("ix_sound_operator_login_state_window", "window_started_at"),)


class Campaign(Base):
    __tablename__ = "campaigns"

    id = Column(Integer, primary_key=True)
    slug = Column(String(255), unique=True, nullable=False, index=True)
    title = Column(String(500), nullable=False)
    name = Column(String(500))
    artist = Column(String(255), default="")
    song = Column(String(255), default="")
    official_sound = Column(Text, default="")
    sound_id = Column(String(50), default="")
    additional_sounds = Column(JSONB, default=list)
    cobrand_link = Column(Text, default="")
    start_date = Column(String(20), default="")
    end_date = Column(String(20), default="")
    end_date_auto = Column(Boolean, default=False, nullable=False)
    # When the client dashboard was handed to the point of contact (NULL = not yet).
    dashboard_sent_at = Column(DateTime, nullable=True)
    budget = Column(Float, default=0.0)
    platform = Column(String(20), default="tiktok")
    total_views = Column(Integer, default=0)
    total_likes = Column(Integer, default=0)
    last_scrape = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)

    # Cobrand integration
    cobrand_share_url = Column(Text, default="")
    cobrand_upload_url = Column(Text, default="")
    cobrand_promotion_id = Column(String(100), default="")
    cobrand_last_sync = Column(DateTime, nullable=True)
    cobrand_live_submissions = Column(Integer, default=0)
    cobrand_comments = Column(Integer, default=0)
    cobrand_status = Column(String(50), default="")

    # TidesTracker integration
    tracker_campaign_id = Column(String(100), nullable=True)
    tracker_url = Column(Text, default="")
    # Automatic tracker-link email to the client contact (client_email).
    # sent_at doubles as the once-only claim; see services/tracker_client_email.py.
    tracker_email_sent_at = Column(DateTime, nullable=True)
    tracker_email_attempts = Column(Integer, default=0)
    tracker_email_error = Column(Text, nullable=True)
    # Earliest time a failed send may be tried again (backoff).
    tracker_email_next_attempt_at = Column(DateTime, nullable=True)
    # Once-only claim for the job's own "make the tracker" step.
    tracker_autocreate_at = Column(DateTime, nullable=True)

    # Completion tracking (none -> booked -> completed, cycles)
    completion_status = Column(String(20), default="none")

    # Source tracking
    source = Column(String(20), default="manual")

    # Notion CRM integration
    notion_page_id = Column(String(100), nullable=True, unique=True)

    # Extended campaign metadata (from Notion CRM)
    insta_sound = Column(Text, default="")

    # TikTok scraper matching — for original sounds, the artist/track on TikTok
    # often differs from the real artist/song name. These fields store what
    # TikTok actually labels the sound so the scraper can match reliably.
    tt_artist_label = Column(String(255), default="")
    tt_track_name = Column(String(255), default="")

    # Match strategy: "fuzzy" (default — full strategy chain incl. word
    # overlap fallback) or "strict" (sound_id only — required for original
    # sound campaigns where the same artist has multiple distinct campaigns
    # to prevent cross-campaign false positives, e.g. Stella Lefty
    # I-Know-I-Know vs Boston).
    match_strategy = Column(String(20), default="fuzzy")

    campaign_stage = Column(String(50), default="")
    round = Column(String(20), default="")
    label = Column(String(255), default="")
    project_lead = Column(JSONB, default=list)
    client_email = Column(String(255), default="")
    platform_split = Column(JSONB, default=dict)
    content_types = Column(JSONB, default=list)
    # CRM "Internal Captions": the text-on-screen lines for this campaign's
    # sound, exactly as typed in the CRM or submitted on an intake form.
    # NULL means the CRM property has never been read for this campaign; an
    # empty string means the CRM explicitly holds no captions.
    internal_captions = Column(Text, nullable=True)
    # Creator-facing brief, written in the Hub (the CRM's notes field mixes
    # creative direction with budget/billing, so it is never shown to
    # creators). Blank = "Open creative" on the creator dashboard.
    creator_brief = Column(Text, default="")

    # Chartmetric link for Spotify popularity ("pop score") tracking.
    chartmetric_track_id = Column(BigInteger, nullable=True)
    chartmetric_link = Column(Text, default="")
    chartmetric_autolink_checked_at = Column(DateTime, nullable=True)
    chartmetric_link_status = Column(String(32), default="", nullable=False)
    chartmetric_link_detail = Column(Text, default="", nullable=False)
    attribution_overrides = Column(JSONB, default=dict, nullable=False)

    creators = relationship("Creator", back_populates="campaign", cascade="all, delete-orphan")
    matched_videos = relationship("MatchedVideo", back_populates="campaign", cascade="all, delete-orphan")
    scrape_logs = relationship("ScrapeLog", back_populates="campaign", cascade="all, delete-orphan")

    def to_meta_dict(self):
        """Return a dict matching the old campaign.json format for template compatibility."""
        return {
            "title": self.title or "",
            "name": self.name or self.title or "",
            "slug": self.slug,
            "artist": self.artist or "",
            "song": self.song or "",
            "official_sound": self.official_sound or "",
            "sound_id": self.sound_id or "",
            "additional_sounds": self.additional_sounds or [],
            "cobrand_link": self.cobrand_link or "",
            "start_date": self.start_date or "",
            "end_date": self.end_date or "",
            "end_date_auto": bool(self.end_date_auto),
            "attribution_overrides": self.attribution_overrides or {},
            "budget": self.budget or 0.0,
            "platform": self.platform or "tiktok",
            "created_at": self.created_at.isoformat() if self.created_at else "",
            "stats": {
                "total_views": self.total_views or 0,
                "total_likes": self.total_likes or 0,
                "last_scrape": self.last_scrape.isoformat() if self.last_scrape else "",
            },
            "cobrand_share_url": self.cobrand_share_url or "",
            "cobrand_upload_url": self.cobrand_upload_url or "",
            "cobrand_promotion_id": self.cobrand_promotion_id or "",
            "cobrand_last_sync": self.cobrand_last_sync.isoformat() if self.cobrand_last_sync else "",
            "cobrand_live_submissions": self.cobrand_live_submissions or 0,
            "cobrand_comments": self.cobrand_comments or 0,
            "cobrand_status": self.cobrand_status or "",
            "tracker_campaign_id": self.tracker_campaign_id or "",
            "tracker_url": self.tracker_url or "",
            "source": self.source or "manual",
            "completion_status": self.completion_status or "none",
            "dashboard_sent_at": self.dashboard_sent_at.isoformat() if self.dashboard_sent_at else "",
            "tracker_email_sent_at": self.tracker_email_sent_at.isoformat() if self.tracker_email_sent_at else "",
            "notion_page_id": self.notion_page_id or "",
            "insta_sound": self.insta_sound or "",
            "tt_artist_label": self.tt_artist_label or "",
            "tt_track_name": self.tt_track_name or "",
            "match_strategy": self.match_strategy or "fuzzy",
            "campaign_stage": self.campaign_stage or "",
            "round": self.round or "",
            "label": self.label or "",
            "project_lead": self.project_lead or [],
            "client_email": self.client_email or "",
            "platform_split": self.platform_split or {},
            "content_types": self.content_types or [],
            "internal_captions": self.internal_captions,
            "creator_brief": self.creator_brief or "",
            "chartmetric_track_id": self.chartmetric_track_id,
            "chartmetric_link": self.chartmetric_link or "",
            "chartmetric_link_status": self.chartmetric_link_status or "",
            "chartmetric_link_detail": self.chartmetric_link_detail or "",
        }


class Creator(Base):
    __tablename__ = "creators"
    __table_args__ = (
        # One booking per handle PER PLATFORM — a creator can be booked for
        # both their TikTok and Instagram on the same campaign.
        UniqueConstraint("campaign_id", "username", "platform", name="uq_campaign_creator_platform"),
    )

    id = Column(Integer, primary_key=True)
    campaign_id = Column(Integer, ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False, index=True)
    username = Column(String(255), nullable=False, index=True)
    posts_owed = Column(Integer, default=0)
    posts_done = Column(Integer, default=0)
    posts_matched = Column(Integer, default=0)
    total_rate = Column(Float, default=0.0)
    per_post_rate = Column(Float, default=0.0)
    paypal_email = Column(String(255), default="")
    paid = Column(String(10), default="no")
    payment_date = Column(String(20), default="")
    platform = Column(String(20), default="tiktok")
    added_date = Column(String(20), default="")
    status = Column(String(20), default="active")
    notes = Column(Text, default="")
    niches = Column(JSONB, default=list)

    campaign = relationship("Campaign", back_populates="creators")

    def to_dict(self):
        return {
            "username": self.username or "",
            "posts_owed": self.posts_owed or 0,
            "posts_done": self.posts_done or 0,
            "posts_matched": self.posts_matched or 0,
            "total_rate": self.total_rate or 0.0,
            "per_post_rate": self.per_post_rate or 0.0,
            "paypal_email": self.paypal_email or "",
            "paid": self.paid or "no",
            "payment_date": self.payment_date or "",
            "platform": self.platform or "tiktok",
            "added_date": self.added_date or "",
            "status": self.status or "active",
            "notes": self.notes or "",
            "niches": self.niches or [],
        }


class UGCOffer(Base):
    """A durable booking reference. Scrapes replace the underlying Creator rows."""
    __tablename__ = "ugc_offers"
    # NULL permits multiple archived incarnations but only one current offer.
    __table_args__ = (UniqueConstraint("campaign_id", "username", "platform", "current_booking"),)
    current_booking = Column(Boolean, default=True)

    booking_id = Column(String(36), primary_key=True)
    campaign_id = Column(Integer, nullable=False)
    username = Column(String(255), nullable=False)
    platform = Column(String(20), nullable=False)
    added_date = Column(String(20), nullable=False)
    revision = Column(String(36), nullable=False)
    terms = Column(JSONB, nullable=False)
    token_digest = Column(String(64), unique=True)
    expires_at = Column(BigInteger, nullable=False)
    creator_id = Column(String(128), index=True)
    accepted_at = Column(BigInteger)


class MatchedVideo(Base):
    __tablename__ = "matched_videos"
    __table_args__ = (
        UniqueConstraint("campaign_id", "url", name="uq_campaign_video"),
    )

    id = Column(Integer, primary_key=True)
    campaign_id = Column(Integer, ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False, index=True)
    url = Column(Text, nullable=False)
    song = Column(String(500), default="")
    artist = Column(String(255), default="")
    # Indexed: creator-aggregation (breaker/intelligence queries group by
    # account) and the sound matcher (groups by extracted_sound_id) both hit
    # these as hot paths over ~10K rows.
    account = Column(String(255), default="", index=True)
    views = Column(Integer, default=0)
    likes = Column(Integer, default=0)
    upload_date = Column(String(20), default="")
    timestamp = Column(String(30), default="")
    music_id = Column(String(50), default="")
    platform = Column(String(20), default="tiktok")
    extracted_sound_id = Column(String(50), default="", index=True)
    extracted_song_title = Column(String(500), default="")

    # When this match was first seen by the cron (so the Scrape Tasks tab
    # can show "new since" filtering accurately).
    first_seen_at = Column(DateTime, nullable=True)

    # Set when the human in charge of tracking has copied this link into
    # Cobrand and clicks "Mark tracked." Null = still in the queue.
    tracked_at = Column(DateTime, nullable=True, index=True)

    # Optional: who marked it (for an audit trail; defaults blank in single-user setups)
    tracked_by = Column(String(100), default="")

    # Match strategy that produced this match (sound_id|fuzzy|discovered|...)
    # so the queue can show how a match was found.
    match_strategy = Column(String(50), default="")

    # Soft-dismiss for false-positive matches. When set, the row is hidden
    # from the tracking queue and excluded from campaign view/engagement
    # totals so reporting stays accurate. The next cron scrape preserves
    # the dismissal — URL-based upsert refreshes stats but won't clear
    # these fields, so a dismissed bad match stays dismissed.
    dismissed_at = Column(DateTime, nullable=True, index=True)
    dismissed_by = Column(String(100), default="")
    dismissed_reason = Column(Text, default="")

    campaign = relationship("Campaign", back_populates="matched_videos")

    def to_dict(self):
        return {
            "id": self.id,
            "url": self.url or "",
            "song": self.song or "",
            "artist": self.artist or "",
            "account": self.account or "",
            "views": self.views or 0,
            "likes": self.likes or 0,
            "upload_date": self.upload_date or "",
            "timestamp": self.timestamp or "",
            "music_id": self.music_id or "",
            "platform": self.platform or "tiktok",
            "extracted_sound_id": self.extracted_sound_id or "",
            "extracted_song_title": self.extracted_song_title or "",
            "first_seen_at": self.first_seen_at.isoformat() if self.first_seen_at else "",
            "tracked_at": self.tracked_at.isoformat() if self.tracked_at else "",
            "tracked_by": self.tracked_by or "",
            "match_strategy": self.match_strategy or "",
            "dismissed_at": self.dismissed_at.isoformat() if self.dismissed_at else "",
            "dismissed_by": self.dismissed_by or "",
            "dismissed_reason": self.dismissed_reason or "",
        }


class ScrapeLog(Base):
    __tablename__ = "scrape_logs"

    id = Column(Integer, primary_key=True)
    campaign_id = Column(Integer, ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False, index=True)
    last_scrape = Column(DateTime, nullable=False)
    accounts_scraped = Column(Integer, default=0)
    videos_checked = Column(Integer, default=0)
    new_matches = Column(Integer, default=0)
    total_matches = Column(Integer, default=0)

    campaign = relationship("Campaign", back_populates="scrape_logs")


class InboxItem(Base):
    __tablename__ = "inbox_items"

    id = Column(String(50), primary_key=True)
    created_at = Column(DateTime, default=datetime.now)
    status = Column(String(20), default="pending", index=True)
    source = Column(String(50), default="slack")
    raw_message = Column(Text, default="")
    campaign_name = Column(String(500), default="")
    campaign_slug = Column(String(255), default="")
    campaign_suggested = Column(Boolean, default=False)
    creators = Column(JSONB, default=list)
    notes = Column(Text, default="")
    approved_at = Column(DateTime, nullable=True)
    dismissed_at = Column(DateTime, nullable=True)
    creators_added = Column(JSONB, default=list)

    def to_dict(self):
        d = {
            "id": self.id,
            "created_at": self.created_at.isoformat() if self.created_at else "",
            "status": self.status or "pending",
            "source": self.source or "slack",
            "raw_message": self.raw_message or "",
            "campaign_name": self.campaign_name or "",
            "campaign_slug": self.campaign_slug or "",
            "campaign_suggested": self.campaign_suggested or False,
            "creators": self.creators or [],
            "notes": self.notes or "",
        }
        if self.approved_at:
            d["approved_at"] = self.approved_at.isoformat()
            d["creators_added"] = self.creators_added or []
        if self.dismissed_at:
            d["dismissed_at"] = self.dismissed_at.isoformat()
        return d


class PaypalMemory(Base):
    __tablename__ = "paypal_memory"

    username = Column(String(255), primary_key=True)
    email = Column(String(255), nullable=False)


class InternalCreator(Base):
    __tablename__ = "internal_creators"

    username = Column(String(255), primary_key=True)
    display_name = Column(String(255), default="")
    niche = Column(String(100), default="")
    added_at = Column(DateTime, default=datetime.now)

    def to_dict(self):
        return {
            "username": self.username or "",
            "display_name": self.display_name or "",
            "niche": self.niche or "",
            "added_at": self.added_at.isoformat() if self.added_at else "",
        }


class InternalVideoCache(Base):
    """30-day rolling video cache for internal creators."""
    __tablename__ = "internal_video_cache"
    __table_args__ = (
        UniqueConstraint("username", "url", name="uq_internal_cache_video"),
    )

    id = Column(Integer, primary_key=True)
    username = Column(String(255), nullable=False, index=True)
    url = Column(Text, nullable=False)
    song = Column(String(500), default="")
    artist = Column(String(255), default="")
    account = Column(String(255), default="")
    views = Column(Integer, default=0)
    likes = Column(Integer, default=0)
    upload_date = Column(String(20), default="")
    timestamp = Column(String(30), default="")
    cached_at = Column(DateTime, default=datetime.now)

    def to_dict(self):
        return {
            "url": self.url or "",
            "song": self.song or "",
            "artist": self.artist or "",
            "account": self.account or "",
            "views": self.views or 0,
            "likes": self.likes or 0,
            "upload_date": self.upload_date or "",
            "timestamp": self.timestamp or "",
        }


class InternalScrapeResult(Base):
    """Stores the last internal scrape results (replaces internal_last_scrape.json)."""
    __tablename__ = "internal_scrape_results"

    id = Column(Integer, primary_key=True)
    scraped_at = Column(DateTime, nullable=False)
    hours = Column(Integer, default=48)
    start_dt = Column(DateTime)
    end_dt = Column(DateTime)
    accounts_total = Column(Integer, default=0)
    accounts_successful = Column(Integer, default=0)
    accounts_failed = Column(Integer, default=0)
    total_videos = Column(Integer, default=0)
    total_videos_unfiltered = Column(Integer, default=0)
    unique_songs = Column(Integer, default=0)
    songs = Column(JSONB, default=list)
    # 'full' = all internal creators; 'partial:<label>' = manual single-
    # account / group scrape. NULL (legacy rows) is treated as 'full'.
    # get_internal_results serves the latest FULL row so a small manual
    # scrape can't shadow the daily cron's full results.
    scope = Column(Text, nullable=True)


class NetworkCreator(Base):
    """Creator network roster for outreach."""
    __tablename__ = "network_creators"

    id = Column(Integer, primary_key=True)
    username = Column(String(255), unique=True, nullable=False, index=True)
    platform = Column(String(20), default="tiktok")
    default_rate = Column(Float, default=0.0)
    default_posts = Column(Integer, default=1)
    paypal_email = Column(String(255), default="")
    manychat_subscriber_id = Column(String(100), default="")
    niches = Column(JSONB, default=list)
    notes = Column(Text, default="")
    added_at = Column(DateTime, default=datetime.now)

    def to_dict(self):
        return {
            "username": self.username or "",
            "platform": self.platform or "tiktok",
            "default_rate": self.default_rate or 0.0,
            "default_posts": self.default_posts or 1,
            "paypal_email": self.paypal_email or "",
            "manychat_subscriber_id": self.manychat_subscriber_id or "",
            "niches": self.niches or [],
            "notes": self.notes or "",
            "added_at": self.added_at.isoformat() if self.added_at else "",
        }


class OutreachMessage(Base):
    """Outreach messages sent to creators for a campaign."""
    __tablename__ = "outreach_messages"
    __table_args__ = (
        UniqueConstraint("campaign_id", "username", name="uq_outreach_campaign_creator"),
    )

    id = Column(Integer, primary_key=True)
    campaign_id = Column(Integer, ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False, index=True)
    username = Column(String(255), nullable=False, index=True)
    platform = Column(String(20), default="tiktok")
    rate_offered = Column(Float, default=0.0)
    posts_offered = Column(Integer, default=1)
    message_text = Column(Text, default="")
    status = Column(String(20), default="draft", index=True)  # draft|sending|sent|unknown|responded|accepted|declined|expired
    sent_at = Column(DateTime, nullable=True)
    responded_at = Column(DateTime, nullable=True)
    manychat_message_id = Column(String(100), default="")
    reply_text = Column(Text, default="")
    notes = Column(Text, default="")

    campaign = relationship("Campaign")

    def to_dict(self):
        return {
            "id": self.id,
            "campaign_id": self.campaign_id,
            "username": self.username or "",
            "platform": self.platform or "tiktok",
            "rate_offered": self.rate_offered or 0.0,
            "posts_offered": self.posts_offered or 1,
            "message_text": self.message_text or "",
            "status": self.status or "draft",
            "sent_at": self.sent_at.isoformat() if self.sent_at else "",
            "responded_at": self.responded_at.isoformat() if self.responded_at else "",
            "manychat_message_id": self.manychat_message_id or "",
            "reply_text": self.reply_text or "",
            "notes": self.notes or "",
        }


class CronLog(Base):
    """Scheduled runs and durable manual-trigger request receipts."""
    __tablename__ = "cron_log"

    id = Column(Integer, primary_key=True)
    job_type = Column(String(50), nullable=False, index=True)   # 'campaign_refresh' | 'internal_scrape'
    status = Column(String(20), nullable=False, index=True)     # queued | dispatching | running | skipped | completed | failed | delegated | unknown
    started_at = Column(DateTime, nullable=False)
    finished_at = Column(DateTime, nullable=True)
    summary = Column(JSONB, nullable=True)

    def to_dict(self):
        return {
            "id": self.id,
            "job_type": self.job_type or "",
            "status": self.status or "",
            "started_at": self.started_at.isoformat() if self.started_at else "",
            "finished_at": self.finished_at.isoformat() if self.finished_at else "",
            "summary": self.summary or {},
        }


# ===================================================================
# Internal creator groups (booked-by / niche / custom)
# ===================================================================

class InternalCreatorGroup(Base):
    """Named grouping of internal TikTok creators — a "cluster" of pages.

    A cluster = one bucket of pages running a shared catalog/playlist, sourced
    1:1 from Notion's `Group` field and mapped 1:1 to a Cobrand sheet /
    TidesTracker. A creator can belong to many groups via
    InternalCreatorGroupMember. (`kind='custom'` groups like `general` are
    human-maintained and never touched by the Notion resolver.)
    """
    __tablename__ = "internal_creator_groups"

    id = Column(Integer, primary_key=True)
    slug = Column(String(100), unique=True, nullable=False, index=True)
    title = Column(String(255), nullable=False)
    kind = Column(String(50), default="custom")  # cluster | custom (legacy: booked_by | label | niche)
    sort_order = Column(Integer, default=0)
    # Explicit 1:1 link to a TidesTracker (Cobrand share sheet) UUID. Pinned
    # by UUID rather than name-matched so it survives tracker/cluster renames.
    # NULL until set deliberately. See db.set_internal_group_tracker.
    tracker_id = Column(String(64), default=None)
    created_at = Column(DateTime, default=datetime.now)

    __table_args__ = (
        # Enforce the 1:1 cluster->tracker invariant in the schema, not just in
        # code: no two groups may pin the same tracker_id. Partial, so the many
        # NULL (unpinned) groups are exempt. postgresql_where is ignored on
        # SQLite (tests), where NULLs are already distinct in a unique index —
        # so the test DB is unaffected.
        Index(
            "uq_internal_groups_tracker_id",
            "tracker_id",
            unique=True,
            postgresql_where=text("tracker_id IS NOT NULL"),
        ),
    )

    members = relationship(
        "InternalCreatorGroupMember",
        back_populates="group",
        cascade="all, delete-orphan",
    )

    def to_dict(self, member_count: int | None = None):
        return {
            "id": self.id,
            "slug": self.slug or "",
            "title": self.title or "",
            "kind": self.kind or "custom",
            "sort_order": self.sort_order or 0,
            "tracker_id": self.tracker_id or "",
            "created_at": self.created_at.isoformat() if self.created_at else "",
            "member_count": member_count if member_count is not None else len(self.members or []),
        }


class InternalCreatorGroupMember(Base):
    """Many-to-many join: an internal creator belongs to a group."""
    __tablename__ = "internal_creator_group_members"
    __table_args__ = (
        UniqueConstraint("group_id", "username", name="uq_internal_group_member"),
    )

    group_id = Column(
        Integer,
        ForeignKey("internal_creator_groups.id", ondelete="CASCADE"),
        primary_key=True,
    )
    username = Column(String(255), primary_key=True)
    added_at = Column(DateTime, default=datetime.now)

    group = relationship("InternalCreatorGroup", back_populates="members")


class InternalVideoGroupAttribution(Base):
    """Point-in-time attribution of a scraped video to a group.

    Snapshots the group membership of an account at scrape time so that
    re-tagging an account later does not silently rewrite historical
    view attribution. Stats joins prefer this table for videos that
    have rows here; videos without rows fall back to the runtime join
    on `internal_creator_group_members` (transitional — only NEW scrapes
    get attribution rows; historical videos are not backfilled).
    """
    __tablename__ = "internal_video_group_attribution"
    __table_args__ = (
        UniqueConstraint("video_id", "group_id", name="uq_ivga_video_group"),
        Index("idx_ivga_video", "video_id"),
        Index("idx_ivga_group", "group_id"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    video_id = Column(
        BigInteger,
        ForeignKey("internal_video_cache.id", ondelete="CASCADE"),
        nullable=False,
    )
    group_id = Column(
        BigInteger,
        ForeignKey("internal_creator_groups.id"),
        nullable=False,
    )
    resolved_at = Column(DateTime(timezone=True), nullable=False, default=func.now())


# ===================================================================
# TidesTrackers (folder overlay for trackers that live in TidesTracker)
# ===================================================================
#
# Tracker data itself lives in TidesTracker's database (Supabase). The
# tables below only store the local "folder" overlay: groups and which
# tracker (by TidesTracker UUID) belongs to which group.

class TrackerGroup(Base):
    """A folder for grouping TidesTrackers (e.g. one per record label)."""
    __tablename__ = "tracker_groups"

    id = Column(Integer, primary_key=True)
    slug = Column(String(100), unique=True, nullable=False, index=True)
    title = Column(String(255), nullable=False)
    sort_order = Column(Integer, default=0)
    created_at = Column(DateTime, default=datetime.now)

    assignments = relationship(
        "TrackerGroupAssignment",
        back_populates="group",
        cascade="all, delete-orphan",
    )

    def to_dict(self, tracker_count: int | None = None):
        return {
            "id": self.id,
            "slug": self.slug or "",
            "title": self.title or "",
            "sort_order": self.sort_order or 0,
            "created_at": self.created_at.isoformat() if self.created_at else "",
            "tracker_count": tracker_count if tracker_count is not None else 0,
        }


class TrackerGroupAssignment(Base):
    """Joins a TidesTracker (by its UUID) to a local TrackerGroup."""
    __tablename__ = "tracker_group_assignments"

    tracker_id = Column(String(64), primary_key=True)  # TidesTracker campaign UUID
    group_id = Column(
        Integer,
        ForeignKey("tracker_groups.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_at = Column(DateTime, default=datetime.now)

    group = relationship("TrackerGroup", back_populates="assignments")


class SoundPin(Base):
    """A sound the scraper has proven belongs to one campaign, or to none.

    The scraper writes these rows from its ``sound_ownership.json`` each run
    (``enforce_sound_ownership.py --fix``). The cron reads them so sound
    auto-discovery never adds a pinned sound to a campaign that is not listed
    for it. ``__none__`` and ``__hold__`` match no campaign, so a sound pinned
    to either is never auto-added anywhere.
    """
    __tablename__ = "sound_pins"

    sound_id = Column(String(64), primary_key=True)
    slug = Column(String(255), primary_key=True)
    updated_at = Column(DateTime(timezone=True), server_default=func.now())


class CampaignRemovedPost(Base):
    """A post taken out of one campaign's Cobrand tracker. It stays out.

    Identity is (platform, post_id), never the URL: ``tiktok`` + the numeric
    video id, or ``instagram`` + the shortcode. A removal covers this campaign
    only. Rows are never deleted; an active removal has ``restored_at`` NULL.
    The Cobrand upload job (skill repo) writes removals; the Hub reads them
    and restores. Times are UTC. Readers: ``services/removed_posts.py``.
    """
    __tablename__ = "campaign_removed_posts"
    __table_args__ = (
        UniqueConstraint("campaign_id", "platform", "post_id", name="uq_campaign_removed_post"),
    )

    id = Column(Integer, primary_key=True)
    campaign_id = Column(Integer, ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False)
    platform = Column(String(20), nullable=False)
    post_id = Column(String(64), nullable=False)
    url = Column(Text, default="", server_default="")
    removed_at = Column(DateTime, nullable=False)
    removed_by = Column(String(100), default="", server_default="")
    reason = Column(Text, default="", server_default="")
    restored_at = Column(DateTime, nullable=True)
    restored_by = Column(String(100), default="", server_default="")

    def to_dict(self):
        return {
            "id": self.id,
            "platform": self.platform,
            "post_id": self.post_id,
            "url": self.url or "",
            "removed_at": self.removed_at.isoformat() + "Z",
            "removed_by": self.removed_by or "",
            "reason": self.reason or "",
        }


class CobrandLivePost(Base):
    """A post the Cobrand upload job has seen live on a campaign's tracker.

    Declared here so boot creates the table; only the upload job (skill repo)
    writes it. Live before and missing now is how that job learns a removal.
    """
    __tablename__ = "cobrand_live_posts"
    __table_args__ = (
        UniqueConstraint("campaign_id", "platform", "post_id", name="uq_cobrand_live_post"),
    )

    id = Column(Integer, primary_key=True)
    campaign_id = Column(Integer, ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False)
    platform = Column(String(20), nullable=False)
    post_id = Column(String(64), nullable=False)
    first_seen_at = Column(DateTime, nullable=False)
    last_seen_at = Column(DateTime, nullable=False)


class TrackerName(Base):
    """Local display-name override for a TidesTracker.

    TidesTracker auto-names some campaigns generically ("Campaign"); we let
    users rename them inside Campaign Hub without round-tripping to
    TidesTracker. Stored as an overlay so the original name is recoverable
    by clearing the override.
    """
    __tablename__ = "tracker_names"

    tracker_id = Column(String(64), primary_key=True)  # TidesTracker campaign UUID
    display_name = Column(String(500), nullable=False)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)


class TrackerCampaignLink(Base):
    """Links a TidesTracker (by UUID) to a Campaign Hub campaign (by slug)."""
    __tablename__ = "tracker_campaign_links"

    tracker_id = Column(String(64), primary_key=True)  # TidesTracker UUID
    campaign_slug = Column(String(255), nullable=False, index=True)
    created_at = Column(DateTime, default=datetime.now)


class TrackerArchive(Base):
    """Soft-delete overlay for TidesTrackers.

    Trackers live in TidesTracker (Supabase) and we don't want to delete
    them remotely — a typo'd duplicate just gets hidden from Campaign Hub
    by recording an archive timestamp here. Clearing the row un-archives.
    """
    __tablename__ = "tracker_archives"

    tracker_id = Column(String(64), primary_key=True)  # TidesTracker UUID
    archived_at = Column(DateTime, default=datetime.now, nullable=False)


# ===================================================================
# ManyChat conversation log
# ===================================================================
#
# Every DM -- inbound and outbound -- between Rising Tides and a
# ManyChat subscriber is logged verbatim in manychat_messages. This is
# separate from OutreachMessage (which tracks per-campaign outreach
# state): a subscriber may have dozens of raw messages but only one
# OutreachMessage per campaign. The raw log powers the DM Inbox, Claude
# intent classification, and conversation-threaded views.
#
# Intents are tagged asynchronously by a Claude Haiku classification
# pass on inbound messages. The set is closed (not free-form) so the
# inbox can reliably filter and Claude can use the tag in later
# decisioning (e.g. which creators to draft follow-ups for).

class ManyChatMessage(Base):
    """A single verbatim DM between Rising Tides and a ManyChat subscriber."""
    __tablename__ = "manychat_messages"
    __table_args__ = (
        UniqueConstraint(
            "subscriber_id",
            "manychat_message_id",
            name="uq_manychat_message_id",
        ),
    )

    id = Column(Integer, primary_key=True)
    subscriber_id = Column(String(100), nullable=False, index=True)
    username = Column(String(255), default="", index=True)
    platform = Column(String(20), default="tiktok")  # tiktok | instagram | messenger
    direction = Column(String(10), nullable=False, index=True)  # in | out
    text = Column(Text, default="")
    manychat_message_id = Column(String(100), default="")
    flow_ns = Column(String(100), default="")  # which ManyChat flow produced this
    campaign_slug = Column(String(255), default="", index=True)  # context if known
    received_at = Column(DateTime, default=datetime.now, index=True)

    # Claude intent classification (nullable -- set asynchronously)
    intent = Column(String(50), default="", index=True)
    intent_confidence = Column(Float, default=0.0)
    extracted = Column(JSONB, default=dict)  # {rate, email, paypal, song, ...}
    classified_at = Column(DateTime, nullable=True)

    def to_dict(self):
        return {
            "id": self.id,
            "subscriber_id": self.subscriber_id or "",
            "username": self.username or "",
            "platform": self.platform or "tiktok",
            "direction": self.direction or "in",
            "text": self.text or "",
            "manychat_message_id": self.manychat_message_id or "",
            "flow_ns": self.flow_ns or "",
            "campaign_slug": self.campaign_slug or "",
            "received_at": self.received_at.isoformat() if self.received_at else "",
            "intent": self.intent or "",
            "intent_confidence": self.intent_confidence or 0.0,
            "extracted": self.extracted or {},
            "classified_at": self.classified_at.isoformat() if self.classified_at else "",
        }


# ===================================================================
# Notion master pages mirror (RTA-6) + sync log (RTA-7)
# ===================================================================
#
# Mirror of the canonical attribution Notion DB. The Hub queries this
# locally so the scrape pipeline can resolve label + booker from an
# account_username without hitting Notion. The sync service (RTA-8)
# populates these; the resolver (RTA-9) reads from them. This file is
# schema-only -- no app code reads/writes here yet.
#
# Password is intentionally NOT mirrored (security).

class NotionMasterPage(Base):
    """Row-for-row mirror of one page in the Notion master attribution DB."""
    __tablename__ = "notion_master_pages"

    notion_page_id = Column(UUID(as_uuid=True), primary_key=True)
    account_username = Column(Text, nullable=False)        # join key with our DB
    notion_group = Column(Text)                            # WARNER | ATLANTIC | INTERNAL
    notion_subgroup = Column(Text)                         # e.g. "Warner UGC", "Jack Harlow (Atlantic)"
    poster = Column(Text)                                  # free text, normalize on read
    account_type = Column(Text)                            # TRUCK | POV | Coffee | slideshow | silhouette | meme
    page_type = Column(Text)                               # Lyric page | UGC page | Artist burner page
    content_engine = Column(Text)                          # Kingmaker | Flow Stage
    pipeline = Column(Text)                                # King Maker Tech | Flow Stage
    status = Column(Text)                                  # New — Pending Setup | In Production | ...
    page_url = Column(Text)
    email = Column(Text)
    notes = Column(Text)
    go_live_date = Column(Date)
    is_complete = Column(Boolean, default=False)
    notion_last_edited_at = Column(DateTime(timezone=True))
    synced_at = Column(DateTime(timezone=True), nullable=False, default=datetime.now)


class NotionSyncLog(Base):
    """Audit row for each Notion -> Hub sync run."""
    __tablename__ = "notion_sync_log"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    started_at = Column(DateTime(timezone=True), nullable=False)
    finished_at = Column(DateTime(timezone=True))
    sync_type = Column(Text, nullable=False)               # full | webhook | manual
    pages_fetched = Column(Integer)
    pages_added = Column(Integer)
    pages_updated = Column(Integer)
    pages_deleted = Column(Integer)
    memberships_added = Column(Integer)
    memberships_removed = Column(Integer)
    errors = Column(JSONB)                                 # list of {row_id, error_kind, detail}
    triggered_by = Column(Text)                            # cron | manual:<user> | webhook


# ===================================================================
# Tides Tracker public-API pull audit (RTA-42)
# ===================================================================
#
# One row per cron tick. Mirrors the `notion_sync_log` shape so the two
# audit trails share an operational mental model. Per-tracker outcomes
# live in `errors` (list of {tracker_id, error_kind, detail}) — including
# the success entries so we can tell "tried 49, got 47 ok, 2 failed"
# from a single row instead of joining against another table.

class TidesTrackerSyncLog(Base):
    """Audit row for each Tides Tracker stats-pull run."""
    __tablename__ = "tides_tracker_sync_log"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    started_at = Column(DateTime(timezone=True), nullable=False)
    finished_at = Column(DateTime(timezone=True))
    sync_type = Column(Text, nullable=False)               # pull | manual
    trackers_total = Column(Integer)
    trackers_succeeded = Column(Integer)
    trackers_failed = Column(Integer)
    submissions_fetched = Column(Integer)
    errors = Column(JSONB)                                 # list of {tracker_id, error_kind, detail}
    triggered_by = Column(Text)                            # cron | manual:<user>


class TidesTrackerStatsCache(Base):
    """Postgres-backed L2 for the Tides Tracker stats cache (CAMP-9).

    The request-path cache in services/campaign_stats.py is a per-worker
    in-process dict — it's blown away on every Railway redeploy and not shared
    across the 4 gunicorn workers. This table persists the cached submissions
    so a fetch by ANY worker warms the cache for ALL workers, and the cache
    survives restarts. The in-process dict stays as a fast L1 in front of this.
    """
    __tablename__ = "tides_tracker_stats_cache"

    tracker_id = Column(String(100), primary_key=True)
    submissions_json = Column(JSONB, nullable=False)        # list[asdict(Submission)]
    api_fetched_at = Column(Text, default="")              # API's reported fetched_at
    # timezone-aware default — _is_fresh() subtracts against datetime.now(utc),
    # and a naive default would make any default-omitting insert poison that
    # subtraction with a TypeError (naive vs aware).
    fetched_at = Column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(_timezone.utc),
    )
    # Precomputed rollups of submissions_json, written on every upsert.
    # The campaigns LIST endpoint only ever needs these sums — parsing the
    # full submissions blob (up to ~800KB per tracker, ~29k rows across the
    # table) per L1-miss was measured at ~3s of the finished-list request
    # after every deploy, and those 3-4s requests then queued behind each
    # other on 4 sync workers into 12-21s walls. NULL means a legacy row
    # written before these columns existed — readers fall back to parsing
    # the blob, and the next cache write heals the row.
    agg_views = Column(BigInteger, nullable=True)
    agg_likes = Column(BigInteger, nullable=True)
    agg_comments = Column(BigInteger, nullable=True)
    agg_shares = Column(BigInteger, nullable=True)
    agg_post_count = Column(Integer, nullable=True)


# ---------------------------------------------------------------------------
# Creator Library (CAMP-LIB)
#
# The Creator Database aggregates bookings on the fly, so a creator only
# exists there once they've been hired and anything you record about them
# has to live on a per-campaign row. The Library models the *person*:
#   Niche / CreatorNiche  — a custom, user-owned vocabulary, tagged per person
#   CreatorProfile        — rate memory, working notes, cached tracker stats
#
# Usernames are stored lowercased throughout and used as the join key, since
# that is the only stable identifier shared across campaigns and trackers.
# ---------------------------------------------------------------------------

class Niche(Base):
    """One entry in the niche vocabulary.

    Deliberately a table and not a constant: the whole point is that Jake can
    invent "pinterest moodboard" mid-session without a deploy. Names are
    stored lowercased so "Gym" and "gym" can't both exist.
    """
    __tablename__ = "niches"

    id = Column(Integer, primary_key=True)
    name = Column(String(80), nullable=False, unique=True, index=True)
    created_at = Column(DateTime, default=datetime.now)

    def to_dict(self, count: int = 0):
        return {
            "id": self.id,
            "name": self.name or "",
            "count": count,
            "created_at": self.created_at.isoformat() if self.created_at else "",
        }


class CreatorNiche(Base):
    """Join row: this creator carries this niche.

    A creator can hold many niches and a niche many creators, so tagging one
    creator never rewrites another's tags — the failure mode of storing tags
    as a JSON blob on each booking row.
    """
    __tablename__ = "creator_niches"
    __table_args__ = (
        UniqueConstraint("username", "niche_id", name="uq_creator_niche"),
    )

    id = Column(Integer, primary_key=True)
    username = Column(String(255), nullable=False, index=True)
    niche_id = Column(
        Integer, ForeignKey("niches.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    created_at = Column(DateTime, default=datetime.now)


class CreatorProfile(Base):
    """Per-person library record.

    Exists for creators who have never been booked (scouted off the platform)
    as well as for everyone in the booking history, so the Library can be a
    real roster rather than a view over past invoices.
    """
    __tablename__ = "creator_profiles"

    username = Column(String(255), primary_key=True)
    display_username = Column(String(255), default="")
    platform = Column(String(20), default="tiktok")

    # Rate memory. `rate_override` is what Jake typed; `rate_override_at`
    # timestamps it so a *newer* real booking can supersede it. See
    # services/creator_library.effective_rate for the resolution rule.
    rate_override = Column(Float, nullable=True)
    rate_override_at = Column(DateTime, nullable=True)

    slow = Column(Boolean, default=False)
    note = Column(Text, default="")
    paypal_email = Column(String(255), default="")

    # Tracker-derived performance, refreshed by the stats job. Cached because
    # rebuilding it means walking every tracker — far too slow per request.
    stats = Column(JSONB, default=dict)
    followers = Column(Integer, default=0)
    stats_updated_at = Column(DateTime, nullable=True)

    # Cover image of the creator's most recent tracked post. Not a true
    # profile picture — TikTok's oEmbed stopped returning author thumbnails
    # and the Cobrand author payload comes back empty — but these are
    # durable cobrand-public URLs that never expire, and a real image beats
    # coloured initials for recognising someone at a glance.
    avatar_url = Column(Text, default="")

    # Payout destination, confirmed by the creator through their private
    # link (/payout#<token>). Supersedes `paypal_email` here and the
    # per-booking `creators.paypal_email`, which drifted across rows.
    # Deliberately NOT in to_dict(): the library API is unauthenticated and
    # the token is a bearer credential. Admin access goes through
    # blueprints/payouts.py, which requires PAYOUT_ADMIN_KEY.
    payout_method = Column(String(20), default="")
    payout_destination = Column(String(255), default="")
    payout_token = Column(String(64), nullable=True, unique=True, index=True)
    payout_updated_at = Column(DateTime, nullable=True)
    payout_confirmed_by_creator = Column(Boolean, default=False)
    # Set when an EXISTING destination is replaced; cleared by Jake once
    # reviewed in the Hub. A changed destination is the dangerous event.
    payout_change_flagged = Column(Boolean, default=False)
    # '' = automatic (6+ delivered campaigns = trusted), or a manual
    # 'trusted' / 'standard' override set on the Payouts page.
    trust_override = Column(String(16), default="")

    added_at = Column(DateTime, default=datetime.now)

    def to_dict(self):
        return {
            "username": self.display_username or self.username or "",
            "platform": self.platform or "tiktok",
            "rate_override": self.rate_override,
            "rate_override_at": (
                self.rate_override_at.isoformat() if self.rate_override_at else ""
            ),
            "slow": bool(self.slow),
            "note": self.note or "",
            "paypal_email": self.paypal_email or "",
            "stats": self.stats or {},
            "followers": self.followers or 0,
            "avatar_url": self.avatar_url or "",
            "stats_updated_at": (
                self.stats_updated_at.isoformat() if self.stats_updated_at else ""
            ),
        }


class CreatorPayoutEvent(Base):
    """Append-only audit trail for payout destinations.

    Every create / change / confirm / token issue writes one row, keeping the
    old value rather than overwriting it silently, so "when did this change
    and from what" always has an answer.
    """
    __tablename__ = "creator_payout_events"

    id = Column(Integer, primary_key=True)
    username = Column(String(255), nullable=False, index=True)
    # created | changed | confirmed | backfilled | token_issued |
    # token_rotated | flag_cleared
    event = Column(String(32), nullable=False)
    # creator_link | backfill | admin
    source = Column(String(32), nullable=False)
    old_method = Column(String(20), default="")
    old_destination = Column(String(255), default="")
    new_method = Column(String(20), default="")
    new_destination = Column(String(255), default="")
    client_ip = Column(String(64), default="")
    created_at = Column(DateTime, default=datetime.now, index=True)

    def to_dict(self):
        return {
            "id": self.id,
            "username": self.username,
            "event": self.event,
            "source": self.source,
            "old_method": self.old_method or "",
            "old_destination": self.old_destination or "",
            "new_method": self.new_method or "",
            "new_destination": self.new_destination or "",
            "created_at": self.created_at.isoformat() if self.created_at else "",
        }


class BookingPaymentMark(Base):
    """Payment-readiness marks for one booking (campaign + creator + platform).

    Kept OUT of the `creators` table on purpose: db.save_creators deletes and
    re-inserts every booking row on each edit, which would wipe these marks
    and change row ids. Keyed by natural identity instead.

    ready_reason: trusted_confirmed (trusted creator accepted the booking —
    paid up front) | manual (Jake marked it ready, e.g. partial delivery).
    """
    __tablename__ = "booking_payment_marks"
    __table_args__ = (
        UniqueConstraint("campaign_id", "username", "platform", name="uq_booking_payment_mark"),
    )

    id = Column(Integer, primary_key=True)
    campaign_id = Column(
        Integer, ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False, index=True,
    )
    username = Column(String(255), nullable=False, index=True)  # normalized
    platform = Column(String(20), nullable=False, default="tiktok")
    ready_at = Column(DateTime, nullable=True)
    ready_reason = Column(String(32), default="")
    note = Column(Text, default="")
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)


# A booking may be in at most one item with these statuses (enforced by a
# partial unique index) — the hard "never pay twice" rail.
OPEN_PAYOUT_ITEM_STATUSES = ("queued", "pending", "succeeded", "unclaimed", "review")
_OPEN_ITEM_SQL = "status IN ('queued', 'pending', 'succeeded', 'unclaimed', 'review')"


class PayoutBatch(Base):
    """One payment run (e.g. today's). Jake approves it; nothing is sent
    until he does. PayPal/Venmo items go through the PayPal Payouts API;
    Cash App / other items are a manual checklist."""
    __tablename__ = "payout_batches"

    id = Column(Integer, primary_key=True)
    # draft -> sent (API lane submitted) -> closed (every item settled), or cancelled
    status = Column(String(20), nullable=False, default="draft", index=True)
    sender_batch_id = Column(String(64), nullable=False, unique=True)  # PayPal idempotency key
    paypal_batch_id = Column(String(64), default="")
    paypal_env = Column(String(10), default="")
    created_at = Column(DateTime, default=datetime.now, index=True)
    approved_at = Column(DateTime, nullable=True)
    last_synced_at = Column(DateTime, nullable=True)
    error = Column(Text, default="")

    items = relationship("PayoutItem", back_populates="batch", order_by="PayoutItem.id")


class PayoutItem(Base):
    """One booking's payment inside a batch, with the destination snapshot
    used. This is the record of what was paid, where, and when."""
    __tablename__ = "payout_items"
    __table_args__ = (
        Index(
            "uq_payout_items_open_booking", "campaign_id", "username", "platform",
            unique=True,
            postgresql_where=text(_OPEN_ITEM_SQL),
            sqlite_where=text(_OPEN_ITEM_SQL),
        ),
    )

    id = Column(Integer, primary_key=True)
    batch_id = Column(Integer, ForeignKey("payout_batches.id", ondelete="CASCADE"), nullable=False, index=True)
    campaign_id = Column(Integer, ForeignKey("campaigns.id", ondelete="SET NULL"), nullable=True, index=True)
    campaign_title = Column(String(500), default="")
    username = Column(String(255), nullable=False, index=True)
    platform = Column(String(20), nullable=False, default="tiktok")
    amount = Column(Float, nullable=False)
    currency = Column(String(3), default="USD")
    method = Column(String(20), nullable=False)
    destination = Column(String(255), nullable=False)
    lane = Column(String(10), nullable=False)  # api | manual
    # queued | pending | succeeded | failed | unclaimed | review | sandbox_ok | removed
    status = Column(String(20), nullable=False, default="queued", index=True)
    provider_status = Column(String(32), default="")
    provider_item_id = Column(String(64), default="")
    error = Column(Text, default="")
    paid_at = Column(DateTime, nullable=True)

    batch = relationship("PayoutBatch", back_populates="items")

    def to_dict(self):
        return {
            "id": self.id,
            "campaign": self.campaign_title or "",
            "campaign_id": self.campaign_id,
            "username": self.username,
            "platform": self.platform,
            "amount": round(self.amount or 0, 2),
            "method": self.method,
            "destination": self.destination,
            "lane": self.lane,
            "status": self.status,
            "provider_status": self.provider_status or "",
            "error": self.error or "",
            "paid_at": self.paid_at.isoformat() if self.paid_at else "",
        }


class ClientCampaignSubmission(Base):
    __tablename__ = "client_campaign_submissions"
    __table_args__ = (UniqueConstraint("client_id", "idempotency_key"),)

    id = Column(String(36), primary_key=True)
    client_id = Column(String(100), nullable=False)
    idempotency_key = Column(String(128), nullable=False)
    brief = Column(JSONB, nullable=False)
    status = Column(String(20), nullable=False, default="pending_review")
    created_at = Column(DateTime, nullable=False)
    campaign_id = Column(
        Integer, ForeignKey("campaigns.id", ondelete="SET NULL"), unique=True
    )


class AccountIdentity(Base):
    """Permanent identity and read health for one booked social account.

    Keyed by the handle as booked (lowercase, no @). The booked handle is the
    payout and booking key, so it is never rewritten here: when TikTok says the
    account now answers to another handle, ``current_handle`` records it and the
    scraper follows the permanent ``sec_uid`` instead.
    """
    __tablename__ = "account_identities"
    __table_args__ = (
        UniqueConstraint("platform", "handle", name="uq_account_identity_handle"),
    )

    id = Column(Integer, primary_key=True)
    platform = Column(String(20), nullable=False, default="tiktok")
    handle = Column(String(255), nullable=False, index=True)
    user_id = Column(String(64), nullable=True, index=True)
    sec_uid = Column(Text, nullable=True)
    current_handle = Column(String(255), default="")
    # ok | renamed | unconfirmed_not_found | deleted | private | restricted | blocked
    # | rate_limited | timeout | extractor_broken | profile_hidden | unknown | unchecked
    label = Column(String(32), default="unchecked")
    label_detail = Column(Text, default="")
    last_ok_at = Column(DateTime, nullable=True)
    last_ok_tier = Column(String(32), default="")
    last_checked_at = Column(DateTime, nullable=True)
    fail_streak = Column(Integer, default=0)
    first_seen_at = Column(DateTime, nullable=True)
    # Escalation shown to a person, at most once per state: "" or the label
    # that was escalated. Cleared by the next successful read.
    escalated_label = Column(String(32), default="")
    escalated_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, nullable=True)

    def to_dict(self):
        return {
            "platform": self.platform or "tiktok",
            "handle": self.handle or "",
            "user_id": self.user_id or "",
            "has_sec_uid": bool(self.sec_uid),
            "current_handle": self.current_handle or "",
            "label": self.label or "unchecked",
            "label_detail": self.label_detail or "",
            "last_ok_at": self.last_ok_at.isoformat() if self.last_ok_at else None,
            "last_ok_tier": self.last_ok_tier or "",
            "last_checked_at": self.last_checked_at.isoformat() if self.last_checked_at else None,
            "fail_streak": self.fail_streak or 0,
            "escalated_label": self.escalated_label or "",
        }

"""Application configuration from environment variables."""
import os


def _secret_key() -> str:
    key = os.environ.get("SECRET_KEY")
    if key is not None and key.strip():
        return key
    if os.environ.get("RAILWAY_ENVIRONMENT") is not None:
        raise RuntimeError("SECRET_KEY must be set in production (Railway)")
    return os.urandom(24).hex()


class Config:
    SECRET_KEY = _secret_key()
    DATABASE_URL = os.environ.get("DATABASE_URL", "")
    CORS_ORIGINS = os.environ.get("CORS_ORIGINS", "http://localhost:5173").split(",")
    NOTION_API_KEY = os.environ.get("NOTION_API_KEY", "")
    NOTION_CRM_DATABASE_ID = os.environ.get(
        "NOTION_CRM_DATABASE_ID", "1961465b-b829-80c9-a1b5-c4cb3284149a"
    )
    IS_RAILWAY = os.environ.get("RAILWAY_ENVIRONMENT") is not None

    HUB_STAFF_AUTH_ENABLED = os.environ.get("HUB_STAFF_AUTH_ENABLED", "").strip().lower() in {"1", "true", "yes"}
    # The team password staff sign in with, alongside a company email address.
    HUB_STAFF_PASSWORD = os.environ.get("HUB_STAFF_PASSWORD", "")
    HUB_STAFF_EMAIL_DOMAINS = os.environ.get("HUB_STAFF_EMAIL_DOMAINS", "risingtidesent.com")
    HUB_STAFF_SESSION_DAYS = int(os.environ.get("HUB_STAFF_SESSION_DAYS", "7") or 7)
    HUB_STAFF_SERVICE_GRANTS = os.environ.get("HUB_STAFF_SERVICE_GRANTS", "{}")
    # JSON list of "METHOD endpoint" operations integrations still call without
    # a key. They stay open (and logged) until each caller is given a grant.
    HUB_STAFF_OPEN_OPERATIONS = os.environ.get("HUB_STAFF_OPEN_OPERATIONS", "[]")

    CLIENT_CAMPAIGN_ID = os.environ.get("CLIENT_CAMPAIGN_ID", "")
    CLIENT_CAMPAIGN_API_KEY = os.environ.get("CLIENT_CAMPAIGN_API_KEY", "")
    # Read-only clients can list and read their linked campaigns but not submit briefs.
    CLIENT_CAMPAIGN_READ_ONLY = os.environ.get("CLIENT_CAMPAIGN_READ_ONLY", "").strip().lower() in {"1", "true", "yes"}

    # Slack integration
    SLACK_BOT_TOKEN = os.environ.get("SLACK_BOT_TOKEN", "")
    SLACK_SIGNING_SECRET = os.environ.get("SLACK_SIGNING_SECRET", "")
    SLACK_BOOKING_CHANNEL = os.environ.get("SLACK_BOOKING_CHANNEL", "")

    # Anthropic Claude API (for Slack message parsing)
    ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")

    # ManyChat provider credential (server-side only)
    MANYCHAT_API_KEY = os.environ.get("MANYCHAT_API_KEY", "")

    # Apify (TikTok scraping via clockworks/tiktok-scraper)
    APIFY_API_TOKEN = os.environ.get("APIFY_API_TOKEN", "")

    # Scheduler (daily cron)
    SCHEDULER_ENABLED = os.environ.get("SCHEDULER_ENABLED", "false").lower() == "true"
    CAMPAIGN_REFRESH_SCHEDULER_ENABLED = (
        os.environ.get("CAMPAIGN_REFRESH_SCHEDULER_ENABLED", "true").lower() == "true"
    )
    SLACK_CRON_CHANNEL = os.environ.get("SLACK_CRON_CHANNEL", "")
    SLACK_SOUNDS_CHANNEL = os.environ.get("SLACK_SOUNDS_CHANNEL", "")
    CRON_HOUR = int(os.environ.get("CRON_HOUR", "6"))
    CRON_MINUTE = int(os.environ.get("CRON_MINUTE", "0"))

    # TidesTracker integration
    TIDESTRACKER_API_URL = os.environ.get("TIDESTRACKER_API_URL", "")
    TIDESTRACKER_SERVICE_KEY = os.environ.get("TIDESTRACKER_SERVICE_KEY", "")
    TIDESTRACKER_BASE_URL = os.environ.get("TIDESTRACKER_BASE_URL", "")

    # Content Posting Lab (for Sound Assignments proxy)
    CONTENT_LAB_URL = os.environ.get(
        "CONTENT_LAB_URL",
        "https://risingtides-content-lab-production.up.railway.app",
    ).rstrip("/")
    CONTENT_LAB_HUB_API_KEY = os.environ.get("CONTENT_LAB_HUB_API_KEY", "")

    # Hub write key (server-to-server auth for write endpoints)
    HUB_WRITE_KEY = os.environ.get("HUB_WRITE_KEY", "")
    # Sound Assignments operator password (browser login; ≥32 chars, distinct from HUB_WRITE_KEY)
    SOUND_ASSIGNMENTS_OPERATOR_PASSWORD = os.environ.get("SOUND_ASSIGNMENTS_OPERATOR_PASSWORD", "")

    # Creator payouts (Round 1). PAYOUT_ADMIN_KEY gates the admin endpoints
    # and the Hub's Payouts page; unset = admin endpoints return 503.
    PAYOUT_ADMIN_KEY = os.environ.get("PAYOUT_ADMIN_KEY", "")
    # Creator-only address (e.g. creators.risingtidesviral.com). When set,
    # that host serves ONLY the creator dashboard (utils/creator_host.py) and
    # new creator links use it instead of the Hub's address.
    CREATOR_HOST = os.environ.get("CREATOR_HOST", "").strip().lower()
    PUBLIC_BASE_URL = os.environ.get(
        "PUBLIC_BASE_URL",
        f"https://{CREATOR_HOST}" if CREATOR_HOST else "https://campaignhub.risingtidesviral.com",
    ).rstrip("/")

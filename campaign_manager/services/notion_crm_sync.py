"""Compatibility entry points for the shared Notion CRM sync.

Keep persisted scheduler references to this module callable while using the
same intake safeguards and refresh cursor as the manual route and scheduler.
"""


def sync_crm_campaigns(*, scheduled=False):
    """Import Client rows and refresh CRM-owned campaign fields."""
    from campaign_manager.blueprints.webhooks import sync_crm_campaigns as sync

    return sync(scheduled=scheduled)


def run_notion_crm_sync():
    """Poll the CRM through the scheduler's guarded, request-free entry point."""
    from campaign_manager.services.scheduler import run_notion_crm_sync as run

    return run()

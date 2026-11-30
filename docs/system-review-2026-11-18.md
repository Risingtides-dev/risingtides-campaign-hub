# Campaign Hub system review

November 18, 2026

The client API pilot is implemented against the revision currently running in production. The client service has its own Flask entry point and staff review happens inside Hub. The existing staff Hub still answers some internal JSON requests without credentials. Protect that origin before issuing the pilot key.

## Release and access

| Surface | Evidence | Disposition |
| --- | --- | --- |
| Staff reads | The production campaign list, booking inbox, and cron status returned HTTP 200 JSON without credentials. | **Block client rollout.** Require staff identity on the Hub and direct origins. Preserve scoped service access for known integrations. |
| Staff writes | The application factory relies on individual route guards. Staff authentication coverage varies across the campaign, booking inbox, cron, and webhook blueprints. | **Review and protect before rollout.** Staff-write exposure is a source finding. Production write probes would modify data or dispatch jobs. |
| Creator and payout access | The production payout admin creator list returned HTTP 401 without credentials. Source has creator-link tokens and a creator-host path allowlist. A request to the example creator hostname did not reach the application. | Confirm the actual creator origin and existing token flows after applying staff access controls. |
| Client API | Separate factory registers only health and two versioned campaign routes. Local tests cover bearer authentication, foreign IDs, idempotency, staff review, and round-safe reporting. | Roll out only after the staff access boundary is verified. |
| Deployment | Railway reports the Hub service and Postgres online. Successful deployment is `ddf2e812-c559-4f4f-b962-e1590fe2ecf3` at commit `310e0fbdfd351e0d8faf72b4aafdd5ff0a993256`. Public health reports database active and schema repair OK. | Pilot branch is local. The hosted app remains on the reviewed base revision. |

## Workflows and data

| Area | Evidence | Remaining verification |
| --- | --- | --- |
| Campaign intake and CRM | Notion is the source for client relationships and campaign metadata. The pilot stages requests in PostgreSQL and staff links the existing Hub campaign after review. | Confirm a staff operator can complete an end-to-end canary after the access change. Verify integration credentials and avoid duplicate Hub and CRM campaigns when approving. |
| Booking and creator operations | Existing Wizard, creator library, platform-specific rate and booking-efficiency regression suites cover the version under review. | Verify the operator journeys with a designated account and actual production configuration. |
| Tracker and reporting | The existing report applies campaign-round windows and uses the tracker cache or scraper fallback. The pilot returns public post links and source and freshness fields. | Compare one approved campaign against the tracker and actual posts. Cached totals and an empty report need distinct interpretation by clients. |
| Scheduler and local scraper | Recent production receipts report campaign refresh `1346`, library stats `1345`, and internal scrape `1343` completed. Source protects hosted jobs with PostgreSQL leases and records delegated acknowledgments separately. | Correlate Mac and hosted ownership for the same window. Check provider freshness against one campaign per tracking source. |
| Payments | Source and tests cover operator authentication, one dispatch attempt, reservation on uncertain outcomes, original-receipt reconciliation, and guarded settlement. Production rejected the sampled anonymous admin read. | Verify provider readiness and approved operator workflows in sandbox or through existing receipts. |
| Backup and recovery | Railway reports the backup cron completed. | Verify artifact age and restore into a disposable database before treating recovery as proven. |
| Release checks | The reviewed main revision passed the [hosted backend and scraper workflow](https://github.com/Risingtides-dev/risingtides-campaign-hub/actions/runs/43900277533). The pilot checkout passed 275 frontend tests and the production frontend build. Frontend lint reports one existing error in `CampaignHeader.tsx` and 13 warnings. | Add frontend checks and the PostgreSQL integration cases to hosted verification. |

## Rollout order

1. Inventory legitimate staff, creator, and service callers. Apply staff authentication and verify denial on the canonical and direct Hub origins while preserving authenticated integrations and creator routes.
2. Apply the additive submissions table through the internal Hub release. Run the API-only service on a dedicated origin with a restricted database role, TLS, ingress rate limits, and its own key.
3. Run a designated submission through duplicate replay, staff approval, tracker comparison, and cross-owner denial. Rotate the key once in a test environment to verify that ownership persists and the retired key is denied.
4. Share the isolated API origin and key after those checks pass. Use the [client API runbook](client-campaign-api.md) for the interface and operator commands.

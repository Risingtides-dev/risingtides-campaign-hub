# Event: Issue #413 — ManyChat draft eligibility and delivery outcome regressions

**Date:** 2026-12-05 04:25 UTC  
**Agent:** Claude (automated, triggered by GitHub issue label `factory`)  
**Branch:** `claude/nice-archimedes-97u7ai`  
**Type:** bug fix + test coverage  
**Area:** `campaign_manager/blueprints/outreach.py`, `tests/backend/`

## Outcome

Two regressions in `send_outreach` fixed and covered by tests:

1. **Whitespace subscriber-ID eligibility** — `manychat_subscriber_id` values that are present but contain only whitespace (e.g. `"   "`, `"\t"`) are now stripped before the absent check, leaving those drafts untouched with the same `"No ManyChat subscriber ID"` diagnostic. Previously only `None`/`""` were treated as absent.

2. **Unified delivery-outcome wording** — The 200 non-success branch now returns `"Delivery outcome unknown; reconcile before retry"` (matching the `RequestException` branch), replacing the stale `"Delivery acceptance was not confirmed; reconcile before retry"`.

## Files changed

- `campaign_manager/blueprints/outreach.py` — whitespace strip on subscriber ID, error wording
- `tests/backend/test_outreach_admission.py` — parametrized absent/empty/whitespace subscriber IDs, mixed-batch test, updated replay parametrize wording
- `tests/backend/test_outreach_truth.py` — exact error-string assertion in `test_http_200_requires_confirmed_success`
- `tests/backend/test_outreach_send_truth.py` — malformed-JSON case, exact wording, false-settlement regression, `caplog` leakage check
- `AGENTS.md` — updated outcome contract and focused test command

## Verification

```
python -m pytest -q tests/backend/test_outreach_truth.py tests/backend/test_outreach_send_truth.py tests/backend/test_outreach_admission.py tests/backend/test_outreach_send.py tests/backend/test_outreach_claim_finish.py tests/backend/test_network_outreach_validation.py
```

All tests pass. Full backend suite green.

## Release limitations

No schema changes. Requires #314 platform migration and deployment-key forwarding before live rollout (pre-existing gate, unchanged).

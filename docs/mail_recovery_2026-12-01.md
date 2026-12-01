# Saved-close mail recovery — 2026-12-01

## Observed production failures

- Stock job `46625969649` started at 11:23 Madrid, outside its normal 23:00–06:00 analysis window. It archived the saved close but did not attempt SMTP. A green job was not delivery evidence.
- Arena job `46531198571` failed at preparation with HTTP 409, before SMTP. The original response detail is unavailable. Current provider checks did not reproduce that failure; no quality rule has been removed on the basis of an assumed cause.
- An independent later update settled the already-recorded November 30 round. By the time recovery was requested on December 1, the new opening had passed. New retrospective plans are forbidden.

## Changes

1. Normal nightly analysis window is unchanged. Explicit delayed catch-up sends the exact immutable latest completed saved close, marked as delayed, without providers, models, trades or notification-state changes.
2. The normal owner/recipient/session delivery claim is reused. Reserved, uncertain, failed or accepted attempts are never reset by recovery. Only SMTP DATA acceptance counts as sent; a failure during QUIT retains acceptance.
3. Group-comparison preferences remain unchanged. A personal-only catch-up visibly states that the group comparison was not regenerated.
4. Arena data hands its exact report identity to the mail stage. After opening, the recovery workflow may request a separately labelled status digest, never new decisions or settlement.
5. Arena status mail uses its own persistent summary claim, also respects normal mail claims, validates the report twice under the lease, and preserves every round, holding and pending plan.
6. Quality failures receive safe diagnostic categories instead of a generic SMTP diagnosis. They are not blindly retried.

## Validation boundaries

| Environment | Coverage | Evidence |
| --- | --- | --- |
| Synthetic Python | Exact report identity/date, two owners, partial data, empty/malformed reports, disabled preferences, duplicate claims, SMTP uncertainty and post-DATA errors | `test_saved_digest_delivery.py`, `test_saved_digest_cli.py`, `test_arena_status_recovery.py`, existing nightly and SMTP tests |
| Synthetic Worker | 75 passing Node tests, including 18 new status-mail cases; zero quote/model/settlement calls during status recovery; pause, stale handoff and reservation guards | Arena source commit `1b801f10d67f1d0a7e2fcd606296d60d22314342` |
| Real provider, read only | Six bounded November 30 history/event queries; coherent returned bars at test time | Does not establish what the provider returned during the original failure |
| Production publication | Arena deployed successfully with unchanged owner-only access | Deployment `appgdep_6b0eecd2e50c8191880fa8718450e1f5` |

The authenticated browser was unavailable because the native control process was denied OS access. No browser validation is claimed. Final production delivery must be verified separately through the workflow, persistent sent/accepted records and SMTP evidence, never from a green job or a login screen alone.

The existing recovery workflow supports an explicit `recover_stock` input. The unique merge marker `[mail-recovery-20261201]` authorizes the user's requested recovery on this publication; ordinary source pushes cannot send mail through that trigger. All sends retain the existing recipient configuration and persistent claims.

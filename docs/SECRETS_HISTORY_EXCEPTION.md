# Owner-approved exception: `secrets-history` on PRs #48 and #49 (14 Dec 2026)

## What fails and why

The required `secrets-history` check (gitleaks 8.30.1, whole history, `--redact`) reports 7 findings on both PRs. All 7 are in
three intermediate commits of `phase5-accounting-review`, written during the 14 Dec review rounds:

| Rule | File | Line | Commit |
|---|---|---|---|
| generic-api-key | backend/tests/bool_fee_venue.py | 26 | 8f23701 |
| generic-api-key (×2) | backend/tests/bool_fee_venue.py | 27 | 8f23701 |
| generic-api-key | backend/tests/test_unreadable_response_handling.py | 24 | 8f23701 |
| generic-api-key | backend/tests/test_unreadable_response_handling.py | 188 | 8f23701 |
| stripe-access-token | backend/tests/secret_scan.py | 9 | 079b438 |
| stripe-access-token | backend/tests/test_validation_evidence_secrets.py | 23 | c8211a0 |

## Verification (all must hold for the exception to apply)

1. **Fake.** Every flagged value is an invented test fixture (a fake venue API key, listen key and request signature, and a
   Stripe-shaped test string). None was ever a real credential; `git log -S` shows each first appeared in the commits above.
2. **Absent from the final snapshots.** Commit `0f9ad65` replaced every fixture that still embedded an old value with unrelated
   fake values (test fixtures only). On both PR heads, `git grep` finds 0 occurrences of each old value or fragment:
   `LIVE-KEY-0123456789`, `KEY-0123456789`, `lk-0123456789`, `sk_live_51HxQp`, `51HxQpLEAK`, `9f8e7d6c5b4a`, `9f8e7d`.
   The repository working-tree scan (`scripts/scan_secrets.py`) reports 0 findings.
3. **Only the known findings.** Before each merge, the latest `secrets-history` run on the PR head must report exactly these 7
   findings (same rule, file, line and commit) and nothing else. Every other required check must pass.

## What the exception allows

- An admin bypass of the `secrets-history` check **only**, for a **squash merge** of #48 and then of #49. A squash merge puts
  only the final file contents on `main`, so the three flagged commits never enter `main`'s history, and `secrets-history` on
  `main` stays clean.
- Nothing else. `.gitleaks.toml`, the scanner rules, the branch protection settings and Git history are unchanged; nothing is
  force-pushed. Any other failing check, or any finding not in the table above, voids the exception.

## After merging

`secrets-history` must pass on `main` after each squash merge. If it does not, stop and report it to the owner.

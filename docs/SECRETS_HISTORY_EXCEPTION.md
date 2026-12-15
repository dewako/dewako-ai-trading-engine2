# Owner-approved exception: `secrets-history` on PRs #48 and #49 (14-15 Dec 2026)

This note records a one-off exception to a required check. It deliberately does not quote any of the flagged test values.

## What failed and why

The required `secrets-history` check (gitleaks 8.30.1, `--redact`) reported 7 findings. All 7 are fake test fixtures in three
intermediate commits of the branch `phase5-accounting-review` (PR #48), written during the 14 Dec review rounds:

| Rule | File | Line | Commit |
|---|---|---|---|
| generic-api-key | backend/tests/bool_fee_venue.py | 26 | 8f23701 |
| generic-api-key (x2) | backend/tests/bool_fee_venue.py | 27 | 8f23701 |
| generic-api-key | backend/tests/test_unreadable_response_handling.py | 24 | 8f23701 |
| generic-api-key | backend/tests/test_unreadable_response_handling.py | 188 | 8f23701 |
| stripe-access-token | backend/tests/secret_scan.py | 9 | 079b438 |
| stripe-access-token | backend/tests/test_validation_evidence_secrets.py | 23 | c8211a0 |

## Verification done before the exception was used

1. **Fake.** Every flagged value is an invented test fixture (a fake venue API key, listen key and request signature, and a
   Stripe-shaped test string). None was ever a real credential. `git log -S` shows each first appeared in the commits above.
2. **Absent from the final files.** Commit `0f9ad65` replaced every fixture that still held an old value, or a fragment of one, with
   unrelated fake values (test fixtures only). A search of the whole tree at both PR heads found none of the old values or
   fragments, and `scripts/scan_secrets.py` reported 0 findings. (This note used to quote the values in a proof line, which put
   them back on `main`; they have been removed from it.)
3. **Only the known findings.** The `secrets-history` run on the PR head listed exactly the 7 findings above, and every other
   required check passed.

## What the exception allowed

- An admin bypass of the `secrets-history` check **only**, to squash-merge #48 and then #49.
- Nothing else. `.gitleaks.toml`, the scanner rules, the branch protection settings and Git history are unchanged, nothing was
  force-pushed, and no trading control was touched.

## What happened (corrected)

- #48 was squash-merged on 14 Dec as `0b5970d`; its final files are identical to the verified PR head.
- **An earlier version of this note said a squash merge would keep `secrets-history` clean on `main`. That was wrong.** The CI job
  checks out every branch (`fetch-depth: 0`) and gitleaks scans all of them, not only `main`. The three flagged commits are not on
  `main`, but they still exist on the two PR branches (`phase5-accounting-review` and `windows-preflight`), so `main`'s run
  reported the same 7 findings. Nothing new was found.
- The only way to clear it without touching the scanner or rewriting history is to delete those two branches once their work is
  in `main`. This needs a separate owner approval for each branch, and is not done by this note or by merging #49.

## Conditions

- Any other failing required check, or any finding outside the table above, voids the exception.
- After the two branches are deleted, `secrets-history` must pass on `main`. If it does not, stop and report it to the owner.

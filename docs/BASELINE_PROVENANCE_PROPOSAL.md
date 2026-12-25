# Proposal: proving a qualification baseline existed before its window

**Proposed, not approved, not implemented.** Until a mechanism is approved and built, `scripts/verify_qualification.py` cannot pass any
window. Nothing here applies to the window that started on 23 December 2026.

## The problem
A git commit carries the date the committing computer gives it. `GIT_COMMITTER_DATE` sets it to anything, and pushing the commit later
does not change it. The same holds for author dates, tags and file times. None shows when a baseline was approved.

## Proposed: the merge of the baseline pull request, as GitHub recorded it
The owner merges a pull request that adds the baseline to `main`, before the window starts. The gate then asks GitHub, over its API, and
requires all of:

1. The pull request is in `dewako/dewako-ai-trading-engine2` (fixed in the code), targets `main` and is merged.
2. `merged_at`, set by GitHub's clock, is earlier than the window start.
3. `merged_by` is the owner's account.
4. The baseline file read **from GitHub** at the merge commit has the same input lines as the local file.
5. The merge commit is still part of `main`.
6. That file has not been changed on `main` by a later pull request merged before the start (the last approved version counts).

Any failed request, missing field or disagreement gives NOT ESTABLISHED. No cached answer and no local substitute is accepted.

## What it would prove, and what not
It proves that GitHub recorded these bytes being merged into `main`, by that account, at that time.

It does not prove:
- **that the owner personally decided.** A tool holding the owner's token merges as the owner.
- **anything against GitHub itself**, or against the repository being deleted.
- **that there was only one candidate.** Baselines for several windows could be merged in advance and the best one used later. Proposed
  rule: the gate refuses if `main` held another baseline, merged before the start, whose window overlaps.
- anything about the records made **during** the window: logs, `runs.log` and database can still be edited.

Current settings of `main` (read 25 December): force pushes and deletion are blocked, 12 checks are required, no review is required and
administrators are not bound. An administrator can change these settings.

## Costs
- The gate needs the network and GitHub to be reachable.
- The repository is **public**, so the baseline publishes the database and log paths, including the Windows user name.

## Alternatives not proposed
| Alternative | Why not |
|---|---|
| Local or pushed commit dates, tags | set by the client |
| Signed commits or tags | prove who, not when |
| Third-party timestamp (RFC 3161 or OpenTimestamps) on the file's hash | proves the file existed, not that it was approved; possible later as a second anchor |

## Owner decisions needed
1. Accept the GitHub merge record as the proof of prior approval?
2. Require `merged_by` to be the owner's account?
3. Require a minimum time between merge and window start? None is proposed.
4. Accept the overlap rule above?

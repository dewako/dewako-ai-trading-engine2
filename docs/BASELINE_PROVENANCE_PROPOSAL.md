# Baseline provenance: revised design and failure cases

**For review. Not implemented.** At this commit `scripts/verify_qualification.py` still follows the previous version and cannot pass any
window. Nothing here changes the criteria of the window that started on 23 December 2026.

## 1. What a pass would mean
"GitHub recorded that the owner's **account** merged this baseline into `main` before the window started, and the checks over the records
as they are now passed." It would not mean that the owner personally approved it, or that the records are genuine.

## 2. Three separate statements
| Line | Values |
|---|---|
| `PROVENANCE` | ESTABLISHED, NOT ESTABLISHED |
| `EVIDENCE CHECKS` | MET, NOT MET, PENDING |
| `EVIDENCE INTEGRITY` | NOT VERIFIED, always |

Exit 0 only for ESTABLISHED with MET. Integrity stays NOT VERIFIED beside it.

## 3. Public baseline and private binding
One file per window, `docs/baselines/<start date>-<bot>.md`:

```
Downtime-Policy: downtime-v3 @ <full commit>
Qualification-Window: <start> to <end>        (exactly 30 days)
Scope: PAPER <bot id> <symbol>
Bot-Created: <bots.created_at>
Log-UTC-Offset: <hours>
Binding: <SHA-256 of the local binding file>
```

The binding file stays on the computer, is git-ignored and is never committed:
`{"salt": "<32 random bytes>", "database": "<absolute path>", "log_directory": "<absolute path>"}`

- The hash is over the file's exact bytes. The salt stops anyone guessing the paths from the public hash.
- `--binding FILE` may be given on the command line: a file with a different hash is refused, so it cannot change the inputs.
- The gate prints the hash, never the paths. Output of the two tools and error messages are captured and redacted before printing.
- A lost or altered file cannot be rebuilt: that window stays NOT ESTABLISHED. It needs a backup.

Already public on `main`: the machine name in two documents, and `C:\Users\Dewako\...` as a default in two Windows scripts. This design
adds no more. It does not rewrite history.

## 4. Provenance checks
Let **W** be the window start. All times are GitHub's. Git commit dates are not used.

1. **Repository** is `dewako/dewako-ai-trading-engine2`, checked by its numeric id 1427017442.
2. **History of `main`** is read from GitHub's repository activity list. Every entry's `before` must equal the previous entry's `after`,
   unbroken from the branch's creation to its current head, with no force push, deletion or re-creation. On 25 December: 44 entries,
   back to 20 October, no break.
3. **State at the boundary** H is the `after` of the last entry earlier than W. The baseline must exist at H.
4. **Pull request** (number given as `--pr N`, which only selects what to check): merged; base `main` of this repository; `merged_at`
   strictly before W; `merged_by.id` equal to the configured owner, **46656879** (`dewako`); its merge commit has an activity entry
   strictly before W; it added or changed the baseline file.
5. **Same content** in the file at that merge commit, at H, and locally (byte for byte).
6. **Later changes** on `main` after W do not change the window's inputs. They are reported.

File contents are read with git at commit ids that GitHub supplied, so the number of API requests stays small. Any failed or incomplete
request gives NOT ESTABLISHED. Nothing is cached.

No lead time is required: a merge one second before W passes.

## 5. Overlap
- **Scope:** PAPER, bot id, symbol. **Interval:** start included, end excluded, so windows may touch.
- **Approved baseline:** any file version under `docs/baselines/` that was on `main` at any recorded head, merged by the owner through a
  pull request before its own start. Deleting or editing the file later does not free its interval.
- **Rule:** the first approved merge holds its interval. A later overlapping baseline is refused. Two overlapping baselines in one pull
  request are both refused.
- **23 December window:** 2026-12-23T11:46:08Z to 2027-01-22T11:46:08Z is reserved for `dewako-eth-paper` ETH/USDT. A new window for
  that scope can start no earlier than its end. The old window's own criteria are untouched.
- A failed window still holds its 30 days. There is no withdrawal.

## 6. Failure cases
### Refused or not established
| # | Case | Note |
|---|---|---|
| F1 | GitHub unreachable or rate limited | run again later |
| F2 | Activity history incomplete or a link broken | may be permanent; GitHub documents no retention period |
| F3 | Force push, deletion or re-creation of `main`, at any time | also blocks honest windows afterwards |
| F4 | `merged_at` equal to or after W | |
| F5 | Merged by another account, or merger unknown | |
| F6 | Baseline pushed to `main` without a pull request | |
| F7 | Merged into a branch other than `main` | |
| F8 | File changed or removed between the merge and W | unless a later qualifying pull request made that content |
| F9 | Overlaps an earlier approved baseline, or the reserved window | |
| F10 | Binding file missing, altered or for another computer | |
| F11 | Database or logs moved after the baseline | needs a new baseline and a new window |
| F12 | Local baseline differs from the one at H | |

### Passes although it should not
| # | Case | Possible remedy (not part of this design) |
|---|---|---|
| P1 | **An agent or script merges with the owner's token.** This session's GitHub access is the account `dewako`, id 46656879 | give agents their own GitHub identity |
| P2 | The owner merges without reading, or the pull request changed just before the merge | owner checks the head commit |
| P3 | The bot is renamed, which makes a new scope and avoids the overlap rule | owner notices; or scope by symbol only |
| P4 | The gate is run from modified code | run it from a clean checkout of a reviewed commit |
| P5 | Logs, `runs.log` or database edited, replaced or rebuilt at the same path | periodic hashes published during the window |

## 7. Not verified
- That the logs, `runs.log` and database are complete, unaltered and written by the bot.
- **Which code and strategy version the bot ran** during the window. No check reads it.
- That the computer's clock was right, apart from the gap and candle rules agreeing with it.
- That the candles fetched at evaluation time are those the bot saw.
- That a person, not a tool, approved the merge.
- That GitHub's records are true. They are trusted.

## 8. Decisions needed
1. Is P1 acceptable for now, or must agents get a separate identity before the first baseline?
2. Overlap: first merge wins (proposed), or refuse both?
3. No withdrawal (proposed), or an owner-merged withdrawal that frees the interval from its merge time?
4. Scope: bot and symbol (proposed), or symbol only, which closes P3?
5. May the gate exit 0 while integrity is NOT VERIFIED (proposed), or never?

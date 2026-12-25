# Qualification provenance, runtime reporting and integrity: proposed architecture

**For review. Nothing here is implemented or may be implemented without approval.** The window of 23 December 2026 to 22 January 2027
keeps its original rules; nothing here applies to it.

## 0. Read first
- **No window can qualify until everything in sections 4 to 6 is built, set up and proven by a rehearsal.** Today runtime identity is
  UNKNOWN and integrity NOT VERIFIED.
- The plan needs changes to how the laptop is used: separate Windows accounts, and no agent able to control its desktop.
- **Matching fingerprints never make integrity VERIFIED.** They answer a different question (section 3).
- Nothing may be merged to `main` that changes engine code before 22 January 2027 11:46:08 UTC: the laptop's `setup` pulls `main`.

## 1. Threat model
**Protected against:** AI agents and automation (cloud sessions, browser and desktop control, scripts, scheduled jobs), and accidents
(mistaken commands, edits, updates, restarts, disk or software failure, engine or reporting bugs where an independent check exists).

**Not protected against: a malicious administrator** of the laptop, of the GitHub repositories or of the recorder; malware running with
those rights; GitHub or the operating system lying.

An agent is in scope only if it holds no administrator right, no owner credential and no write access to the protected items. Where that
is not true, the agent is effectively an administrator and nothing below holds.

## 2. Identities
| Identity | May | May not |
|---|---|---|
| Owner, GitHub `dewako` (46656879), a person | approve baselines, administer | be reachable by any agent: token, key, app authorisation or signed-in browser |
| Agent, its own GitHub account or app | push branches, open pull requests | administer; merge a baseline (the gate rejects its id) |
| Recorder, its own GitHub identity | append to the evidence repository only | touch the code repository |
| Windows: owner's daily account (standard user) | use the computer, stop the engine by elevating | write the release, state or recorder folders |
| Windows: engine account | run the engine, write engine state | write the release or recorder folders |
| Windows: recorder service | read everything; write the recorder store | be driven by agent or engine |

No agent tool controls the laptop's desktop. An agent acting in the owner's session has whatever that session has.

## 3. Five statements, never merged
| Statement | Values | Question |
|---|---|---|
| `PROVENANCE` | ESTABLISHED / NOT ESTABLISHED | Did the owner account approve the baseline before the start? |
| `EVIDENCE RESULTS` | MET / NOT MET / PENDING | What do the records show? |
| `RUNTIME IDENTITY` | MATCHED / CHANGED / UNKNOWN | Was what ran the same as what was intended? |
| `EVIDENCE INTEGRITY` | VERIFIED / NOT VERIFIED | Could an agent or accident have altered the records unnoticed? |
| `QUALIFICATION GATE` | CONDITIONS MET / NOT QUALIFIED / BLOCKED / PENDING | |

- Exit 0 only for CONDITIONS MET: ESTABLISHED, MET, MATCHED **and** VERIFIED. 1 NOT QUALIFIED (CHANGED, or results NOT MET after the
  end); 2 nothing verified; 3 BLOCKED or PENDING; 4 rehearsal.
- **CONDITIONS MET is not overall qualification.** The acceptance report decides that. It records only what approved policy already
  gives the owner (interruption acceptance, explanation of NOT_EVALUATED candles; these leave the gate at 3) and cannot override CHANGED,
  NOT VERIFIED, NOT ESTABLISHED or a failed result.
- The gap tool keeps exit 0 for its own narrow checks. The gate reads its structured result, never its exit code as a verdict.

## 4. Provenance and reservation (as decided earlier)
Public baseline `docs/baselines/<start>-<environment>-<symbol>.md`: policy and commit, scope, 30-day window, bot and creation time, log
offset, hash of a private binding file (salt, paths), and the intended identity of section 5.1.
- Approved: merged into `main` by the owner id strictly before the start, on GitHub's clock; history of `main` unbroken from creation,
  no force push; same file at the merge, at the start and locally.
- Scope: environment and symbol. First approved merge wins. Nothing releases dates. The 23 December window reserves PAPER ETH/USDT
  until 22 January 2027 11:46:08 UTC.

## 5. Runtime reporting and binding

### 5.1 Intended identity (in the baseline; a statement of what should run, never evidence of what ran)
| Component | Bound as |
|---|---|
| Engine, strategy, risk, execution, safety, market data, persistence, launcher | one digest over a manifest of every file in a release built from one commit. Per-component digests are for diagnosis only: a change anywhere invalidates |
| Strategy | id, version and class fingerprint, in addition to the file digest |
| Parameters and configuration | digest of the canonical effective values: engine settings, quote guard, risk limits, time stop, bot row, strategy parameters. No secret values |
| Dependencies | an exact lock with package hashes, and a digest of the installed files |
| Interpreter | version, executable and standard library digest |
| Operating system | build number, **recorded, not bound** |

### 5.2 Release
The engine runs from a released folder, not the git working tree: built from the named commit, its own environment installed from the
lock, read-only to every account but the administrator, not touched by `setup`. Started with a cleared environment, isolated mode, no
bytecode writing and no import path outside the release.

### 5.3 Observed identity (from the running system)
Three sources, kept separate and compared:

| Source | Reports | Independence |
|---|---|---|
| Engine, at start | run id, digests of all modules (imported before hashing), interpreter, packages, effective configuration from the live objects, strategy fingerprint | self-report |
| Engine, **at each use** | on every decision, risk check and order: run id, configuration digest and risk-limits version actually used; on each decision also the candle set digest, the last candle and the data provider | self-report |
| Recorder | process start and exit, executable and command line, boot id, its own hash of the release and packages, folder permissions, group membership of the accounts | independent of the engine |

Per field: MATCH, MISMATCH or NOT OBSERVED. NOT OBSERVED is never a match. Sources that disagree make the identity CHANGED.

### 5.4 Detecting restarts and changes, including reverted ones
| What | Mechanism | A reverted change is seen by |
|---|---|---|
| Restart | new run id; recorder's own process events; boot id; chained heartbeat with a sequence number | the run ids and process events remain |
| Files (code, packages, interpreter) | recorder watches the folders and reads the NTFS change journal | journal entries remain; a gap or new journal id gives UNKNOWN |
| Stored configuration (risk limits, time stop, bot row, strategy row) | append-only history written by database triggers; recorder checks the triggers exist | both the change and the reversal are rows |
| Values in memory | digest at each use | only if used while changed. **A change made and reverted between uses, without any of the above, is not seen** (it also affected no decision) |
| Folder permissions, accounts | recorder samples them | only if a sample falls in between |
| Manual actions | every state-changing request and command is recorded with actor | the record remains |

**Invalidating:** any identity difference at any time, and any manual bot enable or disable or incident clearing. Also invalidating, by
the same reasoning (please confirm): manual change of risk limits or time stop, manual order or position close, direct database repair.
**Not invalidating:** a restart with identical identity (an interruption under downtime-v3), the engine's own safety trips, automatic
data-provider fallback (recorded). Recorder data does not alter downtime-v3 verdicts without a policy revision.

### 5.5 Safety always comes first
- Stopping, disabling, clearing and fixing are never delayed, blocked or made conditional on the recorder, the baseline or the window.
- **The engine never refuses to start because of an identity mismatch:** an open position must not lose its stop monitoring. It starts
  and reports; the window is CHANGED.
- The recorder is one-way. If it fails, trading and safety behaviour are unaffected and the window becomes UNKNOWN.
- The owner can always elevate and deploy an urgent fix. The window fails and its dates stay reserved.

## 6. Evidence integrity
### 6.1 Architecture
```
engine account                recorder service                 outside the laptop
engine  --records-->  chain (hash of previous, recorder time)  --hashes--> evidence repository (append-only branch)
logs, runs.log, db    snapshots and hashes of the files        --copies--> private backup
```
The recorder chains each record as it arrives, and publishes the chain head to a separate repository whose branch forbids force push
and deletion, using an identity no agent holds. GitHub's time on each publication bounds when the records existed.

### 6.2 Requirements for VERIFIED (all of them; none is a fingerprint match)
| Id | Requirement | Checked by |
|---|---|---|
| E1 | Windows accounts and folder permissions as in section 2, from before the start to the end | recorder samples; a refused-write test by each account |
| E2 | No agent holds owner or recorder credentials or desktop control | **owner attestation**; only the merger's id is checkable |
| E3 | Recorder chain without a gap whenever the engine ran | chain sequence against process events |
| E4 | Publications present, unbroken and no further apart than the stated maximum | evidence repository history |
| E5 | Logs, `runs.log`, database history and configuration history agree with the chain | recomputed hashes |
| E6 | File change journal continuous | journal id and positions |
| E7 | Recorder clock within a stated bound of GitHub's time at each publication | compared |
| E8 | Gate and recorder run from reviewed commits | digests recorded; the gate's own is self-reported |

Any one unmet or unknown: NOT VERIFIED. There is no waiver. VERIFIED means "against agents and accidents, resting on E2's attestation",
and the gate prints that sentence with it.

## 7. What remains unverifiable
- Anything a malicious administrator does (excluded).
- Whether E2's attestation is true.
- Memory contents: a process changed in memory reports whatever it was changed to report.
- That the engine's reporting code is correct. The recorder confirms files, not behaviour.
- Records altered before they reach the recorder by something running as the engine account.
- Windows, drivers, native system libraries and hardware.
- That the market data was true; only which data the engine used.
- That the owner read what was merged.
- Another symbol for the same market (ETH/USDC) is a separate scope.

## 8. Failure matrix
P provenance, R results, I runtime identity, G integrity. "-" unaffected.

| # | Case | P | R | I | G | Gate |
|---|---|---|---|---|---|---|
| 1 | Everything in order | EST | MET | MATCHED | VERIFIED | CONDITIONS MET |
| 2 | Fingerprints match, no recorder | EST | MET | MATCHED | NOT | BLOCKED |
| 3 | Today's engine | EST | MET | UNKNOWN | NOT | BLOCKED |
| 4 | Merged late, by another id, or history broken | NOT | - | - | - | BLOCKED |
| 5 | Overlaps a reservation | NOT | - | - | - | BLOCKED |
| 6 | Missed candle or mismatch, window ended | - | NOT MET | - | - | NOT QUALIFIED |
| 7 | Code, package, configuration or limits changed | - | - | CHANGED | - | NOT QUALIFIED |
| 8 | The same, then reverted | - | - | CHANGED | - | NOT QUALIFIED |
| 9 | Manual enable, disable or clearing, including an emergency | - | - | CHANGED | - | NOT QUALIFIED |
| 10 | Urgent safety fix deployed | - | - | CHANGED | - | NOT QUALIFIED |
| 11 | Restart, same identity | - | - | MATCHED | - | interruption: BLOCKED until accepted in the report |
| 12 | Engine ran while the recorder was down | - | - | UNKNOWN | NOT | BLOCKED |
| 13 | Laptop off: neither ran, journal continuous | - | downtime rules | - | - | per results |
| 14 | Network down longer than the publication maximum | - | - | - | NOT | BLOCKED |
| 15 | Journal wrapped or recreated | - | - | UNKNOWN | NOT | BLOCKED |
| 16 | Permissions loosened or an account made administrator, seen | - | - | - | NOT | BLOCKED |
| 17 | Records edited after they were chained | - | - | - | NOT | BLOCKED |
| 18 | Disk lost, private backup intact | - | - | - | per E3 to E6 | per results |
| 19 | Engine report and recorder disagree | - | - | CHANGED | - | NOT QUALIFIED |

### Wrong result possible
| # | Case | Would show | Why |
|---|---|---|---|
| U1 | Agent still has an owner credential despite the attestation | EST, VERIFIED | E2 not observable |
| U2 | Malicious administrator forges everything | CONDITIONS MET | excluded by the threat model |
| U3 | Process memory altered, then restored | MATCHED | self-report |
| U4 | Permissions loosened and restored between samples | VERIFIED | sampling |
| U5 | Reporting bug states intended values instead of used ones | MATCHED | only tests and review guard this |
| U6 | Gate run from modified code | anything | the checker checks itself |

## 9. Path to qualification
Each step needs its own approval. No step lowers a requirement above.
1. Review this design.
2. Separate agent GitHub identity; remove owner access from agent environments.
3. Build reporting, recorder and gate on a branch, with tests for every row of section 8. Independent review.
4. **After 22 January:** Windows accounts, release folder, recorder and evidence repository.
5. Rehearsal that injects each failure and must produce the stated row. It is never qualification evidence.
6. Freeze the release, merge the baseline, start the window. It cannot start before 22 January 2027 11:46:08 UTC, so it cannot end
   before 21 February 2027; building and rehearsal will push both later.

A failed check in step 5 is fixed and rehearsed again; it is not accepted as a limitation.

## 10. Open decisions
1. Is a VERIFIED that rests on an attestation (E2) acceptable? If not, no window can ever qualify.
2. Publication maximum (E4) and clock bound (E7). No values are proposed; the rehearsal should supply measurements first.
3. Confirm the extra invalidating actions in section 5.4.
4. Accept the laptop changes in section 2, including no agent desktop control?

# Qualification provenance and runtime binding: design and failure matrix

**For review. Not implemented, and not to be implemented without approval.** `scripts/verify_qualification.py` still follows an earlier
version and cannot pass any window. Nothing here applies to the window that started on 23 December 2026, whose rules are unchanged.

## 0. The consequence to read first
**Under this design no window can be automatically QUALIFIED.** Qualification needs VERIFIED integrity, exit 0 is prohibited without it,
and nothing available today can establish it. Runtime identity is also UNKNOWN until the engine is changed to report it (section 6).

## 1. Decisions applied
| # | Decision | Where |
|---|---|---|
| 1 | Separate agent identity, credentials isolated from the owner | 3 |
| 2 | First approved merge wins | 5 |
| 3 | No withdrawal or release of reserved dates | 5 |
| 4 | Overlap scope: environment and symbol | 5 |
| 5 | No exit 0 while integrity is NOT VERIFIED | 2 |

## 2. Separate statements
| Line | Values | Question |
|---|---|---|
| `PROVENANCE` | ESTABLISHED, NOT ESTABLISHED | Did the owner account approve this baseline before the start? |
| `EVIDENCE RESULTS` | MET, NOT MET, PENDING | What do the records, as they are now, show? |
| `RUNTIME IDENTITY` | MATCHED, CHANGED, UNKNOWN | Did the engine that ran match the baseline? |
| `EVIDENCE INTEGRITY` | VERIFIED, NOT VERIFIED | Can the records be trusted? Always NOT VERIFIED today |
| `OVERALL QUALIFICATION` | QUALIFIED, NOT QUALIFIED, BLOCKED, PENDING | |

- **QUALIFIED:** ESTABLISHED, MET, MATCHED and VERIFIED, all four. Unreachable today.
- **NOT QUALIFIED:** a definite failure (results NOT MET after the window ended, or runtime CHANGED).
- **BLOCKED:** no definite failure, but something is not established. No owner waiver turns this into QUALIFIED.
- **PENDING:** the window has not ended and nothing has definitely failed.

Exit codes: 1 NOT QUALIFIED; 2 nothing verified; 3 BLOCKED or PENDING; 4 offline rehearsal. There is no 0.

## 3. Identities and credential isolation
Today this is **not** met: the cloud agent session that wrote this authenticates to GitHub as the owner, `dewako` (id 46656879).

| Identity | Holds | Must not hold |
|---|---|---|
| Owner (`dewako`, 46656879) | interactive sign-in with two-factor, used by a person | any token, key or app authorisation reachable by automation |
| Agent (a new account or app installation, its own id) | what it needs to push branches and open pull requests | administrator rights; any owner credential |

Isolation is required in every place an agent can act:
- cloud sessions and their GitHub connection;
- **browsers an agent can drive** (browser extension, built-in browser, computer use): a signed-in owner profile there can click Merge;
- the laptop: stored git and `gh` credentials, and SSH keys, under any Windows account an agent or the engine uses;
- CI, and third-party integrations authorised by the owner that can write to the repository.

The owner therefore merges baselines from a device or profile that no agent tool reaches.

The gate checks `merged_by.id == 46656879`. **It cannot check isolation.** Before the first baseline the owner records an attestation:
each agent environment reports the agent's id, and the owner's tokens, keys and authorised apps have been reviewed. Provenance stays
"account level": it shows which account merged, not who was at the keyboard.

## 4. Baseline, private binding and approval
`docs/baselines/<start date>-<environment>-<symbol>.md`, public:

```
Downtime-Policy: downtime-v3 @ <full commit>
Scope: PAPER ETH/USDT
Qualification-Window: <start> to <end>          (exactly 30 days)
Bot: <id>
Bot-Created: <timestamp>
Log-UTC-Offset: <hours>
Binding: <SHA-256 of the private binding file>
Engine-Commit: <full commit>
Engine-Tree: <digest of the released files>
Launcher: <SHA-256>
Python: <version and executable digest>
Dependencies: <digest of an exact lock, with package hashes>
Strategy: <id> <version> <fingerprint>
Configuration: <digest of the canonical effective configuration>
```

The private binding file (salt, database path, log folder) stays on the computer and is never committed. A different hash is refused,
and the gate redacts paths from everything it prints. Approval checks, all on GitHub's records:
1. repository id 1427017442;
2. the recorded history of `main` chains unbroken from its creation to its head, with no force push, deletion or re-creation
   (25 December: 44 entries, no break; GitHub documents no retention period);
3. the pull request into `main` was merged by the owner id **strictly before** the start, with no other lead time;
4. the file has the same bytes at the merge commit, at the head of `main` as of the start, and locally.

Git commit dates are not used.

## 5. Reservation and overlap
- **Scope:** environment and symbol, for any bot. Symbols are written `BASE/QUOTE` in capitals; other spellings are refused.
- **A baseline reserves its dates** once the owner has merged it through a pull request before its own start and its scope and window can
  be read. Every other defect (wrong binding, typo in a digest) leaves the dates reserved.
- **First approved merge wins.** A later overlapping baseline is refused. Two overlapping ones in the same merge are both refused and
  reserve nothing.
- **Nothing releases a reservation:** not failure, deletion, editing or withdrawal. Versions are read from every recorded head of `main`.
- Start included, end excluded. **The 23 December window reserves PAPER ETH/USDT until 2027-01-22T11:46:08Z.**
- The gate lists every reservation in the scope, so that a chain of back-to-back windows cannot be reported as a single attempt.

## 6. Runtime binding
### 6.1 What exists today
| Item | Recorded now | What it does not show |
|---|---|---|
| Code commit | no. The engine runs from `repo\backend` in the git working tree; `setup` updates it to `main`; a restart loads what is on disk | which code ran |
| Executable and packages | no | interpreter or package changes |
| Strategy | fingerprint in the database, checked at start | indicators, helpers, risk, exit and execution code |
| Environment configuration | no. Set by the launcher, plus whatever the Windows session already defines | the values in force |
| Risk limits | versioned rows with time and actor | edits made directly to the database |
| Audit log | hash-chained | a chain rebuilt by whoever holds the database |

### 6.2 Intended and observed
- **Intended** = the baseline's lines. It says what should run. It is never used as evidence of what ran.
- **Observed** = what a running process reports about itself. Needed, and none of it exists yet:
  - at each start: a run id, commit and tree digest of the files actually loaded (all modules imported before hashing), interpreter and
    package digests, the effective configuration taken from the running objects, the loaded strategy's fingerprint, risk-limits version;
  - on every decision line: the run id;
  - at least every decision: a repeat of the configuration and tree digests;
  - the engine started from a **released copy** of one commit, outside the git working tree, that `setup` does not update.
- **Comparison**, per field: MATCH, MISMATCH or NOT OBSERVED. NOT OBSERVED is never counted as a match.

Observed identity is **self-reported**. Modified code can report the expected values, and a file digest does not prove which bytes are in
memory. It detects accidents and careless change, not a determined administrator.

### 6.3 Changes during a window
| Change | Effect |
|---|---|
| Code, launcher, interpreter, packages, strategy, parameters, configuration or risk limits differ from the baseline at any time | CHANGED, so NOT QUALIFIED. Reverting does not undo it |
| Manual enable or disable of the bot, or manual resolution or clearing of an incident | CHANGED (proposed; see section 9) |
| Restart reporting the same identity | not a change; counted as an interruption under downtime-v3 |
| Any run or interval without an identity record | UNKNOWN, so BLOCKED |
| Market data falling back from one provider to another | not a change; recorded and reported |
| The engine's own safety trips | not a change; judged in the evidence results |

An urgent safety fix is applied at once and the window fails. Its dates stay reserved.

## 7. Failure matrix
P provenance, R results, I runtime identity, Q overall. Integrity is NOT VERIFIED in every row. "-" means unaffected by the case.

### Detected
| # | Case | P | R | I | Q |
|---|---|---|---|---|---|
| D1 | Everything checked is in order, today's engine | ESTABLISHED | MET | UNKNOWN | BLOCKED |
| D2 | The same, with runtime reporting built | ESTABLISHED | MET | MATCHED | BLOCKED |
| D3 | GitHub unreachable, or history incomplete or broken | NOT | - | - | BLOCKED |
| D4 | `main` force-pushed or re-created, at any time | NOT | - | - | BLOCKED |
| D5 | Merged at or after the start, pushed without a pull request, or into another branch | NOT | - | - | BLOCKED |
| D6 | Merged by the agent or any other account | NOT | - | - | BLOCKED |
| D7 | Later overlapping baseline | NOT | - | - | BLOCKED |
| D8 | Binding file lost or altered, or database or logs moved | NOT | - | - | BLOCKED |
| D9 | Missed candle, mismatch or unverified gap rule | - | NOT MET | - | NOT QUALIFIED once ended |
| D10 | Code, strategy, configuration or limits changed and reported | - | - | CHANGED | NOT QUALIFIED |
| D11 | Changed and then reverted, both reported | - | - | CHANGED | NOT QUALIFIED |
| D12 | A run without identity records | - | - | UNKNOWN | BLOCKED |

### Not detected: the statements would be wrong
| # | Case | What would be shown | Why it cannot be resolved with the available evidence |
|---|---|---|---|
| U1 | Owner credential still reachable by an agent | ESTABLISHED | isolation is attested, not observable |
| U2 | Owner merges unread, or the pull request changed just before | ESTABLISHED | GitHub records the act, not the understanding |
| U3 | Logs, `runs.log` or database edited or rebuilt at the same path | MET | one computer holds the only copy, under its administrator |
| U4 | Modified engine reports the baseline's identity | MATCHED | self-report |
| U5 | Code swapped between reports and swapped back | MATCHED | sampling |
| U6 | Gate run from modified code | anything | the checker checks itself |
| U7 | Laptop clock wrong in a way the candle rules agree with | MET | no independent clock in the records |
| U8 | Candles fetched later differ from those the bot saw | MET or NOT MET | the bot's inputs are not stored with a trusted time |
| U9 | Same market under another symbol (ETH/USDC) avoids the reservation | ESTABLISHED | scope is by symbol, as decided |
| U10 | Back-to-back windows approved, only the good one presented elsewhere | each correct | the gate lists them; it cannot make anyone read the list |

Every row here still ends BLOCKED, because integrity is NOT VERIFIED.

## 8. What integrity would need
Not designed here. At least: records sent, from the start of the window, to storage that neither the engine's account nor any agent can
alter; an observer of the running code separate from the engine; and a stated opponent. **Against agents and accidents this looks
achievable. Against the computer's own administrator it is not, on one self-administered laptop.**

## 9. Open decisions
1. Integrity threat model: agents and accidents, or also the owner? The second makes QUALIFIED permanently unreachable on this setup.
2. Manual bot enable or disable and incident clearing: disqualifying (proposed), or recorded and reviewed?
3. The approved downtime-v3 text gives the gap tool exit 0. Does decision 5 amend that, or apply to the qualification gate only
   (proposed)? The 23 December tools are unchanged either way.
4. Runtime reporting is new instrumentation, which you have deferred so far. Without it no window can reach MATCHED.

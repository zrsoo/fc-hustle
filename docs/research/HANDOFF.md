# Handoff: halted 2026-12-01 16:19 (Romania time)

**Resumed on the user's word on 2026-12-01 at 19:08. The state below is the one at the halt, kept for reference; the current one is in the ledger and `stepcheck.py`.**

The user asked to halt because of travel, and to record data and conclusions so the cycle can resume later. The bot is stopped (drained first), all schedules and background watchers are cancelled, nothing is running. Do not start anything until the user says to resume.

Read first, in this order: `AGENTS.md`, this file, `docs/research/strategy-ledger.md` (all rules, readings and deviations), then memory (`fc-paused-2026-12-01`).

## State at the halt

- Coins: 23,943 at the last balance read (16:12, with bids standing). Started at 36,703 on Dec 1 02:09. With no bids standing the arithmetic gives about 34,293 (36,703 + 7,990 realized - 10,400 paid for the cards still held). Not read after the stop: confirm with the first balance read.
- Last live auction: one, we were outbid at 3,200 against a 2,900 cap, so nothing to win or lose.
- Profit since 02:09 (the live step-up test): realized **+7,990** on 3 sales. Unrealized **+3,945** on 3 cards at the last lows seen (conservative, after 5% tax, two of them walked at 13:40, one at purchase), +6,510 at the asking prices. The lows are stale: walk them again first.

| Card (definition) | Paid | Ask | Low used | Listed first |
|---|---|---|---|---|
| 247819 | 3,300 | 7,000 | 5,700 (walked 13:40) | Dec 1 03:11 |
| 278046 | 4,400 | 5,400 | 4,500 (walked 13:40) | Dec 1 12:49 |
| 247851 | 2,700 | 5,400 | 4,900 (at purchase) | Dec 1 16:18 |

- The three listings run out on their own (1 hour) and stay on the transfer list unsold, or they sell while we are away. The first maintenance pass after a relaunch clears sold cards and relists expired ones. Relist never loses anything.
- Old unresolved writes (4 relist_all, 1 clear_sold, Nov 20 to 22) and unknown bids are from earlier; none is from this halt. Never replay UNKNOWN bids.
- Git: everything committed and pushed (main). Untracked: `reports/` (not ours to add).

## Where the data is

- Live databases in `private-captures/controller-v1/` (git-ignored): `controller.sqlite` (3.3 GB), `market-data.sqlite3`.
- Backup of the halted state, verified with quick_check: `private-captures/controller-v1/backups/2026-12-01-halt/` (both databases, quotes, price rules, recipe, lows, launch and incident logs, the two final check readouts).
- Check and analysis scripts: `docs/research/tools/` (copies) and `private-captures/controller-v1/late-watch-2026-12-01/` (the ones the prompts use). `stepcheck.py` is the check; `safe_relaunch.py <minutes>` drains and refuses to continue while anything can still be lost; `adhoc_ladder.py <definition> <item>` walks a card's true low (searches only); `wait_unblock.py 12` wakes the session when EA accepts an opening bid; `funnel.py` shows where the time went.

## How to resume

1. Re-read AGENTS.md. Check that no process is running (`controller_v1`, `spawn_main`, `wait_unblock`) and that the Edge window with the EA Web App is open and large enough to show the sign-in button (a small window broke the sign-in on Dec 1; recovery now scrolls to it). CAPTCHA and two-factor go to the user.
2. Launch (the recipe already has `"trading": true`):

```
python -m fc_access.controller_v1.local_monitor launch --measure continue --auth-measure relogin --recovery-config private-captures/controller-v1/recovery.json --refresh-on-start --step-up 0.65 --bid-styles step,ladder,cap --lean --modes --walk-low --overlap --recipe C:/hustle/fc-hustle/private-captures/controller-v1/recipe.json --maintenance-gap 0 --margin 200 --list-markup 500 --bands 1000:11000 --max-auction-seconds 1200 --min-seconds-left 15 --search-budget 280 --epoch-floor 200 --low-credit-hold --coin-reservation --interleave --watch-reserve 10 --stored-price-rules --discovery-pages 3 --relist-interval 300 --quote-max-age 3600 --market-budget 0 --wave-refresh-after 0 --note "lean (barebones) version"
```

   Never `--card-relist`. The note must contain "cycle 6c" so `stepcheck.py` keeps the cycle 6 window (it starts at the 16:06 launch on Dec 1). The profit baseline in `stepcheck.py` is fixed at Dec 1 02:09 (T0); for a long gap decide whether to keep it or start a new baseline, and say which.
3. After it is healthy: walk the three held cards' lows (`adhoc_ladder.py`), report coins and profit, then recreate the checks: every 10 minutes while trading, every 30 while EA denies opening bids, with `wait_unblock.py 12` in the background (memory check-interval). The last prompt text is at the bottom of this file.
4. Before any later restart: `safe_relaunch.py`, never a fixed wait that falls through to the stop.

## Open cycles

- **3, probe interval in a denial block** (2 minutes or 8): ended blocks, 2-minute arm 9 (2.3, 2.2, 8.9, 2.4, 4.7, 4.8, 7.0, 2.5, 10.8 min, mean 5.1), 8-minute arm 5 (50.4, 25.8, 17.2, 154.9, 69.0, mean 63.5). Rule: 15 ended blocks per arm. An early deviation (recorded) already draws the fast interval 80% of the time. A permutation on the 5 and 5 at that time gave 1 of 252. It cannot be told whether fast probing ends blocks sooner or only notices the end sooner.
- **6, rounds during bidding wars** (`--overlap`, alternating half hours by a hash). Window from the 16:06 launch: 0.20 trading hours, all in an "on" half hour: 31 short rounds, 18 accepted openings (about 90 an hour of trading against 18 before the change), 18 closed, 1 won, no late loss. The "off" side has no data. Rule: 3 trading hours and 30 accepted openings each way; adopt at 1.5 times the openings with late losses up by at most 3 points; drop if the openings rise by less than 10% or late losses by more than 3 points; guard: two late losses in one half hour stop it. Coins became the limit quickly (2,293 spendable at 16:12), so the gain in auctions may outrun the coins.

Closed: 1 (time left and denials: no conclusion), 2 (taking part removes most cheap endings: 1 of 80 of ours against 11.2% of 952 controls below half the low; the strategy stays, its rule had no profit test), 4 (the price walk stays: 27% of cards have a true low at least 2% under the quote), 5 (stopped early: the 90% arm is worse than 65%), and the side question on cheap endings.

## What we know, with how sure

- EA denies opening bids in blocks; 85% of the time from 05:00 to 14:14 on Dec 1 was blocked. Blocks have lasted 2 to 186 minutes over the history (59 blocks). The time left, the bid amount and our own activity do not explain them. Rebids have never been denied. The bot waits, probes and collects; nothing known moves them. Trading share since the faster probing: 24 of 36 minutes (one window).
- Every late bid puts an auction's clock back to about 30 s; there is no sniping. (Strong: 3,393 of 3,393.)
- Cheap endings (below half the low) depend on the time left when first seen: about 30% of auctions first seen with 60 to 340 s left and priced under 18% of the low, 9 to 10% of those with more. Joining them removes most (cycle 2). Cheap endings also came in bursts by hour (06:00 to 07:00 on Dec 1: 47% and 29%); one morning, so unconfirmed.
- Wins: 6 of 129 closed, five from the 65% cap arm (5 of 66), at 49, 51, 53, 55 and 63% of the low, and one from the 90% arm (a thin one, under water at 13:40). Tiny base. Profit per closed auction of the 65% arm is about +140 to +240 at the low.
- A quoted low can be too high (second page full in half the quotes); the walk fixes it. A single mispriced listing makes a walked low too low now and then, which costs a missed auction, not money.
- Asking prices: the three sales were at their asks (+8, +17 and +9% over the low), in 14 minutes, about 2 hours and 1 hour. Listings within 2% of the low sold within the hour 63 to 76% of the time, 5 to 10% above 34 to 55%, over 15% 7 to 19% (from follows since Nov 28; night lowest, evening highest). Nothing was cut.
- Rivals seem to stop near where their own resale stops paying (finals at 85 to 95% of the low), so caps above 90% of the low add little.
- The unconfirmed rebids are mostly ties: 33 of 40 read were a rival already holding our amount. Two-step rebids are an untested idea.
- Throughput, not the cap, was the limit while trading: 29 of 30 trading minutes before the overlap were waits behind a bidding war.

## Ideas not yet tried (each needs its own ledger entry first)

Entry window restricted to 60 to 340 s left; two-step rebids; a lower ask on cards that stay unsold; trading mainly in the 06:00 to 07:00 window if it repeats; `max-auction-seconds` lower to free coins; a factorial of these on the same auctions.

## Limits that stand

Autonomy and its limits are in memory (autonomous-cycle-authority): strategy, parameters, code, launches and restarts are authorised; the user decides on CAPTCHA or two-factor, real money, quick-selling, discarding, security settings and anything outside this repo. If cycle 2's rule or any similar one would stop something that earns, ask first. The user's decision at 16:17 is a halt: resume only on their word.

## Last scheduled-check prompt (trading variant; every 10 minutes, the blocked one every 30)

FC autonomous cycle check (authorised 2026-12-01). Read memory autonomous-cycle-authority, investigative-attitude, report-profits, check-interval, this handoff and docs/research/strategy-ledger.md. Run `python private-captures/controller-v1/late-watch-2026-12-01/stepcheck.py` in C:\hustle\fc-hustle. Report in Romania time: the PROFIT line (realized, unrealized at the newest lows, asking price as reference), wins by arm, where time and coins go, the cycle 6 readout, plus one concrete look verified against data. (1) On a stop or an error: diagnose, fix code defects with targeted tests, commit and push, relaunch through safe_relaunch.py with the latest launch arguments; never replay UNKNOWN bids; denials are not a stop reason. (2) Apply the open cycles' pre-written rules only at their sample sizes; write results and the next rule into the ledger first. (3) Nothing new: two or three lines with the profit line. Verify every number before writing it, correct wrong figures plainly.

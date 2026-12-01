# Strategy ledger

Started 2026-12-01 02:25 (Romania time) when the user said "Yes, start": the agent runs the collect / analyse / redeploy cycle on its own.

Rules: one question per cycle. The sample size and decision rule are written here before the results are looked at. Variants run side by side, assigned at random, in the same hours (time of day moves the share of cheap endings from 14% to 31% between 20:00 and 22:00). Objective: coins earned per hour after tax, unsold cards counted at a conservative price (lowest buy-now after 5% tax, never the asking price).

## Cycle 0: what was known at the start (2026-12-01)

- About 22 to 31% of discovery auctions between 22:00 and 01:00 ended below half the card's low (27% of all auctions on Nov 30). Every late bid restarts the clock at ~30 s. Never tested: whether *we* can win at those prices.
- Live test `0fbd11a`, launched 02:09 with opening bids in the last 15 to 180 s: 7 of 7 opening bids were denied (461). The auctions were unchanged seconds later, so EA refused the bid, it was not a race.
- History (opening bids): 701 accepted, 315 denied. Rebids: 1,062 accepted, 0 denied (510 of them on Nov 20, when 14% of opening bids were denied).
- Denials come in waves: after a denial the next opening bid (within 5 min) is denied 71%, after an acceptance 10%. Pooled, bids with <60 s left look 82% denied, but within the same rounds it is 43% (<120 s) against 31% (later): most of the pooled effect is the waves. Correction to my first reading.

## Cycle 1: does an opening bid's time left decide whether EA accepts it?

Why it matters: near-end entry only pays if opening bids are accepted there. Rebids are, so entering early at the minimum and fighting only at the end may be the workable version.

Design: opening bids only on step-up candidates (`--step-up`), 15 s to 1200 s left, order inside a round randomised by a hash of the round and the trade id. Strata by time left when the bid lands: A <60 s, B 60-180, C 180-600, D 600-1200. Rebids only with <= 45 s left (they were answered as fast as possible in the first version).

Read after 30 opening bids, with at least 8 in each of A+B and C+D:
- Denied share in A+B minus C+D of 30 points or more, Fisher p < 0.05, *and* the same direction inside rounds that contain both: adopt early entry (cycle 2: late-only vs early cap arms).
- Every opening bid denied (>= 90%) over 30 bids and >= 1 h: an account-level wave. Then switch to the read-only collector and probe with a few bids every 30 min.
- Otherwise: no conclusion, keep collecting up to 100 bids, then stop asking this question.

Fisher uses bids as independent, which waves break: also compare within rounds, and state that the p-value is optimistic.

Data window: only bids sent by the run launched at 02:28 on Dec 1 (generation 3136f51c or an automatic restart of it) count. The 12 bids before it are not randomised and are *not* part of the test: <60 s 0 accepted / 10 denied, 60-180 s 2 accepted / 0 denied (the wave ended in between, so this is only a hint). Those two accepted bids were also the first accepted on Dec 1.

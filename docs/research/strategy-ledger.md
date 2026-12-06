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

### Cycle 1, first read (03:22, 44 opening bids: 18 near <180 s, 26 at 180-600 s; D, 600-1200 s, never shown by the search)

- Near: 12 accepted, 6 denied (33% denied). Later: 22 accepted, 4 denied (15%). Difference 18 points, below the 30 the rule asked for. Fisher p = 0.27 on all bids (optimistic, waves). Within the 5 rounds holding both: near 2 of 8 denied, later 2 of 20 (p = 0.55).
- Result by the rule: **no conclusion**. Neither the early-entry rule nor the wave rule (90%) is met. Continue the same test to 100 opening bids, then stop asking. No parameter changed.
- The 10 denials sit in 5 of the 10 rounds that bid: 3 rounds were denied entirely (2 of 2, 2 of 2, 2 of 2), and 2 mixed (1 accepted and 3 denied at 03:15; 5 and 1 at 03:16). So it is partly waves and partly single denials. A round with no denial followed within minutes three times (00:41 to 00:45, 00:58 to 01:01, 01:16 to 01:17, UTC).
- Observed, untested: 25 auctions closed, 1 won (65% arm, 51% of the low, 3,300, listed), losses end at 91-92% of the low. Long wars hold up new rounds, so throughput is well under one round per two minutes.

### Note on the low used for caps and margins (2026-12-01 04:35, user asked "are we sure of these margins?")

- Caps and "final / low" figures in the live test use the quote's resale price: two searches, the second capped at the first one's low. It equals the true cheapest only when the second page is not full. Tonight 56 of 78 such second pages came back full (21 rows), so the low can be too high in most quotes. In the ladder data (6,991 walks) the first page low is a median 6.8% above the true low (p90 18%), and more than 5% above in 62%.
- Consequence: the caps (50/65/80% of the quote) are larger shares of the true low than labelled, and finals at "92% of the low" may be higher shares of the true low. The watch analysis used ladder lows and is not affected. Cycle 1 (denials by time left) is not affected.
- The won card, checked with an ad hoc ladder at 04:31 (searches only, own listing excluded): page low 6,800, true low 6,500, nothing at or below 6,400. 19 listings at or below 6,900 sit ahead of our 7,000 ask. Profit if sold at the true low after tax: 2,875; at the ask: 3,350 (not a realistic sale price with 19 cheaper listings).
- Cycle 2 candidate: price from a walk (or at least the second page when it is full, then one more capped search) instead of the two-search quote.

## Cycle 2 (runs alongside cycle 1, adds no bidding change): does taking part change how an auction ends?

Why now (04:45): 33 auctions we bid on have closed, none at or below half the quoted low (the one win closed at 51%), and the 32 losses all ended at 81% or more. In the offline data, 1,635 untouched comparable auctions (Nov 29 and 30, 02:00-05:00, band 1000:11000, 60-600 s left, bid <= 35% of the ladder low) ended below half the low 26% of the time (median 87%). Below-half finals by 33 trials at 26% are expected 8.6; this is not evidence yet, because the entry times, the date and the low's definition differ, and most of tonight's auctions come from a handful of rounds. Binomial chance of 0 in 33 at 26% would be about 5e-5; it is *not* used as the test, since the trials are not independent and the two groups differ.

Design: each round picks up to 6 of its ~21 eligible auctions by a hash, so the rest is a random control group. `holdout.py` follows those (groups `holdout`, `coins` = unaffordable, `denied` = EA refused the opening bid) with status reads after their end, read-only.

Measure: share of finals below half the quoted low, auctions we took part in (EA accepted the opening bid) against `holdout`; the same for `denied` against `holdout`. The quoted low can be too high (see the note above) in the same way in both groups, so shares are comparable to each other but not to 26%.

Read when at least 40 auctions with an accepted opening bid have closed AND at least 100 holdouts have a recorded final, all from this launch:
- Bid share at least 15 points below holdout, and a 95% bootstrap interval (clustered by round) of the difference that excludes 0: taking part removes the cheap endings. Stop the step-up strategy on this population and plan the next idea from the offline data.
- Difference within 10 points, interval includes 0: taking part does not explain 32 of 33; look at selection and timing (price at the bid, time left) with the same holdout data.
- Otherwise continue to 80 bid auctions, then decide.
Win economics (cost, sale, per arm) are reported separately and are not part of this rule.

## Infrastructure: runtime mode switch (2026-12-01, user greenlit "yes, build it")

Trading and monitoring are two modes of one bot (`--modes`, `monitor.py`). Monitoring starts after two opening bids denied in a row, or during any other acquisition hold (search block, coins short, search budget), and ends when EA accepts an opening bid. Live auctions are still answered first, and rebids never stop. What is collected is a recipe file, read again when it changes (`private-captures/controller-v1/recipe.json`): holdout finals, follows, late watch, price ladders, discovery. Monitoring searches have their own cap (100/h) and leave 80 of the 250/h budget to trading. `mode_v1` in market-data.sqlite3 logs each switch, which tags the rows collected in between. The 30-minute page refresh on denials is off in this mode (it cut off bids and lost the follows; the first bid after it was accepted 7 of 13 times, no evidence that it helps). The runtime's denial stop is 12 h instead of 2 h.

## Cycle 3 (starts with the mode switch): does probing fast prolong a block?

Arms, drawn at random per block: one probe bid every 120 s or every 480 s. Measured: minutes from the block's first denial to its first accepted opening bid, per block, counting blocks that started under this build and ended (not cut by a restart); also the number of probes and the minutes of trading lost.

A block's end is only seen at a probe, so the 480 s arm sees it up to 8 min late; that is part of the cost being measured, not a correction to make.

Read at 15 ended blocks per arm. If the 120 s arm's median block is at most 1.5 times the 480 s arm's: use 120 s (it notices the end sooner). If it is more than 1.5 times longer with a permutation p < 0.1: probing prolongs blocks, use 480 s. Otherwise: keep both, no conclusion. Fast probing has no other known cost than one request chain (about 12 s of lane per probe).

Note on cycles 1 and 2: in a block only one bid is sent per round now, so they collect more slowly there; their rules are unchanged.

### Cycle 2 side question, written 05:08 before looking at its data: where did the cheap endings go?

Seen so far (Dec 1 since 02:42, quoted low): 17 control-group auctions with a final price, 0 below half the low, all at 85% or more; 6 we took part in, 0 below half. Offline baseline (Nov 28 to 30, same band, same cards, entry price below 18% of the ladder low, 60 to 340 s left, hours 02 to 05): 31% below half, n = 1,085. All 32 cards seen tonight are in the baseline (28% below half, n = 10,730), so the cards are not the reason. The control group shows the same as the auctions we bid on, which speaks against our participation as the cause; n is too small for the cycle 2 rule.

Explanations left: (a) the market at this hour changed (fewer unopposed endings); (b) something in how our pipeline picks or reads auctions (quoted low, the ~21-row page, only quoted cards).
Test: the monitoring follows of discovery rows (source `discovery`, seen after 05:06, band 1000:11000, 60 to 340 s left, price below 18% of the newest ladder low of at most 24 h, ended). They are not chosen by the pricing pipeline. Read at 100 ended:
- share below half at most 10%: (a) the market changed; the cheap-ending idea depends on the hour or the day, so collect by hour before trading on it;
- at least 20%: (b) our pipeline; look for the difference before any more live rounds;
- in between: undecided, keep collecting to 250.

Recipe change 05:14 (read-only, no restart): price ladders off and discovery every 120 s instead of 300 s, searches 120/h, so the side question's 100 matched, ended follows come sooner. Its lows come from ladders at most 24 h old, which exist from Nov 30, so it does not need new ones tonight. Ladders go back on after the side question is read.

### Correction and look, 05:25 (held card, asking price)

- From 05:07 the profit line used 6,200 as the card's newest low. That was the final price of another auction of the same card that we lost (`samples_v1` source `final`), not a listing. Fixed in the check script. A fresh walk at 05:24 shows a true low of 5,900 (one listing), the next at 6,500, nothing at 5,800 or below.
- Profit of the held card at the true low after tax: 2,305; at the next listing (6,500): 2,875; at the ask (7,000): 3,350.
- Sale odds per listing hour from follows since Nov 28 18:00 (low within 2 h, sold at the ask before the end): night (02-07) within +2% of the low 63% (n 1,441), +2-5% 49% (958), +5-10% 34% (1,385), +10-15% 22% (1,054), above 15% 7% (3,654). Evening (18-23): 76, 74, 55, 47, 19%. Our ask is +19% over the true low by the walk, +8% over 6,500.
- Coins limited 2 of 38 rounds tonight, so a quicker sale would not have bought more. The ask is left as is; revisit if coins start to bind or at the evening peak.

### Cycle 1, final (06:14, 107 opening bids; stopped at 100 as written, read at 107)

- Near the end (<180 s): 14 accepted, 23 denied (62% denied). Later (180 s to 20 min): 39 accepted, 31 denied (44%). Difference 18 points, below the 30 the rule asks for; Fisher p = 0.10 (optimistic: waves). Inside the 12 rounds holding both: near 10 of 17 denied, later 11 of 29 (p = 0.23).
- Result by the rule: **no conclusion** (at 44 bids the difference was 18 points too, so it did not move). The question is closed. Denials do look somewhat more common near the end, but the waves dominate, and 18 points on accepted bids cannot pay for the coins that early entry ties up. No parameter follows from cycle 1 alone.

### Where the test stands, 06:15 (all measured, quoted low; the caveats above about the quote apply)

51 auctions closed, 1 won (65% arm). Finals at or below 80% of the quoted low: 1 of 51; 85%: 9; 88%: 19; 90%: 26; 92%: 35; 95%: 46. The caps tested (50, 65, 80%) sit below where the rivals stop. If each auction that ended at or below 90% had been won at its final price (it would not have been: the price moves when we push), the mean profit at the quoted low after tax would be about 600 coins per auction. That is an upper bound from the finals alone, and it says nothing about the win rate.

## Cycle 4: price cards from a walk, not from two pages

Change: when a quote's second page is full (21 rows), up to 3 more capped searches find the true low; the resale price, the cap and the listing price come from the lower of the two. Searches only. Flag `--walk-low`. Effect measured, not assumed: for each priced card, quote low and walked low. Read at 40 walked cards: share where the walk is lower by 2% or more, median and p90 of the gap, searches per card. If under 10% differ by 2% or more, drop the walk and say so; otherwise keep it (a cap too high is a direct loss). This is an accuracy fix: it makes no claim about win rate or profit.

## Cycle 5, written 06:16 before any of its data (starts after cycle 4 is read): how high should the cap be?

Arms, drawn by trade id inside a round as now: 65% and 90% of the (walked) low, instead of 50/65/80. Reason: 1 win of 51 under the old caps, finals bunch at 85 to 95% of the low. The 90% arm is the profit regime of the old bot (it paid about its cap, at ~93% of the price, and won more when it bid near the end), so it is expected to win more and earn less per card.

Measure per arm, among auctions where EA accepted the opening bid and that have closed: mean profit per closed auction, a win counted as 0.95 x the walked low minus the price paid (a loss counts 0), and separately the realized profit of sold cards. Also coins locked x minutes.
Read at 60 closed auctions per arm. If the 90% arm's mean profit per closed auction is higher and the 95% bootstrap interval (clustered by round) of the difference excludes 0: adopt 90% alone and tune down from there. If the interval excludes 0 in the other direction: adopt 65% and stop raising caps. Otherwise keep both to 120 per arm, then decide on the point estimate and say the data is weak. Guard: if, after 10 wins in the 90% arm, the mean of (0.95 x walked low minus paid) is negative, stop that arm at once.

### Restart loss, 06:20 (my mistake)

The 06:19:30 restart was meant to wait for zero live auctions, but the wait loop gave up after its 2 minute limit and stopped the bot anyway with auctions live. Three auctions where we were the top bidder or close to it ended while it was down, below our caps: 2,300 (cap 5,200, our last bid 2,200, quoted low 6,600), 1,700 (cap 3,300, our last bid 1,600) and 1,400 (cap 5,100, our last bid 1,300). They are the lowest finals seen in the live test. If they had been held, they could have been won; that is not certain.
They are marked as contaminated: exclude trades lost between 06:19:30 and 06:21 (Romania) from every cycle's measurement, cycles 2 and 5 included. They also sharpen the cycle 2 question, since all three ended below half the low with us in them, so taking part does not always prevent it.
Fix: `"trading": false` in the recipe drains the bot (no new opening bids, live auctions are still answered), and `late-watch-2026-12-01/safe_relaunch.py` refuses to stop it until nothing is live, twice in a row. Every restart from now on goes through it. The run now live predates the drain and needs a natural empty moment.

Recipe change 06:45 (read-only): during the block the lane was 9% used (14 of 150 requests in 5 minutes; auctions are thin and nothing was due), so price ladders are back on and the monitoring search cap is 110/h. They give true lows for the traded cards (cycle 4 and 5 caps, the matched-baseline lows for later).
Cycle 4 so far: 10 walks, 8 cards, second page full 7 times, 5 lower by 2% or more, worst 22% (quote 5,500, walked 4,500). Not read yet (rule: 40 walked cards).

Recipe change 07:05 (read-only) and a defect I introduced: the ladders turned on at 06:44 used up the hour's monitoring searches, so from about 06:53 neither discovery nor ladders ran (828 follows and 23 ladders did not move for 10 minutes) and the side question stopped. Ladders are off again. The code now keeps 30 monitoring searches for discovery (not deployed yet, batched with the next safe restart).
By half hour, control group finals (quoted low): 05:00 7% below half (n 73), 05:30 11% (28), 06:00 47% (34), 06:30 25% (12). Denied: 06:00 83% (6), 06:30 33% (3). Observation only; hours of other days are needed.

### Cycle 4, read (08:54, 41 distinct cards walked)

- First walk per card: in 11 of 41 cards (27%) the walked low is 2% or more below the quote, in 6 it is 5% or more, in 4 it is 10% or more. Median gap 1.000, p90 1.079, worst 1.225. The second page was full in 20 of 41. Mean 0.8 searches per card (all 96 walks: 24% lower by 2% or more).
- By the rule (10% or more of the cards): **keep the walk.** Most quotes are right; the tail is where a high cap loses money.

### Cycle 5 started 08:55

Launch arms 0.65 and 0.90 of the walked low (`--step-up 0.65,0.9`), nothing else changed. The cap is min(profit cap, arm x walked low), so the 90% arm is capped by 0.95 x low - 200 as well. Bot relaunched through the drain. Auctions and cycle 2 statistics before this launch used 50/65/80 arms: cycle 2 is read over all of them, cycle 5 only over this launch (and its automatic restarts). The guard of cycle 5 applies (stop the 90% arm if its first 10 wins average a loss).

### Side question, read (10:24, 118 matched follows ended; needed 100)

- 28% below half the ladder low (33 of 118). By the rule (>= 20%) this is "our pipeline; look for the difference before any more live rounds". I looked.
- The difference is the time left when first seen, not the pipeline. On the same filter (price below 18% of the ladder low, same lows): control auctions first seen with 60 to 340 s left: 32% below half (36 of 113); first seen with more than 340 s left: 10% (278). The follows: 28% (118) and 9% (433). Baseline (Nov 28 to 30, 60-340 s): 31% (n = 1,085). So the cheap endings are not missing tonight: the matched share is the same as in the baseline in both groups.
- My puzzle came from comparing unmatched sets: the earlier control totals (7 to 17%) are dominated by auctions first seen with 10 to 20 minutes left, which end cheap in 9 to 10% of cases. By half hour the two groups also move together (09:30 60% and 44%, 05:00 0% and 17%, small n).
- The rule's two outcomes did not include this one. It is the writer's fault for not matching the two sets. Recorded: neither (a) nor (b).

### Cycle 2, read (12:25, 44 auctions we took part in with the restart's three excluded, 592 controls with finals; needed 40 and 100)

- Below half the low: ours 1 of 44 (2.3%; 8.3% with the three restart losses, all of which were below half), control 15.7% (93 of 592).
- Difference 13.4 points, 95% interval by round 5.6 to 19.8 (21 of our rounds, 55 control rounds; only 1 of our 21 rounds had a cheap ending).
- The rule: "15 points or more and an interval that excludes 0" is **not met** (13.4 points); "within 10 points" is not met either. So: **continue to 80 auctions, then decide**. No parameter changed, no stop.
- Reading beside the rule (not a decision): the interval excludes 0 and taking part does look like it removes cheap endings. Matched on the time left when first seen, it was 1 of 36 against 32% (the earlier note). As agreed with the user, this rule says nothing about profit. The step-up strategy has earned money, so a "stop" from this rule needs the user's word.

### Cycle 3, amendment written 14:12, before any further data (early stop, a deviation from the pre-written rule)

The rule was to read at 15 ended blocks per arm. At 5 per arm the gap is large: 2-minute probes 2.3, 2.2, 8.9, 2.4, 4.7 (mean 4.1), 8-minute probes 50.4, 25.8, 17.2, 154.9, 69.0 (mean 63.5). A one-sided permutation puts a gap this large at 1 in 252 (0.4%), two-sided 0.8%. I did not plan to look early, and looking repeatedly makes false alarms more likely than the p-value says, so this is a deviation, not the planned decision. Known confounds: an 8-minute probe cannot end a block before 8 minutes, so part of the gap is the detection delay (at most 8 minutes, about 13% of the mean gap); blocks were not matched for hour; the three blocks cut by restarts are excluded and were on the slow interval.

Decision: keep learning, but mostly with the fast probe, because the cost of a wrong choice here is much smaller than an hour of lost trading (a probe chain is about 12 s of lane). From now on each block draws the 2-minute interval with probability 0.8 and the 8-minute one with 0.2, so the comparison can continue with a smaller price. The final reading still needs 15 ended blocks on the 8-minute interval, which will now take longer. Implemented as a recipe value (`probe_fast_share`, read at the start of each block), so it can be changed without a restart. Open question: whether faster probing itself shortens the block or only finds its end sooner; the next long block at a 2-minute interval, if it comes, will show which.

## Cycle 5, stopped early 15:30 (a deviation from its pre-written rule; the user said "you decide, look at the data")

The rule was 60 closed auctions per arm. I stopped the 90% arm at 19 closed, for these reasons and not because of the result alone:
- Nested argument: a 90% cap wins every auction a 65% cap would win, plus ones that end between 65% and 90% of the low. So its extra wins are the only thing it adds. Those pay at most 0.05 x low (about 300), and the one it won is worth 255 at its purchase low and -125 at the low walked at 13:40.
- It costs more to run: a median of 13.6 minutes live against 9.9 for the 65% arm, 6.9 rebids against 4.3, 53 against 35 thousand coin-minutes per auction, and 252 coins of profit per 1,000 k-coin-minutes against 6,797.
- The expected extra profit of an auction in the 90% arm is at most its thin wins minus the longer wars, which block new rounds. The same number of wins at or below 65% (4 of 75 auctions with a cap of at least 65%) holds for all of them, so the 90% arm cannot beat the 65% arm on profit unless its extra wins are numerous, and they are 1 of 19.
The 50% (0 of 24) and 80% (0 of 16) arms had already been dropped. From the 15:34 relaunch only the 65% cap runs (4 of 40 closed won, profit 9,440 at the low, 236 per closed auction). These are 5 wins; nothing here is a confident estimate.

## Cycle 6: rounds during bidding wars (written 15:30, before any of its data)

Why: since the 14:15 relaunch, 30 trading minutes and 9 opened auctions (18 an hour). The gaps between rounds while trading were 29 of the 30 minutes (median 236 s), and the bot had coins to spend (0 coin skips). A live bidding war blocks every new round, and the bot waits. This, not the cap, limits how much it can contest.

Change: `--overlap`. While a war runs and the soonest live auction still has more than 26 s, a short round of about 16 s may run: no new pricing (only cards already quoted and walked), at most 2 opening bids, and none if the round is over 12 s old. A rival's bid puts the clock back to ~30 s, so an answer is always possible within it; auctions needing an answer in the next 45 s are answered before.

Design: alternating half hours, on or off by a hash of the half hour (about half each), so both settings run under the same hours. Same cap (65%), same everything else.
Measured per half hour, in trading-mode time only: opened auctions per trading hour; late losses, meaning auctions we were top bidder or had bid on that closed as lost at or below our cap for a reason other than a tie at exactly the cap; mean profit per closed auction; searches and requests used.
Read when each setting has 3 hours of trading time and 30 accepted opening bids.
- Adopt always on if opened auctions per trading hour are at least 1.5 times the off setting's AND late losses do not rise by more than 3 points of closed auctions.
- Drop it if late losses rise by more than 3 points, or opened auctions rise by less than 10%.
- Otherwise: keep alternating up to 6 hours each, then decide on the point estimates and say so.
Guard: stop at once if two auctions are lost at or below cap in one on half hour for lateness.

### Cycle 6, treatment fixed 15:56 (before any reading; the 15:34 to 15:56 data are dropped)

The first version waited for every live, not-priced-out auction to have more than 26 s left, counting the ones we were already winning. With 3 or more wars at once that almost never held (20 waits from 15:46 to 15:53: soonest end 3.8 to 22.5 s, median 8.8), so after three short rounds none ran. A bid we hold needs no answer until a rival bids, and that puts the clock back to about 30 s; only auctions where we are outbid need one now. The rule becomes: a short round may run when the soonest auction on which we are outbid (and not priced out) has more than 26 s left, or there is none; the rest of the conditions are unchanged. Worst case: a rival bids at the last second while the 16 s round runs; the auction still has about 14 s left for the answer.
Data window for cycle 6: from the relaunch that carries this fix (launch note "cycle 6b"), not from 15:34.

### Cycle 2, closed 16:15 (80 of ours without the restart's three, 952 controls)

- Below half the low: ours 1 of 80 (1.2%), control 11.2%. Difference 10.0 points, 95% by round 5.3 to 14.1.
- The stop rule (15 points and an interval that excludes 0) is **not met**; neither is "within 10 points". The rule then said "decide": it said nothing about profit, and the user asked to be asked before anything that earns is stopped, so nothing is stopped.
- Decision: the interval excludes 0, so taking part does remove most cheap endings. Matched on the time left when first seen, under 340 s: ours 3% (30), control 22% (311); over 340 s: 0% (50) and 6% (641). Why it removes them is not known from this data. We still won 5 of the 80, at 49, 53, 55 and 63% of the low and one at 90% (the 90% arm).
- The strategy stays. Its profit is what matters (9,980 realized plus conservative unrealized since 02:09, about 870 coins an hour when last computed at 13:40, before the 16:13 win) and it is the subject of cycle 6, not of cycle 2. Cycle 2 is closed.

### Resumed 2026-12-01 19:08 (after the user's halt of 16:19)

Same launch arguments and recipe, note "cycle 6b resumed after the halt". The halt is not trading time; cycles 3 and 6 continue on their old windows. The profit baseline stays Dec 1 02:09. Coins before the first bid: 40,943, exactly the predicted 34,293 plus 6,650 (card 247819 sold at 7,000 during the halt).

### Side question before cycle 7: do denials depend on the card? (written 19:12, before reading the history)

The first round after the resume was mixed: card 226268 accepted three times, 231432 denied twice, 245879 denied once. Hypothesis: inside a round where some opening bids are accepted and some denied, the outcome goes with the card (definition). Read-only test on stored bids: rounds with both outcomes since Nov 18, first attempts only (no retry of a denied target), this round (17:10 UTC) left out. Statistic: share of same-card pairs in a round with the same outcome. Permutation: outcomes shuffled inside each round, 20,000 times. Minimum 20 same-card pairs, else no conclusion. If p < 0.01: open a cycle that avoids a card for the block after its denial. Otherwise drop it. Known weakness: bids follow each other in time, so a block that begins mid-round gives neighbours the same outcome; also report the test with the outcomes' order kept (a change point per round) if the first one passes.

Result (19:12): 13 mixed rounds with 48 opening bids (of 551 rounds, 952 bids, since Nov 20), 5 same-card pairs, under the minimum of 20. **No conclusion**, nothing changes. To be read again only when 20 pairs exist.

### Cycle 6, deviation written 19:26 (defects in the treatment; data so far are dropped)

Seen at 19:23, in an "on" half hour: (a) a won card (1,100, closed 19:14:38) was still unlisted after 8 minutes, and a relist or a clear would wait the same way, because short rounds run before maintenance is considered and there was never a gap; (b) short rounds repeatedly selected an auction that the status read had just refused (PRE_BURST_NOT_ELIGIBLE, every 16 s, 10 times or more), using one of the two bid slots and a search each time; (c) at about four searches a minute, rounds that attempt nothing use up the hour's search budget of 280 with no gain.
Fix, three parts, applied together: (1) no short round while a verified win has been waiting for listing for 5 minutes or more, or maintenance is 10 minutes or more overdue, so the wars end and maintenance runs; (2) an auction refused by the status read is not selected again for 120 s; (3) after a short round that attempted nothing, the next waits 45 s.
Expected effect: fewer searches and openings per hour than now, wins listed sooner. Cycle 6's measurement window restarts at the relaunch that carries this (note "cycle 6c"); the rule and sample sizes are unchanged. The 6b window (about 0.4 trading hours, all "on", no late loss) is dropped and not used in the decision.

Addendum (19:34): at 19:30 the bot stopped on PERSISTENT_WRITE_FAILURE (EA answered 521 to three rebids in 8 s while reads worked). That ended the 6b window at 0.53 trading hours; it is dropped as said above. The fix goes in with the relaunch.

### Bid throttle handling (19:37)

At 19:30:02 EA began answering bids with 521, then (after the 19:32 relaunch) 512, 426 and 429, while reads kept working. The watchdog counted three in a row as a write failure and stopped both runs. The code treated a load refusal of a search as a throttle but not one of a bid. Change: such a bid refusal (426, 429, 5xx) pauses all bids for 60 s, doubling to 900 s while the next try is refused, restarts at 60 s after an accepted bid, and is not a write failure. Bids with an unknown result are still never replayed. Not a research change; cycles 3 and 6 are unaffected except that the pause is not trading time.

Cycle 6c window (19:40, set before reading it): from the launch noted "cycle 6c bid throttle pause" (19:37), and only auctions whose first bid is after it. Three auctions lost below our cap while the bot was down (at 1,500, 1,800 and 2,100 of caps 3,200) are outage losses, not lateness of an overlap round, so they are outside the window and the guard. They are still money we may have lost: whether we would have won them is not known.

Bid refusals, read at 19:41: bids sent before the first refusal (19:30:02): 101 in 22 min (earlier maximum 120), 356 in 6 h (433), 579 in 12 h (712), **1,002 in 24 h (earlier maximum 580)**. So the short-term rate was ordinary, and only the 24 h count was a record by far. Hypothesis, one case only: a 24 h cap on bids near 1,000, like the one on searches (6,250 to 7,100 in 24 h). If it holds, bids come back as old ones leave the window, the earliest after 02:09 on Dec 2 (first of the 1,002 was at 02:09 or later). To be tested by when EA accepts again; nothing is changed on it now. Since then EA still refuses (429 at 19:37, 512 at 19:40), move, list and reads work.

### Correction and comparison with the Nov 17 to 22 run (19:49, the user's question)

The bid refusals were compared with "earlier maximum 580 in 24 h" above. That was wrong: rows before Nov 20 have no time stamp and were left out. Recounted from the command log by first diagnostic time: the Nov 17 to 22 run sent at most **853** bids in 24 h (48 h: 1,339, 12 h: 634, 1 h: 204). Today: 1,000 in 24 h.

- **The first refused bid is the 1,001st sent since Dec 1 02:10** (1,000 on the wire before it: 840 accepted, 159 denied with 461, one 429 at 12:10:48 that stood alone; then 521 and 8 more refusals). That equality may be chance, but a cap of 1,000 bid requests in 24 h fits it, and no earlier 24 h reached 1,000. Bids we never sent (manual) are unknown.
- Same request form: PUT /trade/:trade/bid with one wire call each, same host, same 2 s spacing, no extra background traffic. The page code that sends bids was last changed on Nov 22, inside that run.
- The volume differs: bids per auction 3.29 today against 2.24 (1.51 in the bid-at-cap part, Nov 20 on). From Nov 20 on the first bid usually went in at the cap (1.51 bids per auction) while the step-up test raises again and again. Status reads today 18,338 against 7,982 at most (Nov 22), and 24 h total of EA commands 27,749 against 24,179.
- The 120k is taken from coins: 63,702 at the first balance read of the run (docs/research/005/REPORT.md) and 183,861 at the end of Nov 22, +120,159. Whether part of it came from anything but trades was not checked.

### Bid cap predictions, written 20:34 before EA accepts again

If 1,000 in a rolling 24 h: refused until 02:10, then about 81 free by 03:00, 100 by 03:04, 200 by 04:50 (the hourly counts of today's 1,000: 02h 81, 03h 103, 04h 54, 05h 23, 06h 92, 07h 73). Refused tries may count too, which would delay it. If a daily counter resets at midnight UTC (02:00 here): accepted at 02:00 and not refused again before another 1,000. Anything accepted well before 02:00 means it is not a count of 1,000 a day. If accepted around 02:00 to 02:10, the test that separates the two is whether a second refusal comes around 81 to 100 bids into the next hour; a fully free run past 200 bids by 04:00 speaks for the midnight reset. One case stays one case.

### 21:05, cycle 6 window and bid use

- Cycle 6c: the mode log counts the short probe rounds while EA refuses bids as trading time (0.16 h so far with no bid accepted). Written before any reading: the window now opens at the first opening bid EA accepts after 19:40. No openings, closings or losses exist in it yet.
- Where the bids went (Dec 1 02:09 to 19:30, 1,003 bid rows: the 1,000 sent before the first refusal, that refusal at 19:30:02, and two that never reached EA): 159 denied with 461, 66 on the 7 wins, 770 on 139 lost auctions (696 of them on the 130 that ended above our cap), 8 on auctions not yet closed. The wins took 3, 4, 8, 9, 10, 14 and 18 bids. So cutting off after few bids would lose wins; a candidate for cycle 7, if a cap on bids is confirmed, is fewer bids per auction by raising in larger steps, not giving up earlier. Not started; 7 wins are too few to fit a rule on.

### Cycle 7, written 21:08 before any data (the user's idea: raise in a ladder up to the cap)

Question: under a limit on bids, which way of raising earns most per bid: one increment at a time (now), three rungs, or straight to the cap?

What was looked at first (retrospective, not a test):
- Replay of the 146 closed auctions of Dec 1 (7 wins), assuming rivals stop at the price they stopped at: three rungs use about half the bids, pay 2,800 more over the 7 wins (15,300 to 12,500 at the lows) and keep all 7 wins. The assumption is the weak point.
- Read-only recordings (9,710 raises in 2,770 auctions): a raise seen as 5 or more steps ended the auction in 0 to 4% of cases against 3 to 5% for one step, so no sign that a big raise scares rivals off. Some of those are several bids between two polls, so this is weak.
- Nov 20 to 22, real jumps to the cap: 136 of 395 won (34%), 3.2 bids per win, always paying the cap. Nov 20 before it, step by step: 5 of 55 (9%), 66 bids per win. Days and hours differ, so it is not a controlled comparison.

Arms, drawn by a hash of 'style' and the trade id, one third each: **step** (next increment, as now), **ladder** (rungs at 50%, 75% and 100% of the cap: the smallest rung at or above the next legal bid, opening bid included), **cap** (straight to the cap, the first time). Caps, entry rule and timing are the same for all; cap stays 65% of the walked low.

Sample: 40 closed auctions per arm (accepted opening bid, first bid after the launch). Measures: profit at the lows per accepted bid (main), profit per closed auction, bids per auction, coins tied up per win.
Rule at 40 each, by bootstrap over auctions (10,000 resamples): adopt the arm whose profit per accepted bid beats step in at least 90% of resamples AND whose profit per closed auction is at least 75% of step's. If two pass, take the higher profit per closed auction. If none passes, continue to 100 each and decide on the point estimates.
Guard: an arm with a negative mean profit per closed auction after 20 closed is stopped; caps at 65% of the low make a losing win unlikely. Cycle 6 continues on its own rule; the arms are balanced over its half hours.

### Bid refusals: what the waiting tests (written 21:36, EA still refusing)

Since the refusals began the bot sends 20 to 120 requests per 10 minutes instead of about 290 to 300 (monitoring searches are off while bids are refused, so nothing new is collected except control-group and status reads). Two hours of that have not ended it, so a limit on the request rate over minutes or an hour is unlikely. Counts over 24 h, if nothing but this trickle is sent: all requests 28,067 now, below the earlier unrefused maximum (24,179) from about 00:20; status reads 21,674 now, below theirs (12,242) from about 07:20; bids 1,020 now (with 20 refused tries), below 1,000 from about 02:20 to 02:30 and below theirs (853) from about 03:30.
So the time of the first accepted bid separates the explanations: before 00:00 none of them, from 00:20 all requests, 02:00 a midnight UTC reset, 02:10 to 03:30 bids, 07:20 or later status reads. Monitoring searches stay off until then, because sending them would blur it. One case stays one case.

Cycle 7, benchmark written 23:05 before any of its data: of 1,019 control auctions with a final since Dec 1 02:11, 13.7% (957 seen before 18:00) and 9.7% (62 since) ended at or below 65% of the low, the cap. If our bids changed nothing, a bid straight to the cap would win about that share of closed auctions (10 to 14%). Clearly more would mean a big bid keeps rivals away, clearly less that it draws them. The step way won 6 of 83 (7%) on Dec 1.

### The user's plan, 2026-12-01 23:57

- Wait for the bid refusals to end, keep the current version running, advance cycles 3, 6 and 7. No new cycles, no code changes (a defect that stops the bot is still fixed). Results and the change each would lead to are recorded here, not applied: the "adopt" and "drop" rules of the open cycles are suspended as actions.
- When EA next refuses bids for load (BID_THROTTLED, not the 461 denial blocks): apply the barebones version, as a flag if possible, otherwise as a separate v2; both versions stay.
- Load measured today (requests between 02:09 and 19:30: about 20,200; 1,202 per hour while trading, 1,536 while blocked, 93% of the blocked status reads data only). Barebones estimate (not measured): 450 per trading hour with step raises (280 with bids straight to the cap), 145 per blocked hour (75 with 8-minute tries), about 3,700 for the same hours. It means no control group, late watch or follow reads; a status read every 15 s only while an auction we must answer has 45 s or less left; watch list, transfer list and balance every 10 minutes instead of every round; a balance read every 90 s while blocked stays because the watchdog needs a fresh answer; bids and pricing unchanged. To be designed and tested when the next ban comes.

### User decision, Dec 2 (just after midnight)

- The safety stops of cycles 6 and 7 may be acted on without asking (a restart with a setting changed, no code): cycle 6's short rounds off after two late losses in one half hour; a way of raising in cycle 7 off if negative after 20 closed. Reported afterwards. Nothing else changes in the running version.
- When the barebones version is built at the next bid ban, it takes the best settings the cycles indicate at that moment (with the numbers and sample sizes behind each stated), instead of copying the current ones.

Bid refusals, 01:08: the 00:54 try was refused (512) with all requests in 24 h under their old peak (24,240 at 00:38, 23,494 at 01:08, old unrefused peak 24,179). The first evidence against the all-requests explanation, one try; the rest follow. The refusal codes come almost evenly (521 9, 512 9, 426 9, 429 7, one of the 429s the lone one at 12:10 on Dec 1), so the code says nothing about the cause.

Bid refusals, written 02:10 before the next try (due about 02:13): refused also at 01:41 and 01:57 (all requests 22,718 and 22,402 in 24 h, under the old peak). At 02:13 the 24 h window has lost only the first of Dec 1's bids (02:10:07; the fifth leaves at 02:18), so: accepted at 02:13 means a reset at midnight UTC or a rolling count of bids that leaves out refused tries; refused means neither, and the next separating try is about 02:44 (a rolling count that includes the 37 refused tries needs about 38 of Dec 1's bids to leave, which happens about 02:40).

### Bid refusals ended at 02:13 (read 02:32)

- Last load refusal: 01:57 (426). At 02:13:09, the first try after it, EA answered with an ordinary 461 denial instead, and then 461s until 02:28 (an ordinary denial block, 8 denials); first accepted opening bid at 02:30:45, then 6 more in a row by 02:31:11.
- So the refusals lasted 19:30:02 to between 01:57 and 02:13. Their end falls on the midnight-UTC reset (02:00), and it also fits a rolling 24 h count that leaves out refused tries (at 02:13 one of Dec 1's 1,000 had left the window: 999). Not fitted: all requests (refused at 22,402 to 23,853, accepted at 22,414), status reads (16,118 at the first acceptance, far above the old peak) and a rolling count that includes refused tries (1,035).
- Telling the two apart, written before reading: a rolling count lets only about as many bids through as have left the window (5 by 02:18, 30 by 02:34, 50 by 02:49, 100 by 03:04, 200 by 04:50), so refusals would return within the hour at our pace; a midnight reset allows about 1,000 before the next refusal. Per the user's plan, the next refusal for load starts the barebones version.
- 461 tries from 02:13 to 02:28 belong to cycle 3 as an ordinary block.

02:45 readings:
- Bid limit: 54 bids since 02:13 (28 openings and 17 rebids accepted, 9 denied with 461), no load refusal. About 40 of Dec 1's bids had left the 24 h window by 02:42, so a rolling count of all answered bids would have refused by now; one more hour at this pace settles it.
- Coins became a limit within 12 minutes of trading: 17 live auctions at 02:42, 2,628 spendable (36,978 in the account), 8 of 23 rounds since 02:30 skipped candidates for coins and 6 more held for coins. Cap-style auctions reserve their whole cap at once. This affects cycle 6 (openings per hour can be capped by coins, not by the lane) and cycle 7 (coins tied per win is one of its measures).
- Cycle 7 so far: 11 closed (5 step, 2 ladder, 4 cap), all lost above our cap, no win.

03:37 reading (cycle 7 context): 54 closed in cycle 7 since 02:30 (16 step, 22 ladder, 16 cap), none at or below our cap. The control group explains it: of 104 control auctions seen since 02:13 that have ended (82 holdout, 12 short of coins, 10 denied), **none** ended at or below our cap and none below half the low, against 13.7% at or below the cap before 18:00 on Dec 1 and 9.7% after it. So tonight the market gives nothing at 65% of the low; zero wins says nothing about the ways of raising. Bids per closed auction so far: step 4.3, ladder 2.3, cap 1.1 (answered bids). Bid limit: 163 bids since 02:13, no load refusal.

### Cycle 3 reading, 03:46 (2-minute side complete, 8-minute side not)

- 2-minute tries: 15 ended blocks (the rule's number), mean 6.2 min, median 4.8. 8-minute tries: 5 ended blocks, mean 63.5, median 50.4 (unchanged since the early deviation made the 8-minute side 20% of draws). Permutation over the 20: none of 20,000 shuffles gave a gap this large (p below 0.0001).
- The rule asks 15 per side; at 20% of draws the 8-minute side needs about 50 more blocks, several days. Outcome recorded now, cycle stays open as the plan says.
- What it would lead to: keep 2-minute tries. Still not known whether faster tries end blocks or only see their end sooner; either way they find the end sooner, which is what pays. The cost now matters more: each try is a bid, so under a daily bid limit of about 1,000, a 9-hour blocked day at one try per 2 minutes uses about 270 bids. For the barebones version: tries every 2 minutes, counted against the bid budget.
- Bid limit: 200 bids since 02:13, no load refusal.

### Bid limit settled, 03:56

248 bids from 02:13 to 03:54 (219 accepted, 22 denied with 461, 7 unconfirmed) and no load refusal. A rolling 24 h limit of 1,000 would have allowed only about as many as had left the window (100 by 03:04, 200 by 04:50), so it is ruled out for any count that includes our accepted bids. What fits: a daily bid count that resets at midnight UTC (02:00 here), about 1,000 bids (the refusals began at the 1,001st). One day's evidence; if the next refusal comes near 1,000 bids after 02:00, it is confirmed.
What it would lead to: plan bids per UTC day, about 1,000 from 02:00 Romania time (03:00 in summer time), and spend them where profit per bid is highest. Rebids are most of them: 150 of tonight's 248, 78 of them in the 18 minutes since 03:37, during an "off" half hour of cycle 6 (one opening round in that time, the rest waiting on wars).

### Barebones version ("lean"), decided 04:40 Dec 2 (user: "a normal 461 denial does count, build and deploy it")

The user counts the ordinary 461 denial blocks as a ban, so the barebones version is built and deployed now, as a flag (`--lean`, off by default; the full version stays as it is).
What lean changes (load measured Dec 1: 1,202 requests per trading hour, 1,536 per blocked hour, 93% of blocked status reads data only):
- No data collection: no control group (`--holdout` off), no late watch, no follows, no monitoring discovery or ladders. Nothing for cycle 2-type comparisons any more.
- Our auctions are read only when it matters: a status read when the soonest auction we can still answer is within 50 s of its end, then at most every 10 s (a rival's bid leaves about 30 s, so at least 18 s remain to answer); otherwise none, except a read when nothing was sent for 60 s (the watchdog needs a fresh EA answer every 90 s). The read right after our own bid stays.
- While waiting in a hold, a balance read only when nothing else was sent for 60 s (was every 30 s).
- Unchanged: opening rounds (discovery, watch list, transfer list, balance, the check before bids), pricing and the walk, maintenance, bids, all safety rules.
Settings, from the cycles:
- Cycle 3: retries every 2 minutes in every block (recipe probe_fast_share 1.0). 2-minute side 16 ended blocks, mean 6.4 min; 8-minute side 6, mean 54.4; permutation p < 0.0001. The 8-minute side did not reach 15; adopted on the size of the gap, recorded as a deviation from the rule. Cycle 3 closes.
- Cycle 6: not settled (on 118 openings per trading hour over 0.41 h, off 54 over 0.65 h; the rule needs 3 h each). Keeps alternating.
- Cycle 7: not settled (82 closed, no win in any way because nothing ended under the cap tonight). Keeps all three ways at a third each.
- Cap 65% of the walked low, listings at +500, bands and everything else unchanged.

Lean deployed 04:50 Dec 2 (commit 32f6cf0), after a drain with nothing live: `--lean`, no `--holdout`, recipe probe_fast_share 1.0 (holdout, watch and follow off in the recipe too). Sign-in without a prompt. The full version stays available: the same command without `--lean` and with `--holdout`, recipe as before.

Lean load at 05:25 (34 minutes, 562 requests, 985 per hour against 1,202 per trading hour on Dec 1): status 243, search 83, bid 67, transfer list 64, balance 55, watch list 48. Status reads: 118 of 247 come less than 3 s after another (a read covers 10 auctions, 17 to 20 were live, so two per poll; plus the read after each own bid); the rest about every 16 s on average, as designed while some auction is near its end. The bigger share now is rounds: 43 in 34 minutes (34 of them short rounds of cycle 6), each about six requests (discovery, transfer list, watch list, balance, the check before bids, the read after), for 52 openings. What it would lead to: under lean, a short round costs about six requests per 1.2 openings; cycle 6's judgement should count that cost, not only openings per hour.

### Cycle 7 reading at 40 each (05:55)

- Closed: step 45, ladder 53, cap 40. Won: 0, 0, 0. Profit at the lows: 0 in every way. Answered bids per closed auction: step 4.1 (185), ladder 2.2 (117), cap 1.1 (44). Every auction ended above our cap.
- Rule: adopt a way whose profit per accepted bid beats step in at least 90% of resamples and keeps 75% of step's profit per closed auction. With no profit anywhere no way passes, so the rule says continue to 100 each. The guard (negative mean profit after 20) is not met: the means are 0, not negative.
- Why no wins: the control group shows nothing at all ended at or below 65% of the low tonight (0 of 104 since 02:13), so the market, not the way of raising, kept wins at zero. The cycle has tested only cost so far. What it would lead to now: nothing to change; if wins stay equal, cap uses about a quarter of step's bids, which matters under the daily limit of about 1,000.

Lean, 08:00: rounds that found nothing to bid on ran back to back (every about 8 s, four requests each: discovery, watch list, transfer list, balance). 07:45 to 07:55: 33 empty rounds, 132 of 168 requests; since 04:50, 89 of 194 rounds were empty. Lean now waits 30 s after an empty round (our auctions are still managed meanwhile). Part of finishing the barebones version, lean only; the full version is unchanged. Expected: idle load from about 800 to about 250 requests per hour; a new auction is found at most about 30 s later.

Relaunched 08:11 with 89a5251 (lean waits 30 s after an empty round), after a drain with nothing to answer (one auction already past our cap). Sign-in without a prompt.

First win of cycle 7 (08:48): ladder style, card 259287, opening bid 2,400 (the first rung, 50% of the 4,800 cap; one try denied with 461 at 08:29, accepted at 08:31) and no rival bid after it: won at 2,400, 32% of the low. True low walked at 08:55: 7,400 (several listings at 7,400 to 7,500). Listed at 7,900 (low +500). Profit at the low after tax +4,630. One win: says nothing about the ways yet, recorded for the count (step 0 of 76, ladder 1 of 75, cap 0 of 78).

10:55: card 259287 (won 08:48 at 2,400) unsold after two 1-hour listings at 7,900, relisted again at 10:55. True low walked now 7,200 (many listings at 7,200), was 7,400 at 08:55; the ask is now 9.7% above the low (Dec 1 follows: 5 to 10% above the low sold within the hour 34 to 55% of the time). Profit at the low after tax +4,440. What it would lead to: a lower ask (e.g. low +200) would sell sooner; not applied (plan: record only).

### Cycle 7 at 100 each (11:05)

- Closed: step 111, ladder 106, cap 104. Won: 0, 1, 0. Profit at the lows: 0, +4,630 (at the 08:55 low; the low walked at 10:55 gives +4,440), 0. Answered bids per closed auction: step 3.9, ladder 2.0, cap 1.2.
- Rule (40 each) not met; at 100 each the rule says decide on the point estimates. Point estimate: ladder is best on profit per bid and per closed auction; cap is cheapest in bids. Bootstrap: ladder beats step in 64% of 10,000 resamples, far from the 90% the adoption test wanted; the whole difference is one win.
- Context: nothing ended at or below the cap in the control group overnight (1 of 200), so the test ran in a market with almost no wins to be had.
- What it would lead to: raise in ladders (50, 75, 100% of the cap) for all auctions. Not applied (the user's plan: record only); the cycle keeps running on the three ways, which costs little because all three ways keep the same cap.

### Bid limit confirmed, 13:15 Dec 2

Bids on the wire since 02:00 (midnight UTC): the 1,000th at 13:06:16 (accepted rebid), the 1,001st at 13:06:30 refused with 512, then 512, 521, 521 on the probe tries. On Dec 1 the refusals began at the 1,001st bid too (19:30:02). Two days, the same count: **EA allows 1,000 bid requests per UTC day** (counting accepted, 461-denied and unconfirmed ones; refused tries after the limit do not seem to delay the reset, see Dec 1 to 2). Expect bids back at the 02:00 Romania reset (03:00 in summer time).
What it leads to: bids are the scarce resource, about 1,000 a day; today they lasted 02:00 to 13:06. Every way of spending fewer bids per profit matters: denied opening tries (147 today, 15%), raises (420), and the ways of raising (cycle 7: step 3.7 answered bids per closed auction, ladder 1.8, cap 1.2). The bot needs nothing new to wait: it pauses bids (15-minute tries at most) and keeps listing and maintenance running until the reset.

### Dec 1 against Dec 2 (the user's question, 13:50)

Same hours, 02:09 to 13:06: Dec 1 closed 94 auctions, won 5 (5.3%), from 98 accepted openings and 643 bids; Dec 2 closed 392, won 1 (0.3%), from 402 openings and 1,001 bids. Control auctions ending at or below our cap: Dec 1 20.4% (666), Dec 2 0.6% (169, only until 04:50 because lean dropped the control group). Dec 1 also won 2 more after 13:06 (bids lasted until 19:30); Dec 2's bids ran out at 13:06, four times the openings in the same hours. Reading: the market gave almost no auctions below 65% of the low on Dec 2, so four times the openings brought one win; and the bid limit cut the day short. Not separable from these data: whether the cycle 6 and 7 changes themselves cost wins (step style also won 0 of 137, so the way of raising is not the cause). Without a control group under lean there is no market baseline after 04:50.

### Bid budget and which auctions to enter (the user's questions, 14:30 Dec 2; recorded, not applied)

- Bids per accepted opening today (02:00 to 13:06, all bids including denials and rebids): step 4.06, ladder 1.95, cap 1.37; 147 of 1,001 bids were 461 denials. At today's 36.5 accepted openings per hour, 1,000 bids last about 6.7 h with step only, 14 h with ladder, 20 h with cap; 24 h at 41.7 bids an hour.
- Control group (1,235 auctions with a final, Dec 1 to 2), share ending at or below 65% of the low: by time left when first seen 60 to 180 s 37.9%, 180 to 340 s 17.5%, 340 to 600 s 10.6%, 600 to 900 s 3.6%, 900 to 1,300 s 5.0%. By hour (Romania): 06 to 12 about 21%, 12 to 15 6.3%, 15 to 18 1.6%, 03 to 06 5.1%. Card value and price when seen matter little.
- Our own closed auctions (545 with a known time left, 8 wins): first bid with under 180 s left 3 of 55 (5.5%), 180 to 340 s 1 of 61, 340 to 600 s 2 of 82, over 600 s 2 of 347 (0.6%). 64% of our auctions were entered with more than 600 s left, where we almost never win.
- What it would lead to: enter only auctions with at most about 340 s left (the existing flag `--max-auction-seconds 340`, no code), and raise straight to the cap or by ladder. Fewer, better auctions: about a fifth of today's openings, at several times the win rate, and far fewer bids, so the budget would last the whole day. No sniping is possible (every late bid puts the clock back to about 30 s).

### User decision 14:30 Dec 2: late entry, straight to the cap; dense collection until 02:00

- Applied from the next trading session: `--max-auction-seconds 340` (enter only with at most 340 s left) and `--bid-styles cap` (straight to the cap). Cycle 7 closes: cap chosen by the user on bids per opening (1.37 against 1.95 ladder, 4.06 step) together with the time-left finding; its win-rate question stays open and will be read on the new setting.
- Until 02:00 (bids refused anyway, daily limit): full version, dense collection (control group, late watch, follows, ladders, discovery), recipe 250 searches an hour, search budget 330. 2,332 searches in the 24 h before 14:32; EA blocked searching after about 6,250 to 7,100 in 24 h before, so about 2,900 more stays under it. Purpose: more finals by time left and hour to check the entry rule on fresh days.
- At about 01:55 Dec 3: drain, then relaunch the lean version with 340 s and cap; bids return at the 02:00 reset.

14:45: the dense collection collected nothing at first: monitoring did not search while bids were paused (a rule from Dec 1 19:40, kept so the bid-limit test was not blurred; that test is settled). Monitoring now searches during a bid hold, still not during a search throttle (tests added; 278 pass). Relaunched with it.

15:10: under the 340 s rule almost nothing is eligible (69 rounds since 14:40, 8 eligible, 2 tries, refused for the bid limit), so the control group (drawn from eligible auctions) collects nothing and the empty rounds take the lane (808 requests in the last hour, mostly transfer list and watch list). Recipe set to "trading": false (drain) until the 01:53 switch: no opening rounds, monitoring gets the time. The market baseline now comes from discovery follows (finals of discovered auctions, matched to walked lows), not the control group. A first readout counted ladder depth follows (listings that expire with final 0) as cheap endings; corrected to discovery follows that sold, against the walked low.
15:09: dense collection: discovery every 60 s instead of 120 (recipe), since discovery follows now carry the market baseline; searches stay under the 250 an hour cap.

16:05, supply under the 340 s rule: discovery searches use the band 1000:11000 (current bid at most 1,000, Buy Now at least 11,000) and see the soonest-ending auctions that still fit it. Share of discovered auctions first seen with at most 340 s left, by hour: Dec 1 from 1% (07h, 12h) to 81% (16h), often 20 to 50%; Dec 2 02 to 04h 2 to 20%, 14 to 16h 0 to 3% (116 since 14:35, none within 600 s). Auctions close to their end mostly already carry bids above 1,000 and drop out of the band. So under the 340 s rule the number of openings per hour will swing hard by hour, and some hours give nothing. What it would lead to if openings are too few: a wider band (current bid up to about 2,000, still under the 35% entry rule for most cards). Not applied; read the first hours after 02:00 first.

### User decision 16:30 Dec 2: wider search band, no entry limit but the cap

The 35% entry rule (next bid at most 35% of the card's low) came from the step-up test, where entering low left room to raise; with bids straight to the cap it only narrows the pool, and the cap (65% of the walked low) keeps every win profitable at the low. Data on entering higher: almost none (13 control auctions seen at 22 to 30% of the low, none ended under the cap). Change: the entry share is a setting (`--entry-share`, default 0.35, tests added, 282 pass); the 02:00 switch launches with `--entry-share 1` (only the cap limits entry) and `--bands 2600:11000` (current bid up to 2,600 in the search, which covers every card's cap range in practice). To read after 02:00: openings per hour, win rate and profit per bid by the entry price as a share of the low.

22:05, dense collection: the 21:00 hour turned: 19 of 102 discovered auctions (18.6%) ended at or below 65% of the low, against 0 to 7% in every hour from 14:00 to 20:00. By time left when first seen (all since 14:35, 519 sold with a matched low): 340 to 600 s 9 of 54 (16.7%), 600 to 900 s 7 of 82, 900 to 1,300 s 5 of 99, over 1,300 s 11 of 282. The bot cannot bid now (daily bid limit). What it would lead to: if the evening repeats, spend the daily 1,000 bids where the market gives (a bid budget by hour), instead of using them up by midday.

23:20 Dec 2: P&L reset at the user's request. The count from Dec 1 02:09 closes at +18,625 realized on 7 sales, plus card 259287 still held (paid 2,400, +4,535 at the 21:32 low after tax). From now on reports lead with the P&L since the reset (stepcheck: cards bought after 23:20 Dec 2); the held card is shown apart until it sells.

00:21 Dec 3: paused for the user (gaming). Bot drained (nothing live) and stopped; the 01:53 switch, the checks and the watcher cancelled. Resume only on the user's word: then run private-captures/controller-v1/late-watch-2026-12-01/relaunch_lean_cap.sh (lean, 340 s, cap bids, band 2600, entry share 1) and recreate the checks. Dense collection 14:35 to 00:20: 899 discovered auctions followed, 743 sold with a matched low, 91 at or below the cap.

01:06 Dec 3: resumed on the user's word. Lean trader launched directly (nothing was running): --lean, 340 s, cap bids, band 2600:11000, entry share 1. Sign-in without a prompt. First rounds: 21 found, 7 and 11 eligible, only 5 and 6 skipped for more than 340 s left (the wider band brings auctions near their end into view). Bids refused until the 02:00 reset (426, 512), as expected.

02:13 Dec 3: the try at 02:11:50 was still refused (521), after the expected 02:00 reset. Dec 2's first counted bid was at 02:13:09 (a 461 denial, after a refused try at 01:57); Dec 1's first bid at 02:10:07. Both days fit a 24 h window that starts at the day's first bid (Dec 1 02:10 → refusals ended between 01:57 and 02:13 Dec 2; Dec 2 02:13 → still refused at 02:11 Dec 3), and a midnight-UTC reset does not fit today. Written before the next try (about 02:26:50): accepted then under both readings that remain (a window from the first bid, or a fixed reset between 02:12 and 02:26). To separate them: if the first bid is accepted at about 02:27, a window from the first bid predicts the next reset at about 02:27 Dec 4.

02:35 Dec 3: as predicted, the load refusals ended before the 02:27 try: 02:27:25 and later tries were ordinary 461 denials (a denial block, 2-minute tries), not refusals for load. The daily window ended between 02:11:50 and 02:27:25, against 02:10 to 02:13 on Dec 2 (Dec 1 first bid 02:10:07, Dec 2 first bid 02:13:09). The first-bid-window reading predicts the next reset about 24 h after today's first counted bid (02:27:25 if 461 denials count, as on Dec 1 to 2).

04:26 Dec 3: first win of the cap trader: card 231677, one bid at the cap 1,900 (closed 04:19, no rival above it), valued at 3,000 at the bid; true low walked at 04:25 is 2,800 (paid 68% of it). Listed at 3,500 (25% above the walked low). Profit at the walked low after tax +760. Count so far: 1 win of 62 closed, 102 bids since 02:27 (39 denied).

06:27 Dec 3: second win of the cap trader: card 234378, one bid at the cap 6,800 (closed 06:27), valued at 10,500 at the bid; true low walked at 06:33 is 10,750 (paid 63% of it). Profit at the walked low after tax +3,412. Count so far: 2 wins of 134 closed, 224 bids since 02:27 (83 denied), +4,125 at the bid-time lows, about +18 per bid. The 132 losses all ended above the cap (median final 93% of the low; only 12 of the first 89 at or below 75%), so a somewhat higher cap would rarely win and would cut the margin: no change indicated. Held-card lows walked at 06:03: 259287 at 7,000 (listed 7,900), 231677 at 2,900 (listed 3,500). P&L since the reset: +4,267 unrealized on 2 cards.

07:24 Dec 3: first sale since the P&L reset: card 234378 (won 06:27 at the cap 6,800) sold at its 11,000 ask, cleared 07:24, under an hour after the win. Realized +3,650 after tax. P&L since the reset: +3,650 realized, +855 unrealized on 231677. Cap trader so far: 2 wins of 170 closed, 274 bids since 02:27 (100 denied).

08:28 Dec 3: third win of the cap trader: card 226271, one bid at the cap 3,100, valued at 4,900 at the bid; true low walked at 08:33 is 4,900 (paid 63% of it). Profit at the walked low after tax +1,555. Count: 3 wins of 192 closed, 303 bids since 02:27 (110 denied), +5,680 at the bid-time lows, about +19 per bid. Held-card walks at 08:12: 259287 fell to 6,200 (listed 7,900, unlikely to sell at that ask), 231677 rose to 3,200 (listed 3,500). P&L since the reset: +3,650 realized, +2,695 unrealized on 2 cards.

08:37 Dec 3: fourth win of the cap trader: card 236772, one bid at the cap 4,400, valued at 6,900 at the bid; true low walked at 08:43 is 6,900 (paid 64%). Profit at the walked low after tax +2,155. Count: 4 wins of 196 closed (2 of them between 08:28 and 08:37), 311 bids since 02:27 (113 denied), +7,835 at the bid-time lows, about +25 per bid. P&L since the reset: +3,650 realized, +4,850 unrealized on 3 cards.

08:47 Dec 3: fifth win of the cap trader: card 227361, one bid at the cap 4,700, valued at 7,300 at the bid; true low walked at 08:53 is 7,300 (paid 64%). Profit at the walked low after tax +2,235. Three wins in 20 minutes (08:28, 08:37, 08:47) after 2 in the five hours from 03:00 (04:19 and 06:27): the hour matters, as in the Dec 2 evening reading. Count: 5 wins of 203 closed, 320 bids since 02:27 (115 denied), +10,070 at the bid-time lows, about +31 per bid. P&L since the reset: +3,650 realized, +7,085 unrealized on 4 cards (paid 14,100).

10:30 Dec 3: card 231677 (won 04:19 at the cap 1,900) sold at its 3,500 ask: realized +1,425 after tax, about 6 hours after the win. Card 226271's low fell from 4,900 to 4,500 (walked 10:33; listed at 5,400). 09:55 to 10:30 was a lull: the band's soonest auction ended in more than 340 s for most rounds (searches live, same page counting down), 2 openings in 35 minutes. P&L since the reset: +5,075 realized on 2 sales, +5,565 unrealized on 3 cards.

11:56 Dec 3: card 227361 (won 08:47 at the cap 4,700) sold at its 7,800 ask: realized +2,710 after tax, about 3 hours after the win (its walked low had fallen to 6,900 at 10:53). Coins 51,613 = 44,203 + 7,410. P&L since the reset: +7,785 realized on 3 sales, +3,330 unrealized on 2 cards (226271 and 236772). Denial blocks 11:01 to 11:23 and 11:43 to 12:03; 451 bids used since 02:27 (159 denied).

12:33 Dec 3: bid pace jumped at midday: 88 bids between 12:00 and 12:33 (about 160 an hour; 15 to 72 an hour before). 530 of 1,000 used since 02:27. If the midday pace holds, the rest (470) runs out at about 15:30, and the bot then waits for the window to reopen (about 02:27 Dec 4), missing the evening hours that were strongest on Dec 2 (21:00 to 23:00). The change it would lead to: a per-hour bid budget (the user's call, not applied). Wins so far came at 04:19, 06:27, 08:28, 08:37 and 08:47; none since in the 135 closed after it. Card 226271's low fell to 3,900 (walked 12:34; listed at 5,400, paid 3,100).

13:23 Dec 3: card 236772 (won 08:37 at the cap 4,400) sold at its 7,400 ask (cleared 13:23, low walked 7,400 at 12:43): realized +2,630 after tax. P&L since the reset: +10,415 realized on 4 sales, +605 unrealized on 226271 (paid 3,100, low 3,900, listed 5,400). Of the 5 cap wins, 4 have sold, each at the price it was first listed at, between 57 minutes and 6 hours after the win. Denial block 12:58 to 13:18; 590 bids used since 02:27.

13:39 Dec 3: trading paused at the user's request ("stop trading and re-start ... so that ... we have enough bid budget to cover the 21-23 interval"). Done through the recipe ("trading": false, applied 13:39:09; the bot keeps running, listing and relisting; no relaunch); no bid after 13:39:09. 615 of 1,000 bids used since 02:27, 385 left. Restart at 19:45 (recipe back to trading true, scheduled): today's busy hours used 70 to 120 bids an hour and the evening pace of this trader is unmeasured, so at up to about 120 an hour 385 bids cover 19:45 to 23:00; Dec 2's 14:00 to 20:00 were weak hours. Leftover bids after 23:00 still get used before the window reopens (about 02:27 Dec 4). P&L since the reset at the pause: +10,415 realized on 4 sales, +605 unrealized on 226271; coins 58,643.

18:52 Dec 3: the bot stopped while paused (NO_FRESH_NATIVE_SUCCESS, generation ec2b25fb, up 17.8 h). The EA session expired: a balance read got 401 at 18:52:09; the relogin measure needs two auth failures, but paused, the lean bot sends a request only every 30 to 60 s, so the 90 s freshness limit (last success 18:51:07) fired first, and that stop has no recovery. Defect fixed (727ddcf, targeted tests): a freshness stop whose latest native answer was a 401 is PERSISTENT_AUTH_FAILURE, so the auth measure (normal re-login) applies. Found at the 19:13 check; relaunched 19:19 (generation 16508bfd, same arguments, recipe still trading false): startup re-login READY, healthy. No bids were live or lost; 385 bids left; the 19:45 restart stands.

19:45 Dec 3: trading restarted as scheduled (recipe trading true, applied 19:45:25; first bids 19:46:17). 619 bids used since 02:27, 381 left. Found at the restart: between the 18:52 stop and the 19:19 relaunch the account changed outside the bot. EA's balance went from 58,643 (last read 18:51) to 89,399 (19:19), +30,756, with no sale the bot recorded; card 259287 (bought before the reset, listed 7,900) is no longer on the transfer list, and a card the bot never bought (definition 258310) is listed at 8,600. With the 401 at 18:52 (the web session ended), this fits the account being used from another device, by the user or someone else. Asked the user; the bot keeps trading. The P&L line's "before the reset: 1 card still held" is stale until this is settled.

21:42 Dec 3: evening reading so far. 19:45 to 21:00: about 150 bids, 0 wins in about 110 closed (losses ended at a median 92% of the low, as in the day's 93%). From 21:00 the window the budget was saved for has been mostly denial blocks: 21:01 to 21:11, 21:12 to 21:32 and again from 21:39, with 2 accepted openings between 21:01 and 21:42. 791 of 1,000 bids used, 209 left. So far the saved budget meets denial blocks rather than wins; the Dec 2 evening share at or below the cap was measured on auctions we did not bid on. The change it would lead to, if the rest of the evening reads the same: do not pause the day for 21:00 to 23:00 again (the user's call).

00:10 Dec 4: sixth win of the cap trader, the first since 08:47: another card 226271, one bid at the cap 2,900, valued at 4,500 at the bid; true low walked at 00:14 is 4,700 (paid 62%). Profit at the walked low after tax +1,565. It came after the saved evening window: 19:45 to 00:10 had 0 wins in about 290 closed (425 closed in all at 19:50, 716 before this win). Count: 6 wins of 717 closed, 996 of 1,000 bids since 02:27 Dec 3 (267 denied, 26.8%). P&L since the reset: +10,415 realized on 4 sales, +2,930 unrealized on 2 cards 226271 (paid 3,100 and 2,900).

00:23 Dec 4: the window's 1,000 bids are used: the 1,000th since 02:27:25 Dec 3 was a 461 denial at 00:21:16 Dec 4 (729 accepted, 271 denied). Written before the next try: the 1,001st should be refused for load (426/429/512/521), and the refusals should end about 24 h after the window's first counted bid, so between about 02:27 and 02:30 Dec 4 if the first-bid-window reading holds (Dec 2's window ended between 02:11:50 and 02:27:25 Dec 3, its first bid having been at 02:13:09 Dec 2). A fixed daily reset near 02:10 would end them earlier, at the first try after about 02:15.

00:38 Dec 4: halted at the user's word ("it's okay, you can halt"). Drain first (recipe trading false 00:37; live 0 and pending 0 twice, no unresolved work), then stopped (generation 16508bfd, OPERATIONAL_STOP); checks and the unblock watcher cancelled. The window's 1,000 bids were used up at 00:21; the 1,001st (00:23:51) and later tries were refused for load, as predicted, so the 02:27 reopening was not observed. Final count since the P&L reset (23:20 Dec 2): +10,415 realized on 4 sales, two cards 226271 held (paid 3,100 and 2,900; low 4,700 at 00:14, listed 5,400), +2,930 unrealized; coins 86,499 free with nothing live. Still open with the user: the account changes between 18:52 and 19:19 Dec 3 (+30,756 coins, card 259287 gone, a card 258310 the bot never bought listed at 8,600). To resume: re-read AGENTS.md, then with nothing running launch directly with the launch line of private-captures/controller-v1/late-watch-2026-12-01/relaunch_lean_cap.sh after setting the recipe to trading true (the script's stop step fails when nothing runs), and recreate the */10 check from check_prompt.txt.

## The old-cap trader (user decisions 2026-12-04)

17:48 to 18:02 Dec 4, decisions and build:
- Data the decisions rest on: since 02:59 Dec 3 the 65% cap won 6 of 724 closed; 355 of the 718 lost ended at or below the old run's cap (low - 5% - 200, median 91% of the low). Old run Nov 17 to 22 by band: 1000:11000 won 135 (131 sold, +100,920 realized, 770 per sale), 3000:20000 4 (+4,457), 5000:30000 2 (+1,725); the bot's own ranking on Nov 22 was 214 / 138 / 58 profit per 10k coin-hours. Supply of auctions ending at or below the old cap in 1000:11000 (Nov 22 to Dec 1 follows, a lower bound): 44 an hour on average, 21 to 35 at 03:00 to 05:00 and 16:00 to 20:00, 59 to 77 at 21:00 to 01:00.
- Decided by the user: bands 2600:11000 first, 3000:20000 and 5000:30000 only when the first has nothing to bid on; a bid budget of 950 in any 24 h spread at most 40 in any hour (no carry-over); load refusals keep the 1 to 15 minute back-off, 461 denial blocks keep 2-minute tries (tracked); the old low (two searches, no walk), quotes cached 1 h; the old cap (low - 5% - 200, one bid at it) and listing at low + 500; the rest unchanged; P&L reset at the launch; win rate in every check; checks every 10 minutes until 3 hours without an incident, then every 30 minutes.
- Built (53df473): --bid-budget / --bid-hourly (every bid request counted, rebuilt from the BID records on start) and --band-fallback (first band each round; the next only after a round that selected nothing; back to the first after one that did). The old cap runs on the step-up path at share 1.0 with cap bids (tested to bid exactly as --bid-at-cap), so modes, overlap and lean stay. 327 tests pass.
- Launch: the machine had restarted at 16:53. Startup sign-in failed at its first step: Add-Type's compile of the recovery's P/Invoke helper into %TEMP% failed ('Access to the path ...dll is denied', 0-byte DLL) about 2 tries in 3 under the service, and always from the Bash tool; loading a compiled DLL always worked. Defender's real-time protection is off. Fixed (4d47d67): the helpers load from a compiled cache in %LOCALAPPDATA%\fc-hustle\native. Relaunched from PowerShell at 18:01 (generation 9b0a1641): sign-in READY, healthy 18:02.
- P&L reset: 18:02 Dec 4 (stepcheck P0 2026-12-04T16:02:43). Before it: realized +10,415 on 4 sales since 23:20 Dec 2; held from before: two 226271 (paid 3,100 and 2,900, listed 5,400) and 259287 in the bot's records (gone from the transfer list since Dec 3 19:19, outside the bot). Coins at launch 91,249 (86,499 at the 00:38 halt; the +4,750 to be explained). Bids in the last 24 h at launch: 389 of 950.

19:21 Dec 4: listing start at the low (user 19:10: "we leave the buy now at its current rule, low + 500, but we make the bid be the actual low. will maybe help turnover"). Built b5dbd46: --list-start low lists a won card from the greatest legal tick at or below its low, buy-now unchanged; dispatch authority accepts that start only with the setting on and at or below the low (421 tests pass). Drained (nothing live), stopped and relaunched from PowerShell at 19:20 (generation ae536a79): healthy 19:21. The 3-hour incident-free clock restarts at 19:21. The 14 cards listed before keep their one-tick start when relisted (relist all keeps prices; card relists stay off). First hour of the old cap, 18:02 to 19:15: 14 wins of 22 closed (64%), 44 bids (22 denied with 461), paid 76,900, +10,310 at the asking prices, none sold yet; coins limit buying (14,349 free).

19:37 Dec 4: stop (PERSISTENT_WRITE_FAILURE). After --list-start low the page (browser/production-v1/page.js) refused three moves of won cards with invalid_preconditions: it still required the start to be exactly one tick below the buy-now. They never reached EA (no network entry, request_count 0, no round trip) but stayed UNKNOWN, counted as consumed (the cards would never have been moved again), and three such failures stopped the runtime. My b5dbd46 had changed only the controller side. Fixed in fe2f52a: the page accepts any start that is a native tick below the buy-now (the controller still bounds it at the low), and a write the page refused before any EA request is archived (WRITE_REFUSED_LOCALLY) so a later pass retries it; anything with a request stays unknown. Two refused-write tests fail only in a combined run with other modules, on the previous commit too (test interaction); alone they pass. Relaunched from PowerShell 20:09 (generation 1798b8e9), healthy 20:10: the three moves were released and redone, and the first listing from the low was confirmed at 20:12 (card 256079: start 5,500 = its low, buy-now 6,000). Incident-free clock restarts at 20:10.

22:16 Dec 4: page hang (PERSISTENT_MISSING_DIAGNOSTICS) after 2 h 6 min; the local monitor's page-hang restart relaunched the bot automatically (generation 3f68206b), healthy by 22:18. Counted as an incident: the 3-hour clock restarts at 22:18. Meanwhile: sixth sale since the reset, 247851 (listed from its low 5,000) sold at its 5,500 buy-now (20:20 cleared); a second 227190 won at 5,500. From 21:14 to 22:20 no sale and the bot was coin-locked (599 free) for about 30 minutes; all 18 listings were live with no bids at 22:00. The bot's newest two-search lows for held cards drifted down through the evening (conservative unrealized from +3,660 at 19:03 to about -5,000 at 22:25); none walked (user 19:35).

22:45 Dec 4: market drop. The bot's own two-search lows for held cards fell about 10 to 15% from about 20:30 (233662 10,750 to 9,400; 232075 6,800 to 5,700; 278046 5,200 to 4,300; 252154 4,800 to 4,000; 263009 6,900 to 5,600); 13 of 15 held cards below cost at those lows; conservative unrealized -8,313, at asking prices +11,067. Asked whether to pause new buying; the user decided: keep buying. No change made.

22:46 Dec 4: quote cache 30 minutes (user 22:44: "set the quote cache to 30 minutes"), so caps follow a falling market more closely (a low reused for up to 1 h could be 250 to 300 too high tonight, more than the 200 margin). Drained (nothing live), stopped and relaunched from PowerShell with --quote-max-age 1800 (generation 4f85fd54), healthy 22:46. Incident-free clock restarts at 22:46. Searches before the change: about 3,000 in 24 h of EA's ~6,000.

23:07 Dec 4: quote cache 20 minutes (user 23:05, after the estimate: at 30 minutes 157 searches an hour, 19 discovery and 138 pricing; 15 minutes could reach about 300 an hour, over the bot's 280 an hour hold and near EA's 6,000 to 7,000 a day). Drained, stopped and relaunched from PowerShell with --quote-max-age 1200 (generation 8c3d239d), healthy 23:07. Incident-free clock restarts at 23:07. Since the last entry: seventh sale, the second 227190 at its 6,100 start (+295); wins 23 of 37 closed.

02:05 Dec 5: checks hourly (user), after 2 h 57 min without an incident since the 23:07 relaunch (3 h 48 min since the last fault, the 22:16 page hang). No sale cleared since 22:50; coins free rose from 1,219 to 7,109 around 02:00 (a sale at a 6,200 buy-now not yet cleared by the bot).

03:24 Dec 5: quote cache back to 30 minutes (user 03:22). With 20 minutes searches reached 253 in the hour to 03:18 (25 discovery, 228 pricing), close to the bot's 280 an hour hold and about 6,000 a day if sustained. Drained, stopped and relaunched from PowerShell with --quote-max-age 1800 (generation 94ecb767), healthy 03:24. Since 23:07: sales 239818 at 6,200 (03:00, +690) and 259532 at 6,200 (cleared 01:51, +690; its clear_sold stays ACKNOWLEDGED, so stepcheck does not count it yet): realized +5,550 on 9 sales since the reset. Wins 25 of 40 closed; 234378 bought again at a low of 8,900 (it was about 12,000 at 18:30, bought then at 11,000). 461 denials 98 of 138 bids (71%). Price data: every quote's two searches are already stored as summary rows in market-data samples_v1 (min, median, count per card and time; 945 rows for 93 cards since 18:02), no extra requests.

03:32 Dec 5: every listing of each price search is now stored (user 03:28). c64585e adds market-data listings_v1: one row per active listing of the searched card on each price-search page (trade id, buy-now, starting bid, current bid, time left, the page's max-buy cap), no extra request; a failing store never affects trading (401 tests pass). Drained, stopped and relaunched from PowerShell (generation b407830c), healthy 03:32; first rows at 03:34, each search's rows matching its summary count.

09:41 Dec 5: stop (NO_FRESH_NATIVE_SUCCESS) after 6 h 10 min healthy. The laptop switched power source at 09:40:30 (Kernel-Power 105; back on mains 10:56) and the network adapters were reconfigured at 09:40:33; the next balance read waited 22 s and got no network entry, a transfer-list read none either, and the watchdog stopped 90 s after the last EA success (07:40:06 UTC). No auth failure, so no relogin; nothing live or pending. Not a code defect; the bot stayed down until the 11:12 check found it (the 10:07 check did not fire), about 1 h 31 min lost. Relaunched from PowerShell with the unchanged launch line (generation 855fcd10), healthy 11:14. Before the stop: sales 226161 at 8,700 (08:39, +765), 276359 at 9,100 (09:35, +745) and 226268 at 4,400 (09:39, +680); win 265674 at 5,100 (09:04, 3000:20000 band). Realized since the reset +11,535 on 18 (stepcheck +10,845 on 17 plus 259532's +690, still unconfirmed). Coins 16,584 at the stop.

15:57 Dec 5: band floor from the whole page, and automatic relaunch after a freshness stop (user 15:40, 92be95e). The band floor (the coins a band needs before the bot searches it) was the cheapest bid limit among auctions inside the 340 s entry window only; at 06:37 one page had a single such auction (241846, limit ~11,750) and the band was skipped for an hour with 4,019 coins, while the same page held four auctions with limits ~3,100 ending 6 to 9 minutes later. Now the floor is the cheapest limit of any listing on the page, from cached quotes only (no search); bidding still takes only auctions inside the window. The local monitor now also relaunches behind a page refresh after NO_FRESH_NATIVE_SUCCESS (no EA success for 90 s, no sign-in failure), sharing the 6-an-hour budget (the 09:41 stop left the bot down 1.5 h). Tests: 562 controller tests (two known combined-run failures in test_005_refused_writes, which pass alone) and 23 monitor tests. Drained, stopped and relaunched from PowerShell with the unchanged launch line (generation b7a97700), healthy 15:57; the first round logged band_floor 2,400.

16:33 to 18:14 Dec 5: while the user used Edge (user confirmed), page hangs at 16:33, 16:50 and 17:06 (each about 16.5 min after the previous relaunch, during coin holds) were recovered by automatic relaunches. At 17:32 a freshness stop was relaunched automatically for the first time (92be95e), but the relaunch's document recovery failed at 17:34 (DOCUMENT_RECOVERY_FAILED): after the reload the Web App reported ready only on the last observation, one step after the recovery step budget ran out (a slow load with the tab in the background). That stop has no automatic relaunch; the bot stayed down until the 18:12 check (38 min). Relaunched from PowerShell with the unchanged launch line (generation 0653b889), healthy 18:14. No sale and no win since 16:23; realized since the reset +14,500 on 22 (with 259532's +690).

18:25 Dec 5: halted at the user's word ("halt trading for now, im going to play some games"). Drained (nothing live), stopped (generation 0653b889, OPERATIONAL_STOP); hourly checks cancelled. Before the halt, 62d0c19: the local monitor also relaunches after DOCUMENT_RECOVERY_FAILED (the 17:34 stop), sharing the 6-an-hour budget; security challenges stop as USER_SECURITY_CHALLENGE and are never relaunched. Coins 2,534 free at the halt; 21 cards listed. Realized since the reset +14,500 on 22 (with 259532's +690). Recipe left with trading true for the next launch (launch line in launch_old_cap.sh, from PowerShell).

21:21 Dec 5: relaunched at the user's word ("restart trading") with the unchanged launch line from PowerShell (generation 3e7c239b), healthy 21:22; hourly checks resumed. During the halt coins free rose from 2,534 to 12,969 (sales cleared by EA, to be recorded by the bot's next sold clear). Realized since the reset per stepcheck +14,095 on 22, plus 259532's unconfirmed +690.

21:48 to 22:49 Dec 5: stop (PERSISTENT_READ_FAILURE) 27 min after the relaunch, found by the 22:34 check (about 1 h lost). Two wins at 21:47 (243404 at 3,800, 246272 at 3,600). The first win's move step stalled about 47 s after its price reads with no request and no work intent written, then failed (cause not yet known; the same stall followed the 14:21 and 16:32 wins, each recovered at the next pass). The retries' owned reads came more than 30 s after the cards' last status or watched observation, which the page refuses locally (known_identity_unavailable); two pending wins and two tries per maintenance pass made three refusals in a row, so the runtime stopped. 7f069d5: before a retried owned read whose proof is older than 20 s, one watched read (at most every 20 s) renews the page's observation; WIN_PENDING now records the exception type, to name the stall next time. Tests: 2 new (the stall replay fails without the fix), 564 controller tests with only the two known combined-run failures. Relaunched from PowerShell with the unchanged launch line (generation 0981ced1), healthy 22:49; both wins moved and listed by 22:51 without a stall, and the sold clear went through. Realized since the reset +14,820 on 23 (stepcheck) plus 259532's unconfirmed +690.

01:44 Dec 6: the move-step stall named and fixed (edb1aa2). The 01:23 win (239231 at 3,600) stalled again, and WIN_PENDING (7f069d5) recorded ValueError:native_tick_required after ~60 s; the retry two seconds later verified and the card moved and listed (the observation renewal worked). Cause: listing_rules, run before every move and list, read every price_helpers command of the whole history (29,492 of 287,470 rows; the query reads every body of a 4.5 GB database) although helper answers count only for 30 s. After a quiet spell the cold read took ~50 s, the step's own fresh answers aged past 30 s, and the step failed; the warm retry was fast. This was the stall after the 14:21, 16:32, 21:47 and 01:23 wins. Now only the newest 5,000 commands are read (0.03 s on the live database; about one command every 2 s). Tests: 1 new (with no tail the move is refused, with the default it lists), 565 controller tests with only the two known combined-run failures. Drained (nothing live), stopped (generation 0981ced1, 2 h 55 min healthy) and relaunched from PowerShell with the unchanged launch line (generation a0df0a31), healthy 01:45. Night 461 denials: 23:00-02:00 Romania 1 of 40, then 1 of 13 accepted.

11:10 to 11:43 Dec 6: automatic restart (PERSISTENT_MISSING_DIAGNOSTICS) after 9 h 25 min healthy, then a redeploy (ac525a0). Two cards of 272978 won at 11:09 (2,500 each) were moved; before the first listing the worker spent ~47 s locally, then three transfer-list reads were refused locally (local_rejected, no page diagnostics) and the watchdog stopped; the monitor relaunched by itself (generation 50c77531, 11:11) and both cards were listed by 11:13. Cause of the stall: confirmed_move, run before every listing and at its dispatch, looked for the proving unassigned read among every command in history (json_extract over every body of the 4.5 GB controller.sqlite; 2.1 s warm, ~47 s cold). Now only commands after the move's own row are read (0.002 s live). Test: 1 new (fails without the fix); 565 controller tests with only the two known combined-run failures. Drained (nothing live), stopped and relaunched from PowerShell with the unchanged launch line (generation cf0a8733), healthy 11:44. Also 09:40: stepcheck counts held cards from the newest transfer-list read; 259532 left the list (its +690 sale confirmed), 259287 and one pre-reset 226271 left without a recorded sale, and 258310 (buy-now 8,600, not listed by this bot) is on the list; earlier TOTAL IF ALL SELL figures were ~10,000 too high.

17:02 to 17:56 Dec 6: weekly book deployed (772b7be). A page hang at 17:02 during a coin hold stopped generation cf0a8733 (PERSISTENT_MISSING_DIAGNOSTICS); the monitor relaunched by itself in 2 min (cb590a75). Analysis the same day (docs/research/tools/weekly.py, weekly_backtest.py): lows bottom Saturday, peak Wednesday to Friday afternoon (+10-17% vs the weekly median), crash Friday 18:00-24:00; large one-day falls rarely recover (2 of 54 within 3 days). Backtest of the two full cycles: bid at the cap Saturday, list at +20%, rest Thursday gave +18.4% and +8.0%. User decisions: weekly book next to flipping, 50/50 split, unsold weekly cards held at +20% (no losses, no repricing of flips either). Built: no new bids Thursday 00:00 to Saturday 00:00; Saturday 00:00 to Sunday 12:00 wins join the weekly book up to half of free coins plus held cost, listed at the smallest tick >= paid*1.2/0.95 (never below the flip price, one-tick start), book recorded once in c4_books. Drained and relaunched 17:56 (generation 14cd215f), healthy. First weekly buying Saturday Dec 12; coins collect from Thursday Dec 10.

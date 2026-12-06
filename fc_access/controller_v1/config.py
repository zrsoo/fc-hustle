"""Controller policy. Construction and import perform no account operations."""
from dataclasses import dataclass
import math
from fc_access.production_v1.contracts import integer


@dataclass(frozen=True)
class ControllerConfig:
    entry_threshold: int = 40000
    request_spacing: float = 2.0
    cycle_target: float = 5.0
    inventory_max_age: float = 30.0
    # Seconds without any bid after the last dispatched maintenance write
    # (clear_lost/clear_sold/relist_all/move/list). 0 disables the gap.
    maintenance_gap: float = 0.0
    # Profit margin X in the bid cap: resale - 5% tax - X (production pricing).
    margin: int = 500
    # Won items are listed at the greatest legal tick <= resale + list_markup
    # (bounded by the card's native price limits). 0 lists at the resale price.
    list_markup: int = 0
    # Starting bid of a won item's listing: 'tick' = one native tick below the buy-now,
    # 'low' = the greatest legal tick <= the card's low (resale price) (user 2026-12-04).
    list_start: str = 'tick'
    # Discovery bands (max_bid, min_buy), rotated one per acquisition batch.
    bands: tuple = ((1000, 11000),)
    # Skip new bids on auctions with more seconds left than this (0 = no limit).
    max_auction_seconds: int = 0
    # Soft cap on transfer-market searches per rolling hour (0 = no cap).
    search_budget: int = 0
    # Seconds without acquisition after EA refuses a search (HTTP 429 throttle).
    throttle_pause: float = 900.0
    # A 461-denied initial bid placed nothing; the auction may be tried again
    # this many more times in later batches.
    denial_retries: int = 2
    # When the first two initial bids of a batch are both denied, the rest of
    # the batch is skipped and acquisition pauses this many seconds.
    denial_pause: float = 120.0
    # A 461 wave (rounds whose opening bids are all denied) waits in-process:
    # the acquisition pause doubles per such round, up to this many seconds,
    # and resets on the first accepted opening bid. Managing never pauses.
    denial_pause_max: float = 900.0
    # Maintenance clears lost auctions from the native watch list while fewer
    # than this many slots are free (1 = only when full, the legacy rule). A
    # round can add up to 10 auctions, so 10 keeps rounds from being starved.
    watch_reserve: int = 1
    # Bid our cap (greatest legal tick <= cap, below Buy Now) at once instead of
    # the minimum: one bid per auction; once outbid it is priced out. Wins pay the cap.
    bid_at_cap: bool = False
    # Order bands by measured profit per coin (smoothed win rate / median cap of
    # their settled auctions) instead of a fixed rotation; every explore_every-th
    # round still follows the rotation so every band keeps producing data.
    rank_bands: bool = False
    explore_every: int = 5
    # A band whose remembered cheapest cap exceeds spendable coins is searched
    # again at most this often (its prices may have dropped).
    band_recheck: float = 3600.0
    # Ranking model: hours a bid holds its cap (bid at cap: until outbid or the
    # end) and hours a win holds it until the card sells (live 2026-11-20).
    rank_bid_hours: float = 0.1
    rank_sell_hours: float = 6.0
    # Price acquisitions from the durable store of the page's own tick answers
    # (no expiry) and card price limits (a day), checked and warmed at startup.
    stored_price_rules: bool = False
    # A found auction is considered only with more than this many seconds left.
    min_seconds_left: int = 60
    # Seconds between relist slots: each slot relists the expired cards once (after
    # clearing sold ones). The legacy hourly slot left expired cards unlisted for
    # up to an hour; a shorter slot keeps them on the market.
    relist_interval: int = 3660
    # Seconds a cached market quote may set a bid cap (and so the listing price,
    # which is locked to the bid's quote). Older quotes are priced again.
    quote_max_age: int = 86400
    # Market data: price searches for cards we hold (every market_held_interval)
    # and recently priced cards (every market_index_interval), made only while
    # acquisition waits, at most market_budget per hour (0: none; every pricing
    # search and auction result is still recorded at no request cost).
    market_budget: int = 0
    # When a discovery page has no auction with more than min_seconds_left left
    # (a busy market fills page 1 with auctions in their last seconds), search
    # the next page, up to this many pages per round (1: page 1 only).
    discovery_pages: int = 1
    # Relist expired cards one by one with single listings instead of the
    # native "relist all" (which EA refused for a whole day on 2026-11-22).
    card_relist: bool = False
    # No acquisition: never searches for auctions to buy or bids; keeps
    # clearing sold cards and relisting expired ones every 5 minutes, and keeps
    # the idle-time market data scans (market_budget).
    relist_only: bool = False
    # Full market data collection in holds (collector.py): price ladders, listing
    # outcomes, discovery without bids and a wider card universe; no budget.
    collect: bool = False
    # Read-only last-minute watch of low-bid auctions (collector.py); needs
    # relist_only and collect, so it can never run beside acquisition.
    watch_final: bool = False
    # Short rounds during bidding wars (controller.OVERLAP_MIN), alternating by half hour.
    overlap: bool = False
    # Ways to raise a bid, drawn per auction (controller.bid_style): step, ladder, cap.
    bid_styles: tuple = ()
    # Barebones load (controller.LEAN_*): no data collection, our auctions read only near their end.
    lean: bool = False
    # Step-up test: enter only while the next bid is at most this share of the card's low
    # (controller.STEP_UP_ENTRY by default). 1.0 leaves only the cap (user 2026-12-02).
    entry_share: float = 0.35
    # Bid budget (user 2026-12-04): at most bid_budget bid requests in any 24 h and at most
    # bid_hourly in any hour, every outcome counted (EA counts denials too); 0 = no limit.
    bid_budget: int = 0
    bid_hourly: int = 0
    # Bands in priority order: each round searches the first band, and the next one only
    # after a round on the previous band found nothing to bid on (user 2026-12-04).
    band_fallback: bool = False
    # Weekly book (weekly.py, user 2026-12-06): no new bids Thursday 00:00 to Saturday 00:00
    # (Romania); Saturday 00:00 to Sunday 12:00 wins join the weekly book up to weekly_share of
    # all assets and are listed at +weekly_markup after tax, held unsold at that price.
    weekly: bool = False
    weekly_share: float = 0.5
    weekly_markup: float = 0.20
    # Price cards from a walk when a quote's second page is full (controller._walk_low).
    walk_low: bool = False
    # Runtime mode switch (monitor.py, step-up test only): two opening bids denied in a row,
    # or any other acquisition hold, switch to read-only monitoring by recipe; one probe bid
    # at a time is tried until EA accepts one. ``recipe`` is a JSON file read again when it changes.
    modes: bool = False
    recipe: str = ''
    # Read-only control group for the step-up test (holdout.py): follow what a round did not bid on.
    holdout: bool = False
    # Step-up test: bid the minimum, rebid whenever outbid, up to a cap that is one
    # of these shares of the quote's resale price (chosen per auction by its trade
    # id), never above the profit cap. () disables it. Enters only below
    # controller.STEP_UP_ENTRY of the resale price.
    step_up: tuple = ()
    market_held_interval: float = 900.0
    market_index_interval: float = 1800.0
    market_index_size: int = 100
    # At or below entry_threshold credits: False halts the runtime (legacy);
    # True only holds acquisition while members are managed and wins listed.
    low_credit_hold: bool = False
    # Admit a new auction only if spendable coins cover its cap: free balance minus
    # every live tracked auction's remaining claim (cap - our standing top bid).
    # Launches with this on use entry_threshold 0; the rule replaces the threshold.
    coin_reservation: bool = False
    # Allow acquisition (and maintenance) while auctions are live, in quiet
    # windows: no live auction ends within interleave_window (acquisition) or
    # maintenance_window seconds, and no rebid was needed in the last cycle.
    interleave: bool = False
    interleave_window: float = 180.0
    maintenance_window: float = 60.0
    maintenance_interval: float = 300.0

    def __post_init__(self):
        integer(self.entry_threshold)
        for name in ('low_credit_hold', 'coin_reservation', 'interleave', 'bid_at_cap', 'rank_bands', 'stored_price_rules'):
            if type(getattr(self, name)) is not bool:
                raise ValueError('invalid_controller_config')
        for name in ('interleave_window', 'maintenance_window', 'maintenance_interval'):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 < value <= 3600:
                raise ValueError('invalid_controller_config')
        if (not isinstance(self.bands, tuple) or not self.bands or len(self.bands) > 10 or
                any(not isinstance(b, tuple) or len(b) != 2 or any(type(v) is not int or not 0 <= v <= 15000000 for v in b) for b in self.bands)):
            raise ValueError('invalid_controller_config')
        for name in ('max_auction_seconds', 'search_budget', 'denial_retries'):
            if type(getattr(self, name)) is not int or not 0 <= getattr(self, name) <= 1000000:
                raise ValueError('invalid_controller_config')
        if type(self.watch_reserve) is not int or not 1 <= self.watch_reserve <= 50:
            raise ValueError('invalid_controller_config')
        if type(self.explore_every) is not int or not 1 <= self.explore_every <= 100:
            raise ValueError('invalid_controller_config')
        if type(self.min_seconds_left) is not int or not 0 <= self.min_seconds_left <= 600:
            raise ValueError('invalid_controller_config')
        if type(self.relist_interval) is not int or not 60 <= self.relist_interval <= 86400:
            raise ValueError('invalid_controller_config')
        if type(self.quote_max_age) is not int or not 60 <= self.quote_max_age <= 86400:
            raise ValueError('invalid_controller_config')
        if type(self.market_budget) is not int or not 0 <= self.market_budget <= 2000:
            raise ValueError('invalid_controller_config')
        if type(self.discovery_pages) is not int or not 1 <= self.discovery_pages <= 10:
            raise ValueError('invalid_controller_config')
        if type(self.card_relist) is not bool or type(self.relist_only) is not bool or type(self.collect) is not bool:
            raise ValueError('invalid_controller_config')
        if type(self.watch_final) is not bool or self.watch_final and not (self.relist_only and self.collect):
            raise ValueError('invalid_controller_config')
        if (not isinstance(self.step_up, tuple) or len(self.step_up) > 5 or
                any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not 0 < v <= 1 for v in self.step_up) or
                self.step_up and (self.bid_at_cap or self.relist_only)):
            raise ValueError('invalid_controller_config')
        if (not isinstance(self.bid_styles, tuple) or len(self.bid_styles) != len(set(self.bid_styles)) or
                set(self.bid_styles) - {'step', 'ladder', 'cap'} or self.bid_styles and not self.step_up):
            raise ValueError('invalid_controller_config')
        if (isinstance(self.entry_share, bool) or not isinstance(self.entry_share, (int, float)) or
                not 0 < self.entry_share <= 1):
            raise ValueError('invalid_controller_config')
        if type(self.lean) is not bool:
            raise ValueError('invalid_controller_config')
        if type(self.overlap) is not bool or self.overlap and not (self.step_up and self.interleave):
            raise ValueError('invalid_controller_config')
        if self.list_start not in ('tick', 'low'):
            raise ValueError('invalid_controller_config')
        for name in ('bid_budget', 'bid_hourly'):
            if type(getattr(self, name)) is not int or not 0 <= getattr(self, name) <= 100000:
                raise ValueError('invalid_controller_config')
        if type(self.band_fallback) is not bool or self.band_fallback and self.rank_bands:
            raise ValueError('invalid_controller_config')
        if type(self.walk_low) is not bool:
            raise ValueError('invalid_controller_config')
        if (type(self.weekly) is not bool or
                any(isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 < v <= 1
                    for v in (self.weekly_share, self.weekly_markup))):
            raise ValueError('invalid_controller_config')
        if type(self.modes) is not bool or type(self.recipe) is not str or self.modes and (not self.step_up or self.collect or self.relist_only):
            raise ValueError('invalid_controller_config')
        if type(self.holdout) is not bool or self.holdout and not self.step_up:
            raise ValueError('invalid_controller_config')
        if type(self.market_index_size) is not int or not 0 <= self.market_index_size <= 500:
            raise ValueError('invalid_controller_config')
        for name in ('market_held_interval', 'market_index_interval'):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 60 <= value <= 86400:
                raise ValueError('invalid_controller_config')
        if isinstance(self.band_recheck, bool) or not isinstance(self.band_recheck, (int, float)) or not 60 <= self.band_recheck <= 86400:
            raise ValueError('invalid_controller_config')
        for name in ('rank_bid_hours', 'rank_sell_hours'):
            v = getattr(self, name)
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 < v <= 168:
                raise ValueError('invalid_controller_config')
        if self.denial_retries > 5:
            raise ValueError('invalid_controller_config')
        for name in ('margin', 'list_markup'):
            if type(getattr(self, name)) is not int or not 0 <= getattr(self, name) <= 100000:
                raise ValueError('invalid_controller_config')
        for name in ('request_spacing', 'cycle_target', 'inventory_max_age', 'maintenance_gap', 'throttle_pause', 'denial_pause', 'denial_pause_max'):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                raise ValueError('invalid_controller_config')
        if (self.cycle_target <= 0 or not 0 < self.inventory_max_age <= 30 or self.maintenance_gap > 3600 or
                self.throttle_pause > 7200 or self.denial_pause > 3600 or self.denial_pause_max > 7200):
            raise ValueError('invalid_controller_config')

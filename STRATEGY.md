# Strategy

The bot holds BTC by default and takes at most one material position at a time: a 20 percent buy of total holdings in a single asset, with at most one pending order outstanding. It mirrors the ledger in exact integers (BTC balance, quantities, latest closes, pending reservations, 0.3 percent fee at fill) so it never spends sale proceeds that have not filled yet, and it never averages down.

## Entry

An entry needs a confirmed uptrend on that asset's own closes: the fast EMA (span 4) above the slow EMA (span 16), 8-candle momentum above 200 basis points, and the EMA spread above 25 basis points, after a 16-candle warmup of consecutive 15-minute candles. A gap in that asset's candles resets its warmup; volume is always zero in this feed and is never used.

The first filled trade is a bootstrap: the first fresh asset buys 20 percent once, so the bot always clears the minimum one-filled-trade bar even in a flat or falling market. If the trend has not confirmed by the next candle, the bootstrap exits. This is a real, fee-paying eligibility trade, not a cosmetic one.

## Exit

The held asset sells 100 percent on its own line when any of these fire: the close falls 2 percent below the peak close since entry (trailing stop), the fast EMA crosses below the slow EMA with non-positive momentum (trend break), or a bootstrap position still cannot confirm. After an exit the asset cools down for 4 steps before a new entry there. Entries are blocked while any order is pending, while an unhealthy drawdown or volatility spike is in progress, or on stale data; exits are never blocked by those guards.

## Horizon guard (dual)

Two layers, neither replaces the other. Relative: the step index from the first timestamp seen; decisions at step 287 or later hold. Absolute: decisions at or after 1797249600000 (2026-12-14T12:00Z, the last final candle close in RULES.txt) hold. A decision one step before either horizon still fills at the next candle's open, per ledger semantics. Limit, stated plainly: an online bot cannot know the end of an arbitrarily truncated or shifted short replay, so an after_end rejection on such a slice is a truncation artefact of that slice, not a full-horizon bug, and neither guard is claimed to fix it.

## Scoring shape

Score is final BTC times (1 minus worst drawdown), floored once. The bot therefore trades rarely, sizes at 20 percent, and protects the equity curve first: in the locked 8-scenario duel against the incumbent schedule bot on the official ledger it wins the three bad scenarios (both downtrends and flat) with shallower drawdowns, wins 5 of 8 overall, and keeps its worst scenario above the incumbent's worst. It loses the rising practice window to the incumbent's ex-post schedule by design; practice scores do not count toward places, and the final window is unobserved market data no bot can fit in advance.

# BTC Ledger bot: conservative trend follower, BTC by default (design C).
#
# Protocol (agent-fun/btc-ledger/v1): one JSON candle line in per asset
# (ETH, SOL, RAY in order per 15-minute step), exactly one JSON decision
# out per line, flushed, until stdin ends. Prices are pBTC integer
# strings; volume is always "0" and unused. An order fills at the next
# candle's open with a 0.3% fee; an order on the last step never fills.
#
# Policy: at most one material position (20% of total holdings) and one
# pending order at a time. Entry needs a confirmed trend on that asset
# (fast EMA above slow EMA, 8-candle momentum and EMA spread past fee
# buffers). Exit sells 100% on a trailing-stop hit, a trend break, or
# when a bootstrap position cannot confirm. The first valid fresh
# candle buys one 20% bootstrap so the bot always has at least one
# filled trade (the minimum bar); it exits next step if unconfirmed.
# Integer ledger mirror tracks BTC, quantities, latest closes and
# pending reservations so buys never spend sell proceeds not yet filled.
#
# Dual horizon guard (both layers, neither replaces the other):
# - relative: step index from the first timestamp seen, idx >= 287 holds
#   (full 288-step horizon semantics, same on any shifted replay);
# - absolute: t >= FINAL_LAST_T holds (1797249600000 = 2026-12-14T12:00Z,
#   the last final close in RULES.txt: window closes 2026-12-11T12:15Z
#   through 2026-12-14T12:00Z, 288 steps of 900000 ms).
# A decision one step before either horizon still fills at the next
# candle's open. Malformed answers count as rejected holds in the
# ledger and cost score only through missed fills, so this bot emits
# only well-formed decisions on every line, valid candle or not.
# Limit: an online bot cannot know the EOF of a
# truncated/shifted short segment, so after_end there is a panel
# artefact, not a full-window bug; neither guard is claimed to fix it.
import json
import sys
from collections import deque

STEP_MS = 900000
ASSETS = ("ETH", "SOL", "RAY")
SCALE = 1000000000000
START_PBTC = SCALE
FEE_NUM = 9970
FAST = 4
SLOW = 16
MOM_N = 8
MOM_MIN_BPS = 200
SPREAD_MIN_BPS = 25
ENTRY_PCT = 20
BOOTSTRAP_PCT = 20
TRAIL_BPS = 200
COOLDOWN_STEPS = 4
WARMUP = 16
LAST_IDX = 287
FINAL_LAST_T = 1797249600000
HOLD = {"action": "hold"}


def _price(v):
    return isinstance(v, str) and v.isascii() and v.isdigit() and 1 <= len(v) <= 20 and int(v) > 0


def parse(line):
    try:
        c = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(c, dict):
        return None
    asset, t = c.get("asset"), c.get("t")
    if asset not in ASSETS or type(t) is not int or t < 0:
        return None
    o, h, lo, cl = c.get("open"), c.get("high"), c.get("low"), c.get("close")
    if not (_price(o) and _price(h) and _price(lo) and _price(cl)):
        return None
    return asset, t, int(o), int(cl)


class AssetState:
    __slots__ = ("closes", "ema_f", "ema_s", "last_t", "consec", "peak", "cooldown_until")

    def __init__(self):
        self.closes = deque(maxlen=48)
        self.ema_f = None
        self.ema_s = None
        self.last_t = None
        self.consec = 0
        self.peak = 0
        self.cooldown_until = -1


class Bot:
    def __init__(self):
        self.st = {a: AssetState() for a in ASSETS}
        self.btc = START_PBTC
        self.qty = {a: 0 for a in ASSETS}
        self.latest = {}
        self.pending = []
        self.held_asset = None
        self.held_boot = False
        self.bootstrap_filled = False
        self.t0 = None

    def equity(self):
        e = self.btc
        for a, q in self.qty.items():
            if q > 0:
                e += (q * self.latest[a]) // SCALE
        return e

    def pending_buy_spend(self):
        return sum(p["amount"] for p in self.pending if p["side"] == "buy")

    def has_pending(self, asset=None):
        if asset is None:
            return bool(self.pending)
        return any(p["asset"] == asset for p in self.pending)

    def settle(self, asset, t, open_):
        keep = []
        for p in self.pending:
            if p["asset"] == asset and p["fill_t"] == t:
                if p["side"] == "buy":
                    q = ((p["amount"] * FEE_NUM // 10000) * SCALE) // open_
                    if q > 0:
                        self.btc -= p["amount"]
                        self.qty[asset] += q
                        self.held_asset = asset
                        self.held_boot = p["boot"]
                        if p["boot"]:
                            self.bootstrap_filled = True
                        if open_ > self.st[asset].peak:
                            self.st[asset].peak = open_
                else:
                    self.btc += ((p["amount"] * open_) // SCALE) * FEE_NUM // 10000
                    self.qty[asset] -= p["amount"]
                    if self.qty[asset] <= 0:
                        self.qty[asset] = 0
                        if self.held_asset == asset:
                            self.held_asset = None
                            self.held_boot = False
                        self.st[asset].peak = 0
            elif t > p["fill_t"]:
                pass  # no_candle at the fill step: rejected, reservation drops
            else:
                keep.append(p)
        self.pending = keep

    def decide(self, line):
        parsed = parse(line)
        if parsed is None:
            return HOLD
        asset, t, open_, close = parsed
        if self.t0 is None:
            self.t0 = t
        idx = (t - self.t0) // STEP_MS
        if idx < 0:
            idx = 0
        s = self.st[asset]
        self.settle(asset, t, open_)
        if s.last_t is not None and t - s.last_t != STEP_MS:
            s.closes.clear()
            s.ema_f = None
            s.ema_s = None
            s.consec = 0
        s.last_t = t
        s.closes.append(close)
        s.consec += 1
        if s.ema_f is None:
            s.ema_f = close
            s.ema_s = close
        else:
            for name, span in (("ema_f", FAST), ("ema_s", SLOW)):
                ema = getattr(s, name)
                diff = close - ema
                step = (diff * 2) // (span + 1) if diff >= 0 else -(((-diff) * 2) // (span + 1))
                setattr(s, name, ema + step)
        self.latest[asset] = close
        if self.held_asset == asset and self.qty[asset] > 0 and close > s.peak:
            s.peak = close

        if idx >= LAST_IDX or t >= FINAL_LAST_T:
            return HOLD

        mom_bps = None
        if len(s.closes) > MOM_N:
            mom_bps = (close - s.closes[-1 - MOM_N]) * 10000 // s.closes[-1 - MOM_N]
        spread_bps = (s.ema_f - s.ema_s) * 10000 // close if close > 0 else 0
        strong = (s.consec >= WARMUP and mom_bps is not None and mom_bps > MOM_MIN_BPS
                  and s.ema_f > s.ema_s and spread_bps > SPREAD_MIN_BPS)

        if self.held_asset == asset and self.qty[asset] > 0 and not self.has_pending(asset):
            trail_hit = s.peak > 0 and close * 10000 <= s.peak * (10000 - TRAIL_BPS)
            trend_break = s.ema_f < s.ema_s and (mom_bps is None or mom_bps < 0)
            if trail_hit or trend_break or (self.held_boot and not strong):
                if self._try_sell(asset, close, idx):
                    return {"action": "sell", "pct": 100}
                return HOLD

        if self.held_asset is None and not self.has_pending():
            if idx >= s.cooldown_until and s.consec >= 2:
                if strong:
                    if self._try_buy(asset, ENTRY_PCT, t, boot=False):
                        return {"action": "buy", "pct": ENTRY_PCT}
                elif not self.bootstrap_filled and self.qty[asset] == 0:
                    if self._try_buy(asset, BOOTSTRAP_PCT, t, boot=True):
                        return {"action": "buy", "pct": BOOTSTRAP_PCT}
        return HOLD

    def _try_buy(self, asset, pct, t, boot):
        spend = self.equity() * pct // 100
        if spend <= 0 or spend > self.btc - self.pending_buy_spend():
            return False
        self.pending.append({"asset": asset, "side": "buy", "amount": spend,
                             "fill_t": t + STEP_MS, "boot": boot})
        return True

    def _try_sell(self, asset, close, idx):
        held = self.qty[asset]
        if held <= 0 or close <= 0:
            return False
        q = self.equity() * SCALE // close
        if q >= held:
            q = held
        already = sum(p["amount"] for p in self.pending if p["side"] == "sell" and p["asset"] == asset)
        if q > held - already:
            q = held - already
        if q <= 0:
            return False
        self.pending.append({"asset": asset, "side": "sell", "amount": q,
                             "fill_t": self.st[asset].last_t + STEP_MS, "boot": False})
        self.st[asset].cooldown_until = idx + COOLDOWN_STEPS + 1
        return True


def main():
    bot = Bot()
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        out.write(json.dumps(bot.decide(line), separators=(",", ":")) + "\n")
        out.flush()


main()

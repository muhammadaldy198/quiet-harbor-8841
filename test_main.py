import json
import subprocess
import sys
import unittest
from pathlib import Path

BOT = Path(__file__).with_name("main.py")
STEP = 900000
P = 30_000_000_000
FIRST_FINAL_T = 1796991300000  # 2026-12-11T12:15:00Z first final close (RULES)
LAST_FINAL_T = 1797249600000  # 2026-12-14T12:00:00Z last final close = first + 287*STEP


def candle(asset, t, close, open_=None):
    o = close if open_ is None else open_
    return json.dumps({"asset": asset, "t": t, "open": str(o), "high": str(max(o, close)),
                       "low": str(min(o, close)), "close": str(close), "volume": "0"})


def run(lines):
    p = subprocess.run([sys.executable, str(BOT)], input="\n".join(lines) + "\n",
                       capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    assert p.stderr == ""
    out = p.stdout.strip().split("\n") if p.stdout.strip() else []
    assert len(out) == len(lines), (len(out), len(lines))
    return [json.loads(x) for x in out]


def stream_at(first_t, steps, price):
    lines, meta = [], []
    for k in range(steps):
        t = first_t + k * STEP
        for a in ("ETH", "SOL", "RAY"):
            lines.append(candle(a, t, price(a, k)))
            meta.append((a, k, t))
    return lines, meta


class TestHorizonGuard(unittest.TestCase):
    def test_relative_guard_holds_at_step_287(self):
        # RED first: a bot with only the absolute guard (or none) buys at idx 287
        # on a rising stream that starts far before the final window.
        first = 1700000100000
        lines, meta = stream_at(first, 288, lambda a, k: P + (P // 100) * k)
        dec = run(lines)
        last = [d for d, (a, k, t) in zip(dec, meta) if k == 287]
        self.assertEqual(last, [{"action": "hold"}] * 3, last)

    def test_absolute_guard_holds_at_final_last_even_when_relative_idx_small(self):
        # RED for the dual guard: 30-step stream ending exactly at LAST_FINAL_T.
        # Relative idx is only 29, so without the absolute guard the bot buys
        # on the last line, which the ledger rejects after_end (no next candle).
        first = LAST_FINAL_T - 29 * STEP
        def px(a, k):
            return P if k < 29 else P + P // 5
        lines, meta = stream_at(first, 30, px)
        dec = run(lines)
        last = [d for d, (a, k, t) in zip(dec, meta) if k == 29]
        self.assertEqual(last, [{"action": "hold"}] * 3, last)

    def test_step_before_final_last_may_trade(self):
        # Decision at LAST_FINAL_T-STEP fills at the last candle open: allowed.
        first = LAST_FINAL_T - 29 * STEP
        def px(a, k):
            return P if k < 28 else P + P // 5
        lines, meta = stream_at(first, 30, px)
        dec = run(lines)
        prev = [d for d, (a, k, t) in zip(dec, meta) if k == 28]
        self.assertTrue(any(d.get("action") == "buy" for d in prev), prev)
        last = [d for d, (a, k, t) in zip(dec, meta) if k == 29]
        self.assertEqual(last, [{"action": "hold"}] * 3, last)

    def test_final_window_288_last_holds(self):
        lines, meta = stream_at(FIRST_FINAL_T, 288, lambda a, k: P + (P // 250) * k)
        self.assertEqual(meta[-1][2], LAST_FINAL_T)
        dec = run(lines)
        last = [d for d, (a, k, t) in zip(dec, meta) if k == 287]
        self.assertEqual(last, [{"action": "hold"}] * 3, last)

    def test_protocol_and_bootstrap(self):
        lines, meta = stream_at(1700000100000, 60, lambda a, k: P)
        dec = run(lines)
        events = [(a, k, d) for d, (a, k, t) in zip(dec, meta) if d.get("action") in ("buy", "sell")]
        self.assertEqual(len(events), 2, events)
        self.assertEqual(events[0][2], {"action": "buy", "pct": 20})
        self.assertEqual(events[1][2], {"action": "sell", "pct": 100})
        bad = run(["garbage", "", "{}", candle("ETH", 1700000100000, P)])
        self.assertEqual(bad, [{"action": "hold"}] * 4)

    def test_deterministic_two_processes(self):
        lines, _ = stream_at(1700000100000, 80, lambda a, k: P + (P // 250) * k - (k % 7) * (P // 5000))
        self.assertEqual(run(lines), run(lines))


if __name__ == "__main__":
    unittest.main(verbosity=2)

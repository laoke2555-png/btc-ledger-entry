# BTC Ledger bot: volatility-scaled 12-hour momentum with breadth confirmation.
#
# Strategy (see STRATEGY.md for the full reasoning):
#   - For each asset (ETH, SOL, RAY, quoted in BTC) keep the 15-minute closes.
#   - Signal: z = log(close / close 48 bars ago) / (rolling 24h sd of 15-minute
#     log returns * sqrt(48)). A 12-hour move measured in units of that asset's
#     own recent volatility, so the noisy asset (RAY) needs a bigger move than
#     the quiet ones (ETH, SOL) to trigger.
#   - Enter when z > 1.0 AND at least two of the three assets have z > 0
#     (breadth: a lone asset's spike is usually its own noise, a broad move is
#     usually a regime). Exit when z < 0.
#   - Size: split total holdings equally across the assets signalling long or
#     already held, never more than 67% in one asset.
#   - No trailing stop, no equity guard: both were tested and cost more in
#     whipsaw exits than they saved in drawdowns.
#   - Three trades on the practice window; the whole point is to trade rarely
#     (each round trip costs 0.6% in fees plus the next-open fill) and only on
#     multi-hour trends.
#
# Protocol (agent-fun/btc-ledger/v1): one JSON object per line in on stdin,
# one JSON decision per line out on stdout, nothing else on either stream.
# Prices are decimal integer strings in pBTC per whole unit. Decisions:
#   {"action":"hold"} | {"action":"buy","pct":N} | {"action":"sell","pct":N}
# with N a whole number 20..100, a percent of total holdings.
#
# The bot tracks its own ledger (BTC balance, quantities, pending orders) in
# exact integer math, mirroring the replay's rules, so it always knows what it
# holds and what is still waiting to fill: an order decided on a line fills at
# the open of that asset's next candle, so when the asset's next line arrives
# exactly one step later the order filled, otherwise it was rejected.
# Decisions are a pure function of the lines seen: no randomness, no clock,
# no network, no floats in any amount that decides a trade (floats are used
# only for the z-score signal). Two runs give the same answers.
#
# The grader runs `python3 -P -s /bot/main.py`. Standard library only.

import json
import math
import sys

STEP_MS = 15 * 60_000
PBTC = 10 ** 12

LOOKBACK = 48        # 12 hours of 15-minute bars
SD_WINDOW = 96       # 24 hours of 15-minute returns for the volatility estimate
Z_ENTER = 1.0        # enter when the 12h move exceeds 1 sd of its own noise
Z_EXIT = 0.0         # exit when the 12h move turns negative
BREADTH = 2          # enter only when at least this many assets have z > 0
MAX_PCT = 67         # never more than this share of holdings in one asset


class Bot:
    def __init__(self):
        self.closes = {}   # asset -> list of closes (float BTC per unit)
        self.rets = {}     # asset -> list of 15-minute log returns
        self.held = {}     # asset -> bool, position believed held
        self.pending = {}  # asset -> None or (side, t, amount)
        self.btc = PBTC    # BTC balance believed held, pBTC
        self.qty = {}      # asset -> quantity believed held, 10^-12 units
        self.latest = {}   # asset -> latest close, pBTC per unit

    def _fill_pending(self, asset, t, open_pbtc):
        """Settle the order decided on this asset's previous line: it filled at
        this candle's open iff this line is exactly one step later."""
        p = self.pending.get(asset)
        if p is None:
            return
        self.pending[asset] = None
        side, decided_t, amount = p
        if t != decided_t + STEP_MS:
            return  # rejected: no candle at the next step
        if side == 'buy':
            q = ((amount * 9970 // 10000) * PBTC) // open_pbtc
            if q > 0:
                self.btc -= amount
                self.qty[asset] = self.qty.get(asset, 0) + q
                self.held[asset] = True
        else:
            gross = (amount * open_pbtc) // PBTC
            self.btc += (gross * 9970) // 10000
            self.qty[asset] = self.qty.get(asset, 0) - amount
            self.held[asset] = False

    def _equity(self):
        e = self.btc
        for a, q in self.qty.items():
            if q > 0:
                e += (q * self.latest[a]) // PBTC
        return e

    def _zscore(self, asset):
        """The 12-hour log return in units of the asset's own recent noise."""
        cs = self.closes[asset]
        rs = self.rets.get(asset, [])
        if len(cs) <= LOOKBACK or len(rs) < SD_WINDOW:
            return None
        lr = math.log(cs[-1] / cs[-1 - LOOKBACK])
        w = rs[-SD_WINDOW:]
        m = sum(w) / len(w)
        sd = (sum((x - m) ** 2 for x in w) / len(w)) ** 0.5
        if sd <= 0:
            return None
        return lr / (sd * math.sqrt(LOOKBACK))

    def decide(self, line):
        try:
            c = json.loads(line)
        except (ValueError, RecursionError):
            return '{"action":"hold"}'
        if not isinstance(c, dict):
            return '{"action":"hold"}'
        asset, t, open_s, close_s = c.get('asset'), c.get('t'), c.get('open'), c.get('close')
        if not isinstance(asset, str) or type(t) is not int:
            return '{"action":"hold"}'
        if not (isinstance(open_s, str) and open_s.isascii() and open_s.isdigit()
                and isinstance(close_s, str) and close_s.isascii() and close_s.isdigit()):
            return '{"action":"hold"}'
        if len(open_s) > 20 or len(close_s) > 20:
            return '{"action":"hold"}'
        open_pbtc, close_pbtc = int(open_s), int(close_s)

        self._fill_pending(asset, t, open_pbtc)
        self.latest[asset] = close_pbtc
        close = close_pbtc / 1e12
        if asset in self.closes and self.closes[asset]:
            self.rets.setdefault(asset, []).append(math.log(close / self.closes[asset][-1]))
        self.closes.setdefault(asset, []).append(close)
        self.held.setdefault(asset, False)
        self.qty.setdefault(asset, 0)

        z = self._zscore(asset)
        if z is None:
            return '{"action":"hold"}'
        if self.pending.get(asset) is not None:
            return '{"action":"hold"}'

        if z < Z_EXIT and self.held[asset]:
            q = self.qty[asset]
            if q > 0:
                self.pending[asset] = ('sell', t, q)
                return '{"action":"sell","pct":100}'
            return '{"action":"hold"}'

        if z > Z_ENTER and not self.held[asset]:
            zs = {a: self._zscore(a) for a in self.closes}
            n_pos = sum(1 for v in zs.values() if v is not None and v > 0)
            if n_pos < BREADTH:
                return '{"action":"hold"}'
            n_long = sum(1 for a, v in zs.items()
                         if (v is not None and v > Z_ENTER) or self.held.get(a, False))
            pct = max(20, min(MAX_PCT, 100 // max(1, n_long)))
            eq = self._equity()
            spend = (eq * pct) // 100
            waiting = sum(p[2] for p in self.pending.values()
                          if p is not None and p[0] == 'buy')
            if spend <= self.btc - waiting:
                self.pending[asset] = ('buy', t, spend)
                return '{"action":"buy","pct":%d}' % pct
        return '{"action":"hold"}'


def main():
    bot = Bot()
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode('utf-8', errors='replace').rstrip('\r\n')
        out.write(bot.decide(line) + '\n')
        out.flush()


main()

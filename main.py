"""Slow-grind confirmed-momentum paper trader for the pump.fun 6-hour replay.

Idea in one line: do not snipe creations and do not chase vertical candles;
buy only coins that have already attracted broad, buy-dominated flow into a
real reserve deep enough for a qualifying order, then leave quickly when the
flow or the price stops agreeing.

Design notes
------------
* The order cap is 1% of real quote reserves, so a qualifying 0.01 SOL buy
  needs roughly 1 SOL of real reserves.  Entry therefore waits for proof of
  demand instead of buying at creation, where the cap is near zero.
* Every position is sold in full exactly once (trailing take-profit, stop,
  flow-reversal exit, or time stop), which makes each entered coin a clean
  round trip and keeps the 20-coin minimum easy to audit.
* Sizing is deliberately small (0.015 to 0.025 SOL) and the bot stops after
  30 entries: on the dev window, marginal extra trades and larger size both
  destroyed expectancy, while small size kept fees and drawdown trivial.  A
  global equity guard also shrinks new risk after losses, so the 50% drawdown
  limit is defended long before it is approached.
* A pace check compares distinct coins entered against elapsed slots.  If the
  bot falls behind the pace needed for 20 round trips, the entry gates relax
  in steps and size drops to the qualifying minimum: qualification first,
  optimisation second.
* Fully deterministic: no clock, no randomness, no network, no environment.
  Iteration order is always sorted or insertion order.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- qualification and sizing -------------------------------------------------
MIN_QUALIFYING_BUY = 12_000_000          # 0.012 SOL, safely over the 0.01 bar
TARGET_DISTINCT = 24                     # aim past 20 in case a fill is refused
MAX_POSITION = 25_000_000               # 0.025 SOL hard cap per coin: small, many, survivable
BASE_POSITION = 15_000_000               # 0.015 SOL for a merely good signal
BUY_SLIPPAGE_BPS = 1_500
SELL_SLIPPAGE_BPS = 3_000

# --- entry gates (strict tier) ------------------------------------------------
MIN_REAL_RESERVE = 10_000_000_000         # cap then allows >= 0.014 SOL
MAX_REAL_RESERVE = 90_000_000_000        # very deep curves rarely move enough
MIN_TRADES = 40
MIN_BUYERS = 15
MIN_BUY_SHARE = 0.68                     # buy SOL / all SOL, recent window
MIN_MOMENTUM = 0.03                      # price gain over the lookback
MAX_MOMENTUM = 0.18                      # beyond this it is a chase, not a trend
MAX_PULLBACK_FROM_PEAK = 0.06
FLOW_WINDOW_SLOTS = 400
PRICE_LOOKBACK_SLOTS = 200

# --- exits --------------------------------------------------------------------
STOP_RATIO = 0.88                        # mark value / cost
HARD_TAKE_PROFIT = 1.60
TRAIL_ARM_RATIO = 1.18                   # trailing stop arms here ...
TRAIL_GIVEBACK = 0.07                    # ... and exits 7% under the peak mark
FLOW_EXIT_RATIO = 1.03                   # take a small win if flow flips hard
MAX_HOLD_SLOTS = 2_400                   # ~16 minutes at 400 ms slots
STALE_HOLD_SLOTS = 350                   # leave a flat trade sooner
STALE_RATIO = 1.04

# --- bookkeeping --------------------------------------------------------------
PRUNE_AFTER_SLOTS = 6_000
MAX_TRACKED = 4_000
MAX_ENTRIES = 30
ENTRY_COOLDOWN_SLOTS = 45


class MintStats:
    __slots__ = ("created_slot", "last_slot", "trades", "buyers", "flow", "prices", "peak_price")

    def __init__(self, slot):
        self.created_slot = slot
        self.last_slot = slot
        self.trades = 0
        self.buyers = set()
        self.flow = deque()              # (slot, signed lamports); buys positive
        self.prices = deque()            # (slot, price) samples, one per batch at most
        self.peak_price = 0.0


stats = {}                               # mint -> MintStats, insertion ordered
entered = set()                          # mints we have ever sent a buy for
entry_meta = {}                          # mint -> dict(slot, real_reserve, peak_ratio)
selling = set()                          # mints with a sell already sent
first_slot = None
last_entry_slot = -10**9


def curve_price(curve):
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def update_stats(state, batch):
    """Fold this batch's trade events into per-mint flow and price history."""
    touched = []
    seen = set()
    for e in batch["events"]:
        mint = e["mint"]
        slot = e.get("slot", batch["slot"])
        st = stats.get(mint)
        if st is None:
            st = MintStats(slot)
            stats[mint] = st
        st.last_slot = slot
        if e["event"] == "TradeEvent":
            st.trades += 1
            amount = int(e.get("quote_amount") or e.get("sol_amount") or 0)
            if e.get("is_buy"):
                st.flow.append((slot, amount))
                user = e.get("user")
                if user and len(st.buyers) < 64:
                    st.buyers.add(user)
            else:
                st.flow.append((slot, -amount))
        if mint not in seen:
            seen.add(mint)
            touched.append(mint)
    # One price sample per touched mint per batch, from the shim's reserves.
    for mint in touched:
        st = stats[mint]
        price = curve_price(state.curves.get(mint))
        if price > 0:
            if not st.prices or st.prices[-1][0] != batch["slot"]:
                st.prices.append((batch["slot"], price))
            else:
                st.prices[-1] = (batch["slot"], price)
            if price > st.peak_price:
                st.peak_price = price
        cutoff = batch["slot"] - FLOW_WINDOW_SLOTS
        while st.flow and st.flow[0][0] < cutoff:
            st.flow.popleft()
        cutoff = batch["slot"] - PRICE_LOOKBACK_SLOTS - 40
        while len(st.prices) > 2 and st.prices[0][0] < cutoff:
            st.prices.popleft()
    return touched


def prune(state, slot):
    """Drop stale, unheld mints so a 6-hour replay stays memory-light."""
    if len(stats) <= MAX_TRACKED:
        return
    held = set(state.positions)
    stale = [m for m, st in stats.items()
             if m not in held and m not in entered and slot - st.last_slot > PRUNE_AFTER_SLOTS]
    for mint in stale:
        del stats[mint]
    if len(stats) > MAX_TRACKED:  # still too many: drop oldest unheld first
        for mint in list(stats):
            if len(stats) <= MAX_TRACKED:
                break
            if mint not in held and mint not in entered:
                del stats[mint]


def flow_summary(st):
    buy = sell = 0
    for _, amount in st.flow:
        if amount >= 0:
            buy += amount
        else:
            sell -= amount
    total = buy + sell
    share = buy / total if total else 0.0
    return buy, sell, share


def momentum(st, slot):
    """Price change versus the sample nearest PRICE_LOOKBACK_SLOTS ago."""
    if len(st.prices) < 2:
        return 0.0
    now_price = st.prices[-1][1]
    target = slot - PRICE_LOOKBACK_SLOTS
    base = st.prices[0][1]
    for s, p in st.prices:
        if s <= target:
            base = p
        else:
            break
    if base <= 0:
        return 0.0
    return now_price / base - 1.0


def equity_estimate(state):
    """Cash plus a haircut mark of open positions, in lamports."""
    total = state.cash
    for mint, holding in state.positions.items():
        price = curve_price(state.curves.get(mint))
        total += int(holding.token_amount * price * 0.92)
    return total


def pace_relaxation(slot):
    """0 = strict gates; higher = behind pace for 20 distinct coins, relax."""
    if first_slot is None:
        return 0
    elapsed = slot - first_slot
    # Want the distinct-coin count comfortably done inside ~4 hours of slots,
    # leaving the tail of the window for pure optimisation.
    expected = min(TARGET_DISTINCT, 3 + elapsed // 1_800)
    behind = expected - len(entered)
    if behind <= 0:
        return 0
    if behind <= 3:
        return 1
    if behind <= 7:
        return 2
    return 3


def entry_score(state, mint, relax):
    """Return (score, size_lamports) or None when the coin does not qualify."""
    curve = state.curves.get(mint)
    st = stats.get(mint)
    if curve is None or st is None or curve.complete:
        return None
    real = curve.real_quote_reserves
    min_real = MIN_REAL_RESERVE if relax < 2 else 1_250_000_000
    if real < min_real or real > MAX_REAL_RESERVE:
        return None
    cap = state.max_buy_lamports(mint)
    if cap < MIN_QUALIFYING_BUY:
        return None
    min_trades = MIN_TRADES if relax == 0 else (7 if relax == 1 else 5)
    min_buyers = MIN_BUYERS if relax == 0 else (4 if relax == 1 else 3)
    if st.trades < min_trades or len(st.buyers) < min_buyers:
        return None
    buy, sell, share = flow_summary(st)
    min_share = MIN_BUY_SHARE if relax == 0 else (0.56 if relax == 1 else 0.50)
    if share < min_share or buy <= sell:
        return None
    mom = momentum(st, state.slot)
    min_mom = MIN_MOMENTUM if relax == 0 else (0.03 if relax == 1 else -0.02)
    if mom < min_mom or mom > MAX_MOMENTUM:
        return None
    price = curve_price(curve)
    if price <= 0 or st.peak_price <= 0:
        return None
    pullback = 1.0 - price / st.peak_price
    if pullback > MAX_PULLBACK_FROM_PEAK + 0.04 * relax:
        return None
    # Net inflow relative to depth: demand that is actually moving the curve.
    net_flow_ratio = (buy - sell) / real if real else 0.0
    if relax == 0 and net_flow_ratio < 0.04:
        return None

    score = (
        2.2 * min(mom, 0.6)
        + 1.6 * (share - 0.5)
        + 1.2 * min(net_flow_ratio, 0.35)
        + 0.25 * min(len(st.buyers), 20) / 20
        + 0.20 * min(st.trades, 60) / 60
        - 1.5 * pullback
    )
    if relax >= 2:
        size = MIN_QUALIFYING_BUY + 3_000_000
    else:
        size = int(BASE_POSITION * (0.7 + score))
        size = max(MIN_QUALIFYING_BUY + 3_000_000, min(size, MAX_POSITION))
    size = min(size, int(cap * 0.97))
    if size < MIN_QUALIFYING_BUY:
        return None
    return score, size


def exit_orders(state, budget):
    """Sell whole positions whose thesis has ended; exits outrank entries."""
    orders = []
    for mint in sorted(state.positions):
        if len(orders) >= budget:
            break
        if mint in selling:
            continue
        holding = state.positions[mint]
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        meta = entry_meta.setdefault(
            mint, {"slot": state.slot, "real_reserve": curve.real_quote_reserves, "peak_ratio": 1.0})
        price = curve_price(curve)
        if price <= 0 or holding.cost_lamports <= 0:
            continue
        ratio = holding.token_amount * price / holding.cost_lamports
        if ratio > meta["peak_ratio"]:
            meta["peak_ratio"] = ratio
        age = state.slot - meta["slot"]
        st = stats.get(mint)
        _, _, share = flow_summary(st) if st is not None else (0, 0, 0.5)

        reason = None
        if ratio <= STOP_RATIO:
            reason = "stop"
        elif ratio >= HARD_TAKE_PROFIT:
            reason = "take_profit"
        elif meta["peak_ratio"] >= TRAIL_ARM_RATIO and ratio <= meta["peak_ratio"] * (1 - TRAIL_GIVEBACK):
            reason = "trailing"
        elif age >= STALE_HOLD_SLOTS and ratio < STALE_RATIO:
            reason = "stale"
        elif age >= MAX_HOLD_SLOTS:
            reason = "time"
        elif age >= 120 and ratio >= FLOW_EXIT_RATIO and share <= 0.30:
            reason = "flow_flip"
        elif (age >= 120 and ratio < 0.97 and meta["real_reserve"] > 0
              and curve.real_quote_reserves < 0.75 * meta["real_reserve"]):
            reason = "liquidity_drain"
        if reason is None:
            continue
        selling.add(mint)
        orders.append({
            "side": "sell",
            "mint": mint,
            "token_amount": holding.token_amount,
            "max_slippage_bps": SELL_SLIPPAGE_BPS,
        })
    return orders


def on_batch(state, batch):
    global first_slot, last_entry_slot
    if first_slot is None:
        first_slot = batch["slot"]
    touched = update_stats(state, batch)
    prune(state, batch["slot"])

    caps = state.hello["caps"]
    budget = caps["max_orders_per_batch"]
    orders = exit_orders(state, budget)

    # Equity guard: defend the drawdown limit by shrinking new risk after
    # losses; only minimum-size quota trades survive deep damage.
    equity = equity_estimate(state)
    capital = int(state.hello["capital"]["lamports"])
    relax = pace_relaxation(batch["slot"])
    if equity < capital * 0.78 and len(entered) >= TARGET_DISTINCT:
        return orders
    size_factor = 1.0
    if equity < capital * 0.92:
        size_factor = 0.55
    if equity < capital * 0.85:
        size_factor = 0.35

    if len(entered) >= MAX_ENTRIES or batch["slot"] - last_entry_slot < ENTRY_COOLDOWN_SLOTS:
        return orders
    slots = caps["max_open_positions"] - state.committed_position_count()
    # Positions we are exiting this batch still occupy their slot until the
    # sell fills, so they are deliberately not counted as free here.
    if slots <= 0 or len(orders) >= budget:
        return orders

    free = state.free_cash_lamports()
    tx = state.tx_fee_lamports()
    candidates = []
    for mint in touched:
        if mint in entered or mint in state.positions:
            continue
        judged = entry_score(state, mint, relax)
        if judged is not None:
            candidates.append((judged[0], mint, judged[1]))
    # Deterministic order: best score first, mint as the tiebreak.
    candidates.sort(key=lambda c: (-c[0], c[1]))

    for _score, mint, size in candidates:
        if slots <= 0 or len(orders) >= budget:
            break
        sized = int(size * size_factor)
        if relax >= 2:
            sized = max(sized, MIN_QUALIFYING_BUY)
        if sized < MIN_QUALIFYING_BUY:
            continue
        if free < sized + tx:
            continue
        curve = state.curves[mint]
        entered.add(mint)
        last_entry_slot = batch["slot"]
        entry_meta[mint] = {
            "slot": batch["slot"],
            "real_reserve": curve.real_quote_reserves,
            "peak_ratio": 1.0,
        }
        orders.append({
            "side": "buy",
            "mint": mint,
            "quote_lamports": sized,
            "max_slippage_bps": BUY_SLIPPAGE_BPS,
        })
        free -= sized + tx
        slots -= 1
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)

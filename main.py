"""Ebb-and-Return: pullback re-entry after a first impulse, for pumpfun-replay/v2.

Most sprint bots chase the first vertical move. This one deliberately does
not. A coin must first prove an impulse (price well above its create price,
real SOL in the curve, a broad set of distinct buyers), then ebb: fall a
measured amount from its peak without the creator selling, without one
wallet dominating the tape, and with recent flow turning back to the buy
side. Only that second look is bought, ranked per batch by a composite of
seven signals (pullback shape, run-up size, buyer diversity, recent flow
dominance, reserve velocity, climb smoothness, repeat-buyer share).

Exits are mechanical: a hard stop, a partial bank into strength, a trailing
stop on the remainder, a creator-sell eject, a stale-tape eject and a max
hold. A small breadth tier (tiny stakes, looser bar, at most two open)
keeps the 20-mint round-trip guardrail filled while the core tier waits
for quality; it switches off once 24 distinct mints have been bought.

Deterministic: no clock, no randomness, no I/O beyond the shim.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- entry window -----------------------------------------------------------
MIN_AGE = 28            # slots since create before a core entry
MAX_AGE = 1100          # slots; after this the impulse story is stale
MIN_RESERVE = 7 * SOL
MAX_RESERVE = 58 * SOL
MIN_RUNUP = 0.30
MAX_RUNUP = 1.2
MIN_PULLBACK = 0.12
MAX_PULLBACK = 0.35
MIN_BUYERS = 18
MAX_SELL_RATIO = 0.35
MAX_WALLET_SHARE = 0.25
CORE_SCORE_BAR = 68.0
CORE_MAX_OPEN = 3
CORE_STAKE_MIN = int(0.15 * SOL)
CORE_STAKE_MAX = int(0.50 * SOL)

# --- breadth tier -----------------------------------------------------------
BREADTH_SCORE_BAR = 50.0
BREADTH_MAX_OPEN = 2
BREADTH_STAKE = int(0.016 * SOL)
BREADTH_UNTIL_MINTS = 24
BREADTH_MIN_RESERVE = 3 * SOL
BREADTH_MAX_AGE = 700

# --- exits ------------------------------------------------------------------
STOP = -0.045
BANK_AT = 0.22
BANK_PART = 0.40
TRAIL_ARM = 0.12
TRAIL_DROP = 0.11
MAX_HOLD = 1500
STALE_SLOTS = 240      # no trade on the coin for this long
BUY_SLIPPAGE_BPS = 1200
SELL_SLIPPAGE_BPS = 2500
FLOW_WINDOW = 90       # slots of tape kept for recent-flow signals

# --- pyramiding adds ---------------------------------------------------------
# A single buy is capped at 1% of real reserves, so a runner can only be
# sized by adding as it proves itself: each add needs the position in
# profit, price back near its peak (the ebb fully reclaimed), recent flow
# still buy-dominated, and a cooldown since the last add.
ADD_MIN_RATIO = 0.15
ADD_NEAR_PEAK = 0.99
ADD_MIN_FLOW_DOM = 0.60
ADD_COOLDOWN = 80
ADD_MAX = 4
ADD_AMOUNT = int(0.25 * SOL)
ADD_MAX_COST = int(1.2 * SOL)


class Coin:
    __slots__ = (
        "mint", "creator", "created_slot", "create_price", "peak_price",
        "last_price", "last_trade_slot", "buyers", "buyer_counts",
        "bought", "sold", "largest_buy", "creator_sold", "flow",
        "up_samples", "samples", "reserve_peak",
    )

    def __init__(self, mint, creator, slot, price):
        self.mint = mint
        self.creator = creator
        self.created_slot = slot
        self.create_price = price
        self.peak_price = price
        self.last_price = price
        self.last_trade_slot = slot
        self.buyers = set()
        self.buyer_counts = {}
        self.bought = 0
        self.sold = 0
        self.largest_buy = 0
        self.creator_sold = False
        self.flow = deque()          # (slot, signed lamports)
        self.up_samples = 0
        self.samples = 0
        self.reserve_peak = 0


coins = {}          # mint -> Coin, first-seen order
bought_mints = set()
core_open = set()   # mints bought by the core tier (until flat)
breadth_open = set()
position_meta = {}  # mint -> [entry_slot, peak_value_ratio, banked]
add_meta = {}       # mint -> [adds_done, last_add_slot]


def price_of(curve):
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def tri(value, ideal, width):
    """Triangular score 0..1, peaking at ideal."""
    return max(0.0, 1.0 - abs(value - ideal) / width)


def observe(state, batch):
    slot = batch["slot"]
    for e in batch["events"]:
        mint = e["mint"]
        kind = e["event"]
        if kind == "CreateEvent":
            curve = state.curves.get(mint)
            coins[mint] = Coin(mint, e.get("creator"), e["slot"], price_of(curve))
            continue
        coin = coins.get(mint)
        if coin is None:
            continue
        if kind != "TradeEvent":
            continue
        coin.last_trade_slot = e["slot"]
        amount = int(e.get("quote_amount") or e.get("sol_amount") or 0)
        user = e.get("user")
        if e.get("is_buy"):
            coin.bought += amount
            if amount > coin.largest_buy:
                coin.largest_buy = amount
            if user and user != coin.creator:
                coin.buyers.add(user)
                coin.buyer_counts[user] = coin.buyer_counts.get(user, 0) + 1
            coin.flow.append((e["slot"], amount))
        else:
            coin.sold += amount
            if user and user == coin.creator:
                coin.creator_sold = True
            coin.flow.append((e["slot"], -amount))
        while coin.flow and coin.flow[0][0] < slot - FLOW_WINDOW:
            coin.flow.popleft()
        curve = state.curves.get(mint)
        p = price_of(curve)
        if p > 0:
            if coin.last_price > 0:
                coin.samples += 1
                if p >= coin.last_price:
                    coin.up_samples += 1
            coin.last_price = p
            if p > coin.peak_price:
                coin.peak_price = p
        if curve is not None and curve.real_quote_reserves > coin.reserve_peak:
            coin.reserve_peak = curve.real_quote_reserves


def score_coin(coin, curve, slot, breadth=False):
    """Composite 0..100, or None when a veto fires. The breadth tier
    relaxes the reserve/age/buyer gates but keeps every safety veto."""
    price = price_of(curve)
    if price <= 0 or coin.create_price <= 0 or coin.peak_price <= 0:
        return None
    age = slot - coin.created_slot
    reserve = curve.real_quote_reserves
    runup = price / coin.create_price - 1.0
    pullback = 1.0 - price / coin.peak_price
    if coin.creator_sold or curve.complete:
        return None
    min_age = 14 if breadth else MIN_AGE
    max_age = BREADTH_MAX_AGE if breadth else MAX_AGE
    min_reserve = BREADTH_MIN_RESERVE if breadth else MIN_RESERVE
    min_buyers = 5 if breadth else MIN_BUYERS
    if not (min_age <= age <= max_age):
        return None
    if not (min_reserve <= reserve <= MAX_RESERVE):
        return None
    if not ((0.08 if breadth else MIN_RUNUP) <= runup <= MAX_RUNUP):
        return None
    if not ((0.03 if breadth else MIN_PULLBACK) <= pullback <= MAX_PULLBACK):
        return None
    if len(coin.buyers) < min_buyers or coin.bought <= 0:
        return None
    if coin.sold / coin.bought > MAX_SELL_RATIO:
        return None
    if coin.largest_buy / coin.bought > MAX_WALLET_SHARE:
        return None
    # Reserve must not be collapsing from its own peak.
    if coin.reserve_peak > 0 and reserve < 0.62 * coin.reserve_peak:
        return None

    recent_buy = sum(a for _, a in coin.flow if a > 0)
    recent_sell = -sum(a for _, a in coin.flow if a < 0)
    if recent_buy + recent_sell <= 0:
        return None
    flow_dom = recent_buy / (recent_buy + recent_sell)
    if flow_dom < 0.52:      # the ebb has not turned back yet
        return None
    repeat = 0.0
    if coin.buyer_counts:
        repeat = sum(1 for c in coin.buyer_counts.values() if c >= 2) / len(coin.buyer_counts)
    smoothness = coin.up_samples / coin.samples if coin.samples else 0.5
    velocity = min(1.0, (reserve / SOL) / max(1.0, age / 100.0) / 6.0)
    diversity = min(1.0, len(coin.buyers) / 34.0)

    score = 100.0 * (
        0.22 * tri(pullback, 0.13, 0.17)
        + 0.16 * tri(runup, 0.62, 0.85)
        + 0.17 * diversity
        + 0.17 * flow_dom
        + 0.10 * velocity
        + 0.09 * smoothness
        + 0.09 * min(1.0, repeat * 2.2)
    )
    return score


def exit_orders(state, batch, orders, budget):
    slot = batch["slot"]
    for mint, holding in list(state.positions.items()):
        if len(orders) >= budget:
            break
        curve = state.curves.get(mint)
        coin = coins.get(mint)
        if curve is None or curve.complete or holding.cost_lamports <= 0:
            continue
        value = holding.token_amount * price_of(curve)
        ratio = value / holding.cost_lamports - 1.0
        meta = position_meta.setdefault(mint, [slot, ratio, False])
        if ratio > meta[1]:
            meta[1] = ratio
        age_held = slot - meta[0]
        stale = coin is not None and slot - coin.last_trade_slot > STALE_SLOTS
        creator_dump = coin is not None and coin.creator_sold
        sell_all = (
            ratio <= STOP
            or creator_dump
            or stale
            or age_held >= MAX_HOLD
            or (meta[1] >= TRAIL_ARM and ratio <= meta[1] - TRAIL_DROP)
        )
        if sell_all:
            orders.append({
                "side": "sell", "mint": mint,
                "token_amount": holding.token_amount,
                "max_slippage_bps": SELL_SLIPPAGE_BPS,
            })
            meta[2] = True
        elif ratio >= BANK_AT and not meta[2]:
            part = int(holding.token_amount * BANK_PART)
            if part > 0:
                orders.append({
                    "side": "sell", "mint": mint, "token_amount": part,
                    "max_slippage_bps": SELL_SLIPPAGE_BPS,
                })
                meta[2] = True
    return orders


def on_batch(state, batch):
    observe(state, batch)
    slot = batch["slot"]
    caps = state.hello["caps"]
    budget = caps["max_orders_per_batch"]
    orders = exit_orders(state, batch, [], budget)

    # Forget flat positions' tier tags.
    held = set(state.positions)
    pending_buys = {p.order["mint"] for p in state.pending.values() if p.order["side"] == "buy"}
    live = held | pending_buys
    core_open.intersection_update(live)
    breadth_open.intersection_update(live)
    for mint in list(position_meta):
        if mint not in live:
            del position_meta[mint]
    for mint in list(add_meta):
        if mint not in live:
            del add_meta[mint]

    slots_free = caps["max_open_positions"] - state.committed_position_count()
    if len(orders) >= budget:
        return orders

    tx = state.tx_fee_lamports()
    free = state.free_cash_lamports()
    # Orders already queued this batch will pay tx fees too.
    free -= tx * len(orders)

    # Pyramiding adds into proven core runners (never breadth coins).
    selling = {o["mint"] for o in orders if o["side"] == "sell"}
    for mint in sorted(core_open):
        if len(orders) >= budget:
            break
        holding = state.positions.get(mint)
        coin = coins.get(mint)
        curve = state.curves.get(mint)
        if holding is None or coin is None or curve is None or curve.complete:
            continue
        if mint in selling or coin.creator_sold:
            continue
        adds, last_add = add_meta.get(mint, [0, -10 ** 9])
        if adds >= ADD_MAX or slot - last_add < ADD_COOLDOWN:
            continue
        if holding.cost_lamports >= ADD_MAX_COST:
            continue
        price = price_of(curve)
        if price <= 0 or coin.peak_price <= 0 or holding.cost_lamports <= 0:
            continue
        ratio = holding.token_amount * price / holding.cost_lamports - 1.0
        if ratio < ADD_MIN_RATIO or price < ADD_NEAR_PEAK * coin.peak_price:
            continue
        recent_buy = sum(a for _, a in coin.flow if a > 0)
        recent_sell = -sum(a for _, a in coin.flow if a < 0)
        if recent_buy + recent_sell <= 0:
            continue
        if recent_buy / (recent_buy + recent_sell) < ADD_MIN_FLOW_DOM:
            continue
        amount = min(state.max_buy_lamports(mint), ADD_AMOUNT,
                     ADD_MAX_COST - holding.cost_lamports)
        if amount < int(0.05 * SOL) or free < amount + tx:
            continue
        orders.append({
            "side": "buy", "mint": mint, "quote_lamports": amount,
            "max_slippage_bps": BUY_SLIPPAGE_BPS,
        })
        add_meta[mint] = [adds + 1, slot]
        free -= amount + tx

    candidates = []
    for mint, coin in coins.items():
        if mint in bought_mints or mint in live:
            continue
        if slot - coin.created_slot > MAX_AGE:
            continue
        curve = state.curves.get(mint)
        if curve is None:
            continue
        score = score_coin(coin, curve, slot)
        if score is None and len(bought_mints) < BREADTH_UNTIL_MINTS:
            relaxed = score_coin(coin, curve, slot, breadth=True)
            if relaxed is not None and relaxed >= BREADTH_SCORE_BAR:
                # Ranked below every core candidate: breadth never
                # outbids a core entry for a free slot.
                candidates.append((relaxed - 100.0, mint))
            continue
        if score is not None:
            candidates.append((score, mint))
    candidates.sort(key=lambda item: (-item[0], item[1]))

    for ranked, mint in candidates:
        score = ranked + 100.0 if ranked < 0 else ranked
        core_eligible = ranked >= CORE_SCORE_BAR
        if slots_free <= 0 or len(orders) >= budget:
            break
        cap = state.max_buy_lamports(mint)
        if cap < int(0.012 * SOL):
            continue
        if core_eligible and len(core_open) < CORE_MAX_OPEN:
            stake = int(CORE_STAKE_MIN + (CORE_STAKE_MAX - CORE_STAKE_MIN)
                        * min(1.0, (score - CORE_SCORE_BAR) / 27.0))
            amount = min(cap, stake)
            tier = core_open
        elif (
            score >= BREADTH_SCORE_BAR
            and len(breadth_open) < BREADTH_MAX_OPEN
            and len(bought_mints) < BREADTH_UNTIL_MINTS
        ):
            amount = min(cap, BREADTH_STAKE)
            tier = breadth_open
        else:
            continue
        if amount < int(0.011 * SOL) or free < amount + tx:
            continue
        orders.append({
            "side": "buy", "mint": mint, "quote_lamports": amount,
            "max_slippage_bps": BUY_SLIPPAGE_BPS,
        })
        bought_mints.add(mint)
        tier.add(mint)
        free -= amount + tx
        slots_free -= 1

    # Prune coins too old to enter and not held, to bound memory.
    if slot % 500 < 2:
        for mint in list(coins):
            coin = coins[mint]
            if mint not in live and slot - coin.created_slot > MAX_AGE + 400:
                del coins[mint]
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)

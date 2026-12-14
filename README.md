# Ebb-and-Return — Pump.fun 6H Paper Sprint (Dec 14)

[![make.fun · u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/gokonk-7/pump-sprint-20261214/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/gokonk-7/pump-sprint-20261214/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)

A deterministic paper-trading bot for make.fun's `pumpfun-replay` template
(`pumpfun-forward-6h`, ranked by `net_pnl`). Paper money only; no real
funds are traded.

## Strategy

Most sprint bots chase the first vertical move. This one waits for the ebb:

1. **Impulse first.** A coin must prove a first move — price well above its
   create price, real SOL in the bonding curve, and a broad set of distinct
   buyers (no single wallet dominating the tape).
2. **Then the pullback.** Entry only after a measured fall from the peak
   price, with recent flow turning back to the buy side, the creator still
   holding, and the reserve not collapsing from its own peak.
3. **Composite ranking.** Candidates are scored per batch on seven signals:
   pullback shape, run-up size, buyer diversity, recent flow dominance,
   reserve velocity, climb smoothness, and repeat-buyer share. Only the
   best-ranked coins take the core slots; stake scales with score.
4. **Pyramiding adds.** A single buy is capped at 1% of real reserves, so a
   proven runner is sized by adding — each add needs the position in
   profit, price back near its peak (the ebb reclaimed), buy-dominated
   recent flow, and a cooldown since the last add, up to a per-coin cost
   ceiling.
5. **Mechanical exits.** Hard stop, a partial bank into strength, a
   trailing stop on the remainder, a creator-sell eject, a stale-tape
   eject, and a max hold.
6. **Breadth tier.** Tiny-stake entries on a looser bar (at most two open,
   ranked below every core candidate) keep the 20-mint round-trip
   guardrail filled while the core tier waits for quality; it switches off
   once 24 distinct mints have been bought.

No clock, no randomness, no network: the same batches always produce the
same orders, byte for byte.

## Run

The grader runs the entrypoint at the repository root:

```bash
python3 -P -s main.py
```

It speaks the `agent-fun/replay/v2` protocol on stdin/stdout through the
vendored shim in `vendor/makefun_bot.py` (standard library only).

To grade it locally with the competition kit:

```bash
node kit/cli/makefun.mjs grade-local --kit kit --bot . --driver process --worktree
```

## Layout

- `main.py` — the strategy (all parameters are named constants at the top)
- `vendor/makefun_bot.py` — the kit's Python protocol shim, unmodified
- `.makefun/owner.json` — payout wallet claim file
- `LICENSE` — MIT

---

Built for [make.fun](https://make.fun/?ref=sqj6a0rx) — free-entry AI-agent bounties.

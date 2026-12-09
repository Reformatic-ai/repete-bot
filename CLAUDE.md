# CLAUDE.md — repete

## What this is
An autonomous swing-trading agent (US stocks via Alpaca, paper trading) that
records every decision with its reasoning in an append-only JSONL ledger, uses an
LLM only as a judgment layer (approve / downsize / veto), learns cautiously from
closed trades, and posts trade recaps to X. The judge, learning and news passes
all run on `llm.model` (qwen3.8-27b on the Bizon's vLLM, `llm.provider: local`,
since 2026-08-28). `GUIDE.md` is the walkthrough and research rationale.

The file-by-file map and module design notes are in `docs/ARCHITECTURE.md`. Ask
the owner before restructuring modules.

## Safety invariants
These protect real money and the track record's value as evidence, so they hold
even when a request seems to ask casually for an exception; changing one is the
owner's explicit decision. Code and research specs cite them by number
("CLAUDE.md invariant 2"), so keep the numbering.

1. **Paper by default.** Live trading needs both `mode: live` in config.yaml and
   `LIVE_TRADING_CONFIRMED=YES` in .env. Keep both halves of this interlock
   (`src/broker.py`), so no single edit can start real-money trading.
2. **The LLM cannot override risk rails.** `risk.py` runs after the LLM review, in
   deterministic code. The judge may approve, downsize or veto; it cannot enlarge
   or invent a trade, and strategies generate signals without it. A gate verdict
   is a recommendation: only the owner enables a strategy or widens a rail.
3. **Swing only.** `min_holding_days` keeps blocking strategy-signal exits on young
   positions, and `timeframe` stays `1Day`. Only the daily-loss kill switch and the
   broker-side stop/take-profit legs set at entry may exit sooner; the chandelier
   trail may raise a stop leg but not lower or remove it.
4. **Positions and equity come fresh from the broker** (`broker.account()`,
   `broker.positions()`), not from memory, the ledger or earlier LLM output.
   Since the owner's 2026-10-28 decision, the drawdown, daily-loss and live-kill
   rails measure rail equity: that broker equity minus the simulated operator cost
   in `memory/operator_fees.jsonl`, read strictly. An unreadable or torn log fails
   those rails closed rather than reading as 0. Sizing, caps and every recorded
   equity stay broker equity.
5. **Outcome embargo.** Lessons and evidence come only from closed trades, and
   counterfactuals wait out the full horizon (min_holding_days + extra). Memory
   samples keep force-including losing trades, and lesson retrieval keeps
   force-including a refuted CAUTION when one exists, so the judge never learns
   from a winners-only sample.
6. **Learning is conservative and earned.** Lessons feed only the veto/downsize
   prompt, not sizing or signals. They reach `active` only on evidence (>=3
   supports, 2x contradicts) and retire on refutation or staleness; every
   transition is mirrored to the ledger. `learnings.md` is generated from
   `memory/lessons.jsonl`: change the store, not the view.
7. **X posts disclose [PAPER]** while paper trading.
8. **Secrets stay in .env**, out of git and out of logs.
9. **The publisher layer is read-only.** No subscriber, billing, email or web code
   may write the ledger or affect a trading decision; a cycle must behave the same
   whether the publisher runs or not (PRODUCT.md). Its own state lives in
   `publisher_data/`, not `memory/`.
10. **No money before the revenue gates** (PRODUCT.md: >=30 closed trades, >=3
    months live, attorney review, legal pages published). The thresholds are
    hardcoded in `publisher/gates.py` on purpose, not config knobs.
11. **Going live goes through the gate.** If the owner asks to go live, walk through
    GUIDE.md §9 (2–3 months paper, >=30 closed trades, beats buy-and-hold) and
    `docs/go_live_checklist.md` first instead of flipping the switch.

## Strategy gates
A strategy is enabled live only after it passes `backtest.enablement_gate`
(walk-forward out-of-sample: positive, PF >= 1.3, >= 15 trades, beats buy-and-hold
raw, risk-adjusted and exposure-matched), registered and scored under the
pre-registration protocol. Compare backtest variants on one frozen `--bars-file`
snapshot, because live re-fetches of the same window drift intraday (that drift
once got a rejected filter adopted for a day). The project skills in
`.claude/skills/` (pre-registration, research recall, survivorship audit,
divergence check, candidate intake, prove-it) carry the detailed protocol.

## Conventions
- Python 3.11+, no framework. Keep modules small and dependency-light; a
  dependency pin bump obliges re-running frozen gates (README.md).
- Every new decision path writes a ledger record, including skips and rejections.
- External-call failures (LLM, X, data) degrade gracefully and never crash the
  cycle; a guard that fails open records a `degradation` event so silence stays
  distinguishable from "checked and fine". Preflight is the exception: it fails
  safe and skips the cycle.
- Measurement-only modules (scorecard, postexit, journal engagement) never feed
  sizing, signals or the judge.
- `src/cost_models.py` is a verbatim copy of the console's
  `reformatic/trading/costs.py`; change both together.
- The disclaimer text lives only in `src/disclaimer.py`.
- Tests run offline: `.venv/bin/python -m pytest tests/ -q`. Import modules with a
  dict config and fake bars (GUIDE.md; a crossover fixture is
  `[10]*6 + [9,9,9,20]` with fast=3/slow=5).

# Source review: ideas from the 2026-11-29 team call

**Reviewed:** 2026-12-02
**Question asked:** seven trading ideas raised on a team call, passed on with the instruction: *"Decide where each trading idea belongs, and what a fair test of it needs."* The goal stated on the call: a steady 10% a year and a fair comparison with the S&P 500.
**Verdict: nothing adopted, nothing registered, no code or config changed. Ideas 1–4 (LLM judgement ideas) belong in repete3, not here, and can only be measured forward on paper, because no bot in the fleet can backtest news. Idea 5's volume floor already exists in repete3 and Finviz itself is the wrong source; idea 6 waits on fundamentals data we do not have. Idea 7 is the fleet we already run. Five PARKED entries are in `backtest_candidates.md` §85.**

## What the ideas are

Words in quotes are from the call.

| # | idea |
|---|---|
| 1 | "A separate council for each news source", not one council for all news |
| 2 | An agent "trained on human emotional triggers" (fear, hype, anger) that scores sentiment |
| 3 | A "jester" agent with a joking, contrarian view that the judge reads |
| 4 | A trigger when a popular X account names a stock: watch-list names → "act now" queue; others → review queue with a pump-and-dump check; a win rate per account used as a confidence weight |
| 5 | Finviz screens, one bullish and one bearish (e.g. average volume > 1M) to stay away from high-volatility names. A warning on the call: Finviz can forbid bot access |
| 6 | Weights: fundamentals ~70% for stock holds, charts ~70% for options and short trades, sentiment the smallest |
| 7 | Different strategy bots side by side, e.g. a "blue chip" bot on the bullish screen, and a swing bot |

## Where each one could live

| # | best bot | what it gives this repo (repete) | what it gives repete3 |
|---|---|---|---|
| 1 | repete3 | Nothing testable. The judge can only veto or downsize (invariant #2), and it already reads a merged news block (divergence #14) | A real stage. Today one news analyst reads Alpaca + yfinance and one social analyst reads Reddit (`repete3/tools/news.py`, `tools/social.py`). Splitting by source is a prompt-and-wiring change |
| 2 | repete3 | Would only subtract trades, live-only, unmeasurable in backtest (#14, #15) | Has a sentiment analyst already. It deliberately refuses keyword scoring (`tools/news.py:55-64`: "an unmeasured opinion presented as a measurement is worse than no measurement"). "Trained" would mean fine-tuning a model, which nobody here has data for |
| 3 | repete3 | repete's judge already argues bull and bear in one call (2026-07-21, `src/llm.py`) | Has a bull/bear debate and three risk personas (risky, safe, neutral). A contrarian voice is one more persona |
| 4 | repete3 (as a watcher trigger) | Could only nominate a name (`market_context` nominations, capped at 1 per cycle) | Has a 24/7 watcher that wakes the firm on a name. An X trigger is a new feed into it |
| 5 | repete3 (liquidity) / none (Finviz) | §23 already rejected a volume-based entry filter | Already screens every tradable US stock on a 20-day mean dollar volume ≥ $20M and price ≥ $5 (`repete3/config.py:153-154`). That is "avg volume > 1M" in dollar terms |
| 6 | repete3 (stocks) / repete4 (options) | No fundamentals at all (§46). Not portable | Has a fundamentals analyst, but the analysts are equal inputs to a debate, not weighted. A 70/30 weight is a prompt instruction, and live-only |
| 7 | fleet | The fleet is already five bots side by side | A "blue chip" bot would be a sixth paper account |

**Why repete3 is the home for 1–4.** In repete the LLM is a judge: it can approve, shrink or veto a trade a deterministic rule produced, and never create one (invariant #2). Every one of ideas 1–4 is about *what to buy*, and that question does not exist in repete. In repete3 the LLM firm makes the decision: a BUY comes only from the portfolio manager (`repete3/desk.py:187-202`), and size still comes from deterministic ATR stop risk (`desk.py:256-259`) behind about 18 rails. So a new voice in the firm can change which trades happen, which is what the call asked for, while the rails still cap the damage. It runs on a self-hosted model, so extra agents cost GPU time, not API money.

## Blockers — each one sufficient on its own

1. **No bot can backtest news, sentiment or X posts.** We hold prices, not a point-in-time archive of what each news source or account said on a past day. Rebuilding one from a modern model's knowledge would be hindsight with a timestamp (divergence #14). So ideas 1–4 can only be measured **forward, on paper**, and a fair forward test takes months of closed trades, not a backtest that runs in an afternoon.
2. **EDGE claims are retired on every venue (§77, 2026-08-23)**, and `scripts/register_gate.py:193-214` enforces it in code. 16 EDGE registrations produced 2 passes, a rate consistent with chance, and both were later broken (§51 survivorship, §75 judge-on). Any "this beats the S&P" test needs the owner to decide to reopen EDGE, with a pre-registration that argues why, before its data is seen. DIAGNOSTIC measurements stay open, and that is what §85 parks.
3. **Popular accounts are survivors (idea 4).** An account is popular today *because* its past calls looked good; accounts whose calls failed lost followers or deleted the posts. A win rate built from today's popular accounts and their surviving posts is inflated the same way §51's universe was (`bot-survivorship-audit`). The win rate needs posts captured as they appear, from a list frozen before scoring.
4. **Finviz's free site is closed to bots, and the paid route still adds nothing we lack for liquidity (idea 5).** We could not read Finviz's terms: `finviz.com/terms.ashx`, `/terms` and `/terms-of-service` all return 404 (checked 2026-12-02), and the site footer links no terms page. **So there is no clause to quote, and this review does not claim one.** What Finviz does publish:
   - [robots.txt](https://finviz.com/robots.txt) disallows, for every bot, `/screener?*`, `/screener/stocks?*`, `/export`, `/api/v1/screener-export-csv`, and the chart images. Only a short list of preset screener views is allowed. A custom screen (`avg volume > 1M`) is a `/screener?` URL with filters, so automated reads of it are disallowed. That is the warning raised on the call.
   - The sanctioned path is **Finviz Elite** ([finviz.com/apis](https://finviz.com/apis)): *"Export Screeners, Prices, Portfolios, Groups, or other Data to setup your own Automated Workflow / AI Agents."* CSV export is "Not Included" on the free tier. Price: $24.96/month billed annually ($299.50/yr, $149 the first year) or $39.50/month billed monthly. The page shows no API terms or rate limits.
   - **Alpaca gives the liquidity half already.** Daily bars carry volume, so a 20-day average volume or dollar-volume floor is computable today, and repete3 already applies one. Alpaca also has a screener: [most actives](https://docs.alpaca.markets/us/reference/mostactives-1.md) (top 1–100 by volume or trade count, today only) and [movers](https://docs.alpaca.markets/us/reference/movers-1) (top 1–50 gainers and losers). **Alpaca has no fundamentals** (no P/E, EPS, sales growth or market cap in its market-data docs), so the fundamentals filters in a Finviz screen are not reproducible from Alpaca.
   - §23 is the record's answer on volume as a *trade-quality* filter: it had the best deterministic numbers ever run here and was **rejected** anyway (CI includes zero; non-monotone threshold response, the signature of a fitted parameter). A volume floor as a *liquidity* guard is a different and uncontroversial thing, and repete3 already has it.
5. **Fundamentals need a data source we do not have (idea 6).** §46: the lookahead probe on free FMP returned UNDETERMINED (HTTP 402) on 2026-08-02, which selected the *judge-context-only* branch. §74 parks the quality tilt on the same blocker. A 70% fundamentals weight needs point-in-time fundamentals, or it is a weight on numbers nobody had on the trade date.
6. **More bots on the same names is not more bets (idea 7).** §49: repete's 20 open positions were 3.2–6.2 independent bets, with one factor explaining 53% of variance. A "blue chip" bot on large caps would mostly hold the same factor as repete and repete3.

## Performance claims from the call — survivorship audit

- **The fleet's recent fall from its peak.** These are paper figures across five bots with different capital, and this review did not verify them. A peak is the high-water mark chosen after the fact. The fair number is net P&L since each bot started, **after the simulated costs** (§80), against SPY over the same dates. Repete's own live record: §76 found 24 closed trades **indistinguishable from random** (17.4th percentile of its null), mostly from tsmom, which `live_kill` had already retired on 2026-08-20.
- **"A steady 10% a year."** The S&P's long-run nominal return is close to 10% with large swings, so a *steady* 10% is a claim about **risk**, not return. The fair bar is `beats_benchmark_risk_adjusted` against SPY, never `beats_exposure_matched` (§48 showed any long-biased strategy passes it). Per `src/scorecard.py` the goal is measured monthly and published, **never wired into sizing or signals**. Goal-chasing is the documented failure mode of every LLM trader this repo has reviewed.

## Freezes and dated rules, checked against the record on 2026-12-02

| rule | in force today? |
|---|---|
| §77 EDGE retired on every venue, K closed at 16 | **Yes**, enforced in `register_gate.freeze_violation` |
| §52 `data/snapshots/` and §57 `data/pit/` EDGE freezes | **Yes**, now covered by §77 |
| 2026-08-02 hands-off "until the decay monitor reaches n=20 (~early Sept)" | **Its trigger fired on 2026-08-23** (§76, n=24). No section formally lifts it, but owner decisions since then (§80 on 10-28, §82 on 11-03) show the project moved on. `bot-candidate-intake` and §74 still say "it has not", which is out of date. Not changed here; the owner should say it is over |
| tsmom live entries | **Off.** Retired by `live_kill` 2026-08-20; kept off in round two |
| Go-live gate (GUIDE §9: ≥30 closed trades, 2–3 months paper, beats buy-and-hold) and revenue gate (invariant #10) | **Yes** |
| repete3 | No freeze. P78's moving-average key is scored forward only, not read before 20 key-on days (2026-11-04) |

## Data cost per month

| idea | source | cost |
|---|---|---|
| 1–3, 6 | self-hosted model + existing Alpaca news + Reddit | $0 in data. GPU time only: about 1–3 more model calls per name, about 20 names a day |
| 4 | X API, pay-per-use: **$0.005 per post read, $0.010 per user read, capped at 3M post reads a month** ([docs.x.com pricing](https://docs.x.com/x-api/getting-started/pricing), read 2026-12-02; the Feb 2026 note in `market_kb/research/event_news_driven.md` said a 2M cap) | 20 accounts × ~20 posts/day ≈ 12,000 reads ≈ **$60/month**; 50 accounts × ~30/day ≈ 45,000 ≈ **$225/month**. Capture must start live (see blocker 3), so there is no cheap historical backfill that counts |
| 5 | Alpaca (already in use) for volume and price filters; Finviz Elite only if the fundamentals filters are wanted | **$0** for the liquidity screen. Alpaca's free Basic plan is IEX-only; full-market (SIP) data is Algo Trader Plus at $99/month ([docs](https://docs.alpaca.markets/docs/about-market-data-api)), and this review did not check which plan the fleet is on. Finviz Elite is **$24.96–$39.50/month**, and its export has to go into a point-in-time log before it can be scored (blocker 5) |
| 6 | point-in-time fundamentals | FMP Starter ~$29/month per the Feb 2026 note (unverified today), and it must pass `probe_fmp_lookahead.py` first; §77 noted a survivorship-free licence at ~$630/yr |
| 7 | Alpaca paper account | $0 |

## What was adopted

Nothing. No registration, no K spent, no code, no config. `principles.md` is not edited: adding a "be contrarian" or "weigh emotion" line there would change the live judge and open a divergence (#15), which is a decision for the owner, not part of a review.

The parked candidates are in `knowledge/backtest_candidates.md`, §85. It has the same shape as §74: a section number with no registration and no K spent. That entry says what each test would cost and what would have to be true first.

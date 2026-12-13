# Running repete on the agent platform

This is the port pack for Oleg's agent platform: how to run **repete (Swing)**
as a job. The platform runs a **second copy, on paper only**. The live bot on
the Bizon (container `repete-agent-1`) keeps running as it does now and is not
part of this.

Files:

- `scripts/platform_job.py`: the entry command.
- `docs/platform-port/job-input.schema.json`: what a job looks like.
- `docs/platform-port/job-result.schema.json`: what comes back.
- `docs/platform-port/example-job.json`: a job you can run as is.
- `tests/test_platform_job.py`: the tests for all of the above.

## What the bot does

repete is a swing-trading bot for US stocks and ETFs. Once or twice a trading
day it reads daily price bars from Alpaca, runs a few fixed rule-based
strategies (moving-average crossover and an RSI-2 dip-buy are on today), and
asks a language model (Qwen 27B, the "judge") to approve, shrink or veto each
new entry. Hard risk rails in plain code run after the judge and always win.
Orders go to an Alpaca **paper** account (fake money). Every decision, with its
reasons, is written to an append-only ledger, and the bot measures itself
against simply holding SPY (the S&P 500), after trading costs.

## How to run it

```bash
docker build --build-arg GIT_SHA=$(git rev-parse HEAD) -t repete-platform-port .
```

The image is the one the live bot already uses; nothing in the Dockerfile
changed. Its default command is the live scheduler, so the platform must always
give the command below.

```bash
docker run --rm -i \
  -e ALPACA_API_KEY -e ALPACA_SECRET_KEY \
  -v /some/persistent/dir:/app/memory \
  repete-platform-port python scripts/platform_job.py < job.json > result.json
```

- The job comes from a file (`platform_job.py job.json`) or stdin (`-` or
  nothing). The result goes to `--out result.json` or stdout. Logs go to
  stderr, so stdout holds only the result.
- `--dry-run` (or `"dry_run": true` in the job) places no orders and keeps no
  state (see Safety below). Use it first.
- Exit codes: **0** the cycle ran (read `cycle_completed` to see if it reached
  the end), **1** the cycle crashed, **2** a bad job or missing keys, so nothing
  ran. A result JSON is written in every case.
- `/app/memory` must be writable by the container's user (uid 10001 by
  default, or the `HOST_UID` build argument).

## Schedule

Two jobs per US trading day, New York time:

| Time (ET) | Job | What it does |
|---|---|---|
| 09:35 Mon-Fri | `"cycle": "open"` | Acts on yesterday's completed bar. |
| 15:45 Mon-Fri | `"cycle": "close"` | The main cycle, on today's almost-final bar. |

On a weekend or a market holiday the cycle still runs, places nothing and
reports normally. A cycle takes about 20 seconds with the market closed and
about 70 seconds on a trading day (live bot, 4 Dec: 66.5 s). A 10-minute
timeout is generous.

The live bot runs 15 other scheduled jobs that are **not** part of this port:
the hourly news refresh, the hourly position marks, X posts (plan and review),
the midday scan, catch-up, watchdog, weekly learning, decay check, flatten
retry, the swing scan, backups, the restore drill, log rotation and the
weekend publish. The cycle refreshes the news itself when it has none for the
day, so it runs fine without them.

## Inputs

- **The job** (`job-input.schema.json`): `schema_version` (1), `job_id`,
  optional `cycle` (`close` or `open`, default `close`) and optional `dry_run`.
  Unknown keys are refused.
- **Market data:** daily bars, the account, positions and open orders from
  Alpaca; market news from Alpaca's news API and public RSS feeds (headlines
  only); a second SPY price from Yahoo Finance to cross-check Alpaca.
- **Files in the image:** `config.yaml` (every parameter and risk rail, public
  on purpose), `knowledge/` (the judge's principles and calibration).
- **State kept between runs:** everything in `/app/memory`: the ledger
  (`ledger.jsonl`), the judge's track record, lessons, the news memory, the
  daily trade count, the equity peak and, when the kill switch has fired,
  `HALT` (see Safety). Mount it on a volume that lives as
  long as the copy does. A new copy starts with it **empty**. The live bot's
  grew to about 50 MB in four and a half months.

## Outputs

- **Paper orders** on the copy's own Alpaca paper account, listed in the
  result's `orders_placed`.
- **`dashboard_data.json`** (and `dashboard.html`), the page the console reads,
  written to `/app/dashboard_data.json` inside the container. Its path is in
  the result's `dashboard_data_path`. It is not on the `/app/memory` volume, so
  copy it out after the job if the platform wants to keep it.
- **The S&P comparison** (RW-110): the `benchmark` region in
  `dashboard_data.json`, and the same numbers in the result's `benchmark`:
  `bot_return_pct`, `spy_return_pct`, `excess_pct`, `max_drawdown_pct`,
  `since`, `until`, after costs. It is `null` until the copy has some history.
  (Run on a copy of the live bot's state on 6 Dec: bot +0.03%, SPY -1.80%,
  difference +1.83 points, since 17 Jul.)
- **The result JSON** (`job-result.schema.json`): status, every decision this
  cycle made (symbol, action, the judge's verdict, which rail refused it),
  orders placed, orders refused in a dry run, ledger events (`cycle_complete`,
  `preflight_failure`, ...), the benchmark, timing, peak memory and `halted`.

## Every host it calls

The bot only calls out. Nothing calls in. It listens on no port.

Seen in a container dry run on 6 Dec 2026 (every DNS lookup was logged):

| Host | Why |
|---|---|
| `paper-api.alpaca.markets` | Account, positions, orders (paper). |
| `data.alpaca.markets` | Daily bars and news. |
| `vllm-qwen38` (today) or the LiteLLM address | The judge and the news summary. |
| `feeds.content.dowjones.io` | WSJ / MarketWatch RSS headlines. |
| `www.cnbc.com` | CNBC RSS headlines. |
| `feeds.bloomberg.com`, `www.bloomberg.com` | Bloomberg RSS headlines. |
| `www.ft.com` | Financial Times RSS headlines. |
| `www.federalreserve.gov` | Federal Reserve press-release RSS. |

Not seen on that Sunday run, but called on trading days:

| Host | Why |
|---|---|
| `query1.finance.yahoo.com`, `query2.finance.yahoo.com`, `fc.yahoo.com` | Yahoo Finance (the `yfinance` library): the SPY cross-check, and earnings dates when a strategy that uses them is on. |

Only if you set them (leave them unset for the copy): `ntfy.sh` or another
alert webhook (`ALERT_WEBHOOK_URL`), `hc-ping.com` (`HEARTBEAT_PING_URL`). The
job never pushes the dashboard to GitHub; that is a separate live-bot job.

## Secrets and settings (names only)

The team shares the values in 1Password.

| Name | Needed? | What it is |
|---|---|---|
| `ALPACA_API_KEY` | **yes** | Key ID of the copy's **own** Alpaca paper account. |
| `ALPACA_SECRET_KEY` | **yes** | Its secret. Without both, the job stops with exit 2 and says so. |
| `REPETE_LLM_BASE_URL` | to use LiteLLM | Setting, not a secret: LiteLLM's OpenAI-style address ending in `/v1`. Unset = `config.yaml` (`http://vllm-qwen38:8000/v1`, reachable only on the `ollama-net` Docker network). |
| `REPETE_LLM_MODEL` | to use LiteLLM | Setting: LiteLLM's name for the Qwen 27B model. Unset = `qwen3.8-27b`. |
| `REPETE_LLM_API_KEY` | to use LiteLLM | LiteLLM key, sent as `Authorization: Bearer`. |
| `LIVE_TRADING_CONFIRMED` | no | The job always sets it to `NO` itself. |

**Use a separate paper account.** Do not give the copy the live bot's keys.
Two bots on one account each treat the other's positions as their own: in the
dry run with the live account's keys, the fresh copy "adopted" the live bot's
9 open positions in its first cycle.

Not used by the copy, leave unset: `ANTHROPIC_API_KEY`, `X_API_KEY`,
`X_API_SECRET`, `X_ACCESS_TOKEN`, `X_ACCESS_TOKEN_SECRET`, `FMP_API_KEY`,
`FRED_API_KEY`, `SEC_EDGAR_USER_AGENT`, `RESEND_API_KEY`,
`PUBLISHER_SESSION_SECRET`, `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`,
`ALERT_WEBHOOK_URL`, `HEARTBEAT_PING_URL`.

## Resources

- **CPU:** one core is plenty (one Python process).
- **Memory:** peak 123 MB on an empty state, 234 MB on a copy of the live
  bot's 4-month state (measured in the container, 6 Dec; the result reports
  `peak_rss_mb` on every run). Allow 512 MB.
- **GPU:** none in the bot. The model runs on the model server.
- **Disk:** the image is about 550 MB; `/app/memory` about 50 MB after four
  and a half months.
- **Model calls (through LiteLLM if set):** the judge is called once for each
  new entry that passes the rules (0 to a few per cycle; prompts around 11 KB,
  replies a few hundred tokens with thinking turned off). The news summary is
  one call when the day's news has not been summarised yet. If the model does
  not answer, new entries are refused and exits still run. Cost: $0, the model
  is self-hosted.

## Safety

- **Paper only.** Live trading needs `mode: live` in `config.yaml` **and**
  `LIVE_TRADING_CONFIRMED=YES`. The job forces the second to `NO`, so the copy
  cannot trade real money even if someone edits the config.
- **Dry run** (`--dry-run`): the job copies `config.yaml`, `memory/` and
  `knowledge/` to a temporary folder, runs there and deletes it, so nothing is
  written back. Every order is refused: the bot's order functions, and every
  call on Alpaca's trading client except reads (`get_*`). A refused order shows
  up in `orders_blocked` and the cycle carries on. Reads (account, positions,
  bars) still go to Alpaca, so a dry run needs the keys too.
- The risk rails and the daily-loss kill switch work exactly as in the live
  bot. To stop the copy, stop sending it jobs.
- **The kill switch survives between jobs.** The bot writes its `HALT` file in
  the working directory (`/app/HALT`), which a run-once container loses. So the
  job puts `memory/HALT` back before each cycle and copies any halt into
  `memory/HALT` after it, also after a crash. The result's `halted` says if a
  halt is on. The job never deletes a halt. **To clear a halt, a person deletes
  `memory/HALT` on the volume** (and `/app/HALT` too, if the platform ever
  reuses a container). A dry run reads a kept halt but writes nothing back.

## On the agent platform (Oleg's job contract)

`scripts/platform_entry.py` runs the same cycle under the platform's own job
contract (Reformatic-ai/reformatic-platform, `packages/protocol`). The files
for the platform are in `platform/`:

| File | What it is | Checked against |
| --- | --- | --- |
| `scripts/platform_entry.py` | Reads `/job/job.json`, runs one cycle, writes `/job/out/result.json` | `JobSpec`, `JobResult`, exit codes |
| `platform/manifest.json` | Agent `swing-paper`, modes `dry-run` (default) and `paper-cycle` | `AgentManifest` (format 1) |
| `platform/schedules.json` | Two runs each trading day, 09:35 and 15:45 New York, **off** | `ScheduleConfig` as in draft PR #58 (RP-88), which adds `tenant` and `mode` |
| `platform/egress-hosts.json` | Hosts the copy may call, and hosts it must not | A test: every news feed in `config.yaml` is on the list |

All four were checked with the platform's real Zod schemas (copied from
its `main` and the RP-88 branch, compiled locally). Nothing went into
Oleg's repository.

How the adapter works:

- `dry-run` is the default. It places no orders and keeps no state. It may be
  retried (2 attempts).
- `paper-cycle` places paper orders and keeps its ledger and its kill switch in
  the state folder (`/state`, override `REPETE_STATE_DIR`). It runs **once**:
  the manifest gives it 1 attempt, and the adapter refuses attempt 2 or more
  with `order_job_not_retried`.
- The root file system is read-only, so the cycle runs in a working folder
  under `/tmp` (override `REPETE_WORK_ROOT`), which is deleted after the job.
  `memory/` there is a link to the state folder.
- The model is the platform's gateway (`http://llm-egress:8080/v1`), with the
  job's tier as the model name and no key.
- The adapter stops itself 10 s before `timeoutSeconds` (exit 124). The halt
  is kept also then.
- The dashboard data comes back as the artifact `dashboard_data.json`.
- Exit codes: 0 result written, 2 bad job, 3 a precondition is missing (broker
  keys, state folder), 124 deadline.

### Open questions for Oleg

The platform today cannot run `paper-cycle`. These are the gaps:

1. **Secrets.** The worker passes no environment to a job. The copy needs its
   own `ALPACA_API_KEY` and `ALPACA_SECRET_KEY` (paper). This needs the
   trusted job class.
2. **The model gateway refuses one field.** llm-egress takes a strict body and
   refuses `chat_template_kwargs`. The judge sends it to turn the model's
   hidden reasoning off: without it, a judge call took 47 s, more than its
   30 s limit, and every entry would be refused. Fix: allow the field, or make
   the tier's LiteLLM model turn reasoning off. A test pins this gap.
3. **Network.** A job reaches only llm-egress. The copy needs the hosts in
   `platform/egress-hosts.json` (Alpaca paper and data, news feeds, Yahoo).
4. **State.** A job has no lasting volume. `paper-cycle` needs one at `/state`.
5. **Level.** `paper-cycle` places orders itself, on a paper account. The
   platform's rule is that only the applier writes, after approval (L4). The
   manifest says L1 for now. Oleg decides if a paper broker write is allowed in
   a trusted job, or if orders must go through the applier.
6. **Language.** Agents are TypeScript on the agent SDK (decision 0008). This
   is a Python image. RW-119 asks for an exception.
7. **Tenant.** The schedules use the tenant slug `reformatic` as a
   placeholder. Oleg gives the real one.
8. **Budget.** The manifest asks for 200,000 tokens and 40 requests per job.
   That is from the config, not measured on the platform.

### Draft message to Oleg (NOT sent; Connor sends it, or says to)

> Oleg, the Swing bot's port pack is ready for you to look at: draft PRs #174
> and the one stacked on it in repete-bot. It has a manifest, two schedules
> (off), a host list and an entry point for your job contract, all checked with
> your Zod schemas. It runs as a dry run today. For paper orders it needs the
> trusted job class: broker secrets, a host list, a state volume, and
> `chat_template_kwargs` through llm-egress. The open questions are in
> docs/platform-port.md. Nothing is in your repo; I wait for your yes on where
> it goes.

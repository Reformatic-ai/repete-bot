"""One repete cycle as a job for the agent platform (docs/platform-port.md).

    python scripts/platform_job.py [JOB.json | -] [--out RESULT.json | -] [--dry-run]

Reads a job (docs/platform-port/job-input.schema.json) from a file or stdin,
runs ONE paper cycle and writes a result (job-result.schema.json) to --out or
stdout. Logs go to stderr and logs/agent.log, so stdout carries only the result.

Exit codes: 0 the cycle ran (see `cycle_completed`), 1 the cycle raised,
2 a bad job or missing broker keys (nothing ran). A result is written every time.

--dry-run (or "dry_run": true) works on a throwaway copy of the state and
refuses every order: Broker's order methods and every non-read call on the
Alpaca trading client record the attempt and raise, which the cycle already
treats as a refused order. Reads (account, positions, bars) still hit Alpaca.
"""
import argparse
import contextlib
import json
import os
import re
import resource
import shutil
import sys
import tempfile
import time
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCHEMA_VERSION = 1
SECRETS = ("ALPACA_API_KEY", "ALPACA_SECRET_KEY")
CYCLES = {"close": False, "open": True}  # cycle -> completed_bars_only (main.run_cycle)
JOB_KEYS = {"schema_version", "job_id", "cycle", "dry_run"}
# Every Broker method that writes to the account. The trading-client wrapper
# below is the backstop for any write a future method adds.
WRITE_METHODS = ("market_order", "bracket_market_order", "cancel_open_orders",
                 "replace_stop", "flatten_all")
# What a cycle reads or writes relative to its working directory.
STATE = ("config.yaml", "memory", "knowledge", "HALT")
# The kill switch writes HALT into the working directory (risk.HALT_FILE, on
# purpose: see risk.check_halt). On the platform only memory/ outlives a run, so
# a run-once container would lose a halt and the next job would trade again. The
# job keeps a copy here between runs. Clearing the halt = deleting this file.
KEPT_HALT = os.path.join("memory", "HALT")


class DryRunBlocked(RuntimeError):
    pass


def check_job(job) -> list[str]:
    """The job schema's rules, by hand: the image ships without jsonschema."""
    if not isinstance(job, dict):
        return ["the job must be a JSON object"]
    errs = []
    if set(job) - JOB_KEYS:
        errs.append(f"unknown keys: {sorted(set(job) - JOB_KEYS)}")
    if type(job.get("schema_version")) is not int or job["schema_version"] != SCHEMA_VERSION:
        errs.append(f"schema_version must be {SCHEMA_VERSION}")
    jid = job.get("job_id")
    if not isinstance(jid, str) or not 1 <= len(jid) <= 200:
        errs.append("job_id must be a string of 1 to 200 characters")
    if job.get("cycle", "close") not in CYCLES:
        errs.append(f"cycle must be one of {sorted(CYCLES)}")
    if not isinstance(job.get("dry_run", False), bool):
        errs.append("dry_run must be true or false")
    return errs


def _jsonable(x):
    return json.loads(json.dumps(x, default=str))


def _refuse(blocked: list, name: str, args, kwargs):
    blocked.append({"call": name, "args": _jsonable(list(args)), "kwargs": _jsonable(kwargs)})
    raise DryRunBlocked(f"dry run: {name} refused, no order sent")


def _refusing_method(name: str, blocked: list):
    def method(self, *args, **kwargs):
        _refuse(blocked, name, args, kwargs)
    return method


class _ReadOnlyTrading:
    """Lets only get_* through to the Alpaca trading client."""

    def __init__(self, inner, blocked):
        self._inner, self._blocked = inner, blocked

    def __getattr__(self, name):
        attr = getattr(self._inner, name)
        if name.startswith("get_") or not callable(attr):
            return attr
        return lambda *args, **kwargs: _refuse(self._blocked, name, args, kwargs)


def block_orders(cls, blocked: list):
    """Patch `cls` in place so no instance can send an order. Returns an undo."""
    saved = {n: cls.__dict__.get(n) for n in WRITE_METHODS + ("__init__",)}
    init = cls.__init__

    def __init__(self, *a, **k):
        init(self, *a, **k)
        if hasattr(self, "trading"):
            self.trading = _ReadOnlyTrading(self.trading, blocked)

    cls.__init__ = __init__
    for n in WRITE_METHODS:
        setattr(cls, n, _refusing_method(n, blocked))

    def undo():
        for n, v in saved.items():
            if v is not None:
                setattr(cls, n, v)
            elif n in cls.__dict__:
                delattr(cls, n)
    return undo


def benchmark(html: str):
    """The numbers on the benchmark region's root (the console reads the same)."""
    m = re.match(r'<div class="benchmark"([^>]*)>', html or "")
    if not m:
        return None
    a = dict(re.findall(r'data-([a-z-]+)="([^"]*)"', m.group(1)))
    nums = ("bot-return-pct", "spy-return-pct", "excess-pct", "max-drawdown-pct")
    return {**{k.replace("-", "_"): float(a[k]) for k in nums},
            **{k: a.get(k) for k in ("since", "until", "basis", "currency")}}


def collect(res: dict, records: list[dict], since: str) -> None:
    """This run's ledger records into the result."""
    for r in records:
        if (r.get("ts") or "") < since:
            continue
        if r.get("type") == "event":
            res["events"].append({"ts": r["ts"], "event": r.get("event"),
                                  "detail": str(r.get("detail") or "")[:300]})
        elif r.get("type") == "decision":
            res["decisions"].append({
                "ts": r["ts"], "symbol": r.get("symbol"), "action": r.get("action"),
                "strategy": r.get("strategy"), "executed": bool(r.get("executed")),
                "verdict": (r.get("llm_review") or {}).get("verdict"),
                "rail": r.get("rail"), "qty": r.get("qty"),
                "detail": str(r.get("detail") or "")[:300]})
            order = r.get("order")
            # An adopted record books a position already at the broker; no order was sent.
            if r.get("executed") and order and not order.get("adopted"):
                res["orders_placed"].append({
                    "symbol": r.get("symbol"), "action": r.get("action"),
                    "qty": r.get("qty"), "order_id": order.get("id"),
                    "status": order.get("status")})
    res["cycle_completed"] = any(e["event"] == "cycle_complete" for e in res["events"])


def restore_halt(halt_file: str = "HALT") -> None:
    """Put the kept halt back before the cycle. Never deletes a halt: if one is
    already in place it stays, because a halt that is there is the safe side."""
    if os.path.exists(KEPT_HALT) and not os.path.exists(halt_file):
        shutil.copy2(KEPT_HALT, halt_file)


def keep_halt(halt_file: str = "HALT") -> None:
    """After the cycle, copy any halt (with its flatten marks) into memory/.
    Never deletes the kept copy: only a person clears a halt."""
    if os.path.exists(halt_file):
        tmp = KEPT_HALT + ".tmp"
        shutil.copy2(halt_file, tmp)
        os.replace(tmp, KEPT_HALT)


def run(job: dict, res: dict) -> int:
    # A port is paper, always: live needs this AND config `mode: live` (src/broker.py).
    os.environ["LIVE_TRADING_CONFIRMED"] = "NO"
    sys.path.insert(0, os.path.join(ROOT, "src"))
    import yaml

    import broker
    import dashboard
    import main
    import risk
    from ledger import Ledger

    home, tmp, undo, code = os.getcwd(), None, None, 1
    try:
        if res["dry_run"]:
            tmp = tempfile.mkdtemp(prefix="repete-dry-")
            for name in STATE:
                if os.path.isdir(name):
                    shutil.copytree(name, os.path.join(tmp, name))
                elif os.path.exists(name):
                    shutil.copy2(name, tmp)
            os.chdir(tmp)
            undo = block_orders(broker.Broker, res["orders_blocked"])
        # Before the cycle, so a halt from an earlier run stops this one.
        restore_halt(risk.HALT_FILE)
        main.configure_logging()
        since = datetime.now(timezone.utc).isoformat()
        with contextlib.redirect_stdout(sys.stderr):
            main.run_cycle(completed_bars_only=CYCLES[job.get("cycle", "close")])
            # The mark-book job's refresh, so dashboard_data.json and its benchmark
            # region are fresh even when the cycle stopped early.
            page = dashboard.render()
        data_path = os.path.abspath(os.path.join(os.path.dirname(page), dashboard.DATA_PATH))
        with open("config.yaml") as f:
            cfg = yaml.safe_load(f)
        collect(res, Ledger(cfg["memory"]["ledger_path"]).all_records(), since)
        with open(data_path) as f:
            res["benchmark"] = benchmark(json.load(f)["regions"].get("benchmark"))
        if not res["dry_run"]:
            res["dashboard_data_path"] = data_path
        res["status"] = "ok"
        code = 0
    except (Exception, SystemExit) as e:  # SystemExit: broker.py's own key check
        res["error"] = f"cycle failed: {type(e).__name__}: {e}"[:500]
    finally:
        # Also after a crash: a kill switch that fired before the crash must hold.
        if not res["dry_run"]:
            try:
                keep_halt(risk.HALT_FILE)
            except OSError as e:
                res["status"], code = "error", 1
                res["error"] = ((res["error"] or "") +
                                f" Could not keep the HALT file in memory/: {e}").strip()[:500]
        res["halted"] = os.path.exists(risk.HALT_FILE)
        if undo:
            undo()
        os.chdir(home)
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
    return code


def new_result(job: dict | None, force_dry_run: bool, started: datetime) -> dict:
    """An empty result for `job` (None: a job that failed its check).
    scripts/platform_entry.py builds its result the same way."""
    return {
        "schema_version": SCHEMA_VERSION,
        "job_id": job.get("job_id") if job else None,
        "bot": "repete", "status": "error", "error": None, "mode": "paper",
        "dry_run": bool(force_dry_run or (job and job.get("dry_run", False))),
        "cycle": job.get("cycle", "close") if job else None,
        "started_at": started.isoformat(), "finished_at": None, "duration_s": None,
        "git_sha": os.environ.get("REPETE_GIT_SHA") or None,
        "cycle_completed": False, "decisions": [], "orders_placed": [],
        "orders_blocked": [], "events": [], "benchmark": None,
        "dashboard_data_path": None, "peak_rss_mb": None, "halted": None,
    }


def finish(res: dict, t0: float) -> None:
    """Stamp the end time, duration and peak memory on a result."""
    res["finished_at"] = datetime.now(timezone.utc).isoformat()
    res["duration_s"] = round(time.monotonic() - t0, 1)
    res["peak_rss_mb"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)  # KB on Linux


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Run one repete paper cycle as a platform job.")
    ap.add_argument("job", nargs="?", default="-", help="job JSON file, or - for stdin")
    ap.add_argument("--out", default="-", help="result JSON file, or - for stdout")
    ap.add_argument("--dry-run", action="store_true", help="place no orders, keep no state")
    args = ap.parse_args(argv)

    started, t0 = datetime.now(timezone.utc), time.monotonic()
    try:
        if args.job == "-":
            job = json.load(sys.stdin)
        else:
            with open(args.job) as f:
                job = json.load(f)
        errs = check_job(job)
    except (OSError, ValueError) as e:
        job, errs = {}, [f"cannot read the job: {e}"]
    ok_job = isinstance(job, dict) and not errs
    res = new_result(job if ok_job else None, args.dry_run, started)
    missing = [n for n in SECRETS if not os.environ.get(n)]
    if errs:
        code, res["error"] = 2, "bad job: " + "; ".join(errs)
    elif missing:
        code, res["error"] = 2, (f"missing secrets: {', '.join(missing)}. Give the job "
                                 f"the Alpaca PAPER account's key pair as environment variables.")
    else:
        code = run(job, res)
    finish(res, t0)
    out = json.dumps(res, indent=2) + "\n"
    if args.out == "-":
        sys.stdout.write(out)
    else:
        with open(args.out + ".tmp", "w") as f:
            f.write(out)
        os.replace(args.out + ".tmp", args.out)
    if res["error"]:
        print(f"platform_job: {res['error']}", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())

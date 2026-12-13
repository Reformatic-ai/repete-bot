"""repete (Swing) under the agent platform's job contract (docs/platform-port.md,
"On the agent platform").

    python scripts/platform_entry.py

The platform's worker (Reformatic-ai/reformatic-platform) mounts the job at
/job/job.json, read-only, and collects /job/out/result.json
(packages/protocol/src/job-contract.ts there). This file reads that job, runs
ONE cycle through scripts/platform_job.py and writes the result in the
platform's shape. The bot itself does not change.

Modes (platform/manifest.json):
  dry-run      the default. Places no orders and keeps no state.
  paper-cycle  places PAPER orders on the copy's own Alpaca paper account and
               keeps its state in the state folder. Never retried.

Exit codes (the platform's):
  0    result.json is written: "succeeded", or "failed" with a code
  2    a bad job: the same job can never succeed
  3    a precondition is missing: the broker keys, or the state folder
  124  the job's own deadline passed

Paths, all with a default for the platform and an override for tests:
  REPETE_JOB_SPEC   /job/job.json
  REPETE_JOB_OUT    /job/out
  REPETE_STATE_DIR  /state            the copy's lasting state (paper-cycle needs it)
  REPETE_WORK_ROOT  the temp folder   a writable place for one run's working folder
  REPETE_EGRESS_URL http://llm-egress:8080/v1   the platform's model gateway
  REPETE_APP_DIR    the repo root     where config.yaml and knowledge/ are read from
"""
import importlib.util
import json
import os
import re
import shutil
import signal
import sys
import tempfile
import time
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

AGENT = "swing-paper"
MODES = {"dry-run": True, "paper-cycle": False}  # mode -> dry run
DEFAULT_MODE = "dry-run"
TIERS = ("local-code", "local-fast", "local-embed")  # protocol/src/configuration.ts
CONTRACT_VERSION = 1
MAX_TIMEOUT_SECONDS = 3600
MAX_ATTEMPTS = 10
MAX_RESULT_BYTES = 1024 * 1024
MAX_ARTIFACT_BYTES = 5 * 1024 * 1024
SPEC_KEYS = {"version", "jobId", "attempt", "agent", "mode", "tenantId", "tier",
             "input", "timeoutSeconds"}
REQUIRED_KEYS = SPEC_KEYS - {"mode", "tenantId"}
INPUT_KEYS = {"cycle"}
CYCLES = ("close", "open")
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
SLUG = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
# Seconds kept back from the job's timeout, so this process stops itself (exit
# 124, after the halt is kept) before the worker kills it.
DEADLINE_MARGIN = 10

EXIT_OK, EXIT_BAD_INPUT, EXIT_PRECONDITION, EXIT_TIMEOUT = 0, 2, 3, 124


class JobDeadline(BaseException):
    """BaseException on purpose: platform_job.run catches Exception and SystemExit
    to report a crashed cycle, and a deadline must get past that to exit 124. Its
    `finally` still runs, so a halt is still kept."""


def _load_platform_job():
    spec = importlib.util.spec_from_file_location(
        "platform_job", os.path.join(ROOT, "scripts", "platform_job.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def check_spec(spec) -> list[str]:
    """job.json's rules (JobSpec, strict), by hand: the image ships without
    jsonschema. Unknown keys are refused, as the platform's own SDK does."""
    if not isinstance(spec, dict):
        return ["job.json must be a JSON object"]
    errs = []
    if set(spec) - SPEC_KEYS:
        errs.append(f"unknown keys: {sorted(set(spec) - SPEC_KEYS)}")
    if REQUIRED_KEYS - set(spec):
        errs.append(f"missing keys: {sorted(REQUIRED_KEYS - set(spec))}")
    if type(spec.get("version")) is not int or spec.get("version") != CONTRACT_VERSION:
        errs.append(f"version must be {CONTRACT_VERSION}")
    if not (isinstance(spec.get("jobId"), str) and UUID.match(spec["jobId"])):
        errs.append("jobId must be a UUID")
    a = spec.get("attempt")
    if type(a) is not int or not 1 <= a <= MAX_ATTEMPTS:
        errs.append(f"attempt must be a whole number from 1 to {MAX_ATTEMPTS}")
    if spec.get("agent") != AGENT:
        errs.append(f"agent must be {AGENT}")
    if "mode" in spec and spec["mode"] not in MODES:
        errs.append(f"mode must be one of {sorted(MODES)}")
    if "tenantId" in spec and not (isinstance(spec["tenantId"], str)
                                   and UUID.match(spec["tenantId"])):
        errs.append("tenantId must be a UUID")
    if spec.get("tier") not in TIERS:
        errs.append(f"tier must be one of {list(TIERS)}")
    t = spec.get("timeoutSeconds")
    if type(t) is not int or not 1 <= t <= MAX_TIMEOUT_SECONDS:
        errs.append(f"timeoutSeconds must be a whole number from 1 to {MAX_TIMEOUT_SECONDS}")
    inp = spec.get("input")
    if not isinstance(inp, dict):
        errs.append("input must be a JSON object")
    else:
        if set(inp) - INPUT_KEYS:
            errs.append(f"unknown input keys: {sorted(set(inp) - INPUT_KEYS)}")
        if inp.get("cycle", "close") not in CYCLES:
            errs.append(f"input.cycle must be one of {list(CYCLES)}")
    return errs


def pack_job(spec: dict) -> dict:
    """The port pack's own job (docs/platform-port/job-input.schema.json)."""
    return {"schema_version": 1, "job_id": spec["jobId"],
            "cycle": spec["input"].get("cycle", "close"),
            "dry_run": MODES[spec.get("mode", DEFAULT_MODE)]}


def prepare_workdir(app_dir: str, work_root: str | None, state_dir: str | None,
                    dry_run: bool) -> str:
    """One run's working folder: the image's root file system is read-only on the
    platform, and the cycle writes beside config.yaml (logs/, the dashboard, HALT).

    memory/ is the state folder itself (a link), so the paper cycle writes its
    ledger and its kept halt there. A dry run never writes it: platform_job.run
    copies memory/ and knowledge/ into its own throwaway folder first. That is
    also why knowledge/ is only linked for a dry run (one copy, not two, in a
    small /tmp)."""
    work = tempfile.mkdtemp(prefix="repete-job-", dir=work_root)
    shutil.copy2(os.path.join(app_dir, "config.yaml"), work)
    knowledge = os.path.join(app_dir, "knowledge")
    if dry_run:
        os.symlink(knowledge, os.path.join(work, "knowledge"))
    else:
        shutil.copytree(knowledge, os.path.join(work, "knowledge"))
    if state_dir:
        os.symlink(state_dir, os.path.join(work, "memory"))
    else:
        os.mkdir(os.path.join(work, "memory"))
    return work


def fit(output: dict) -> dict:
    """Keep the result under the platform's 1 MiB. A normal cycle is a few KB;
    only a very busy cycle comes near, and then the longest lists are cut."""
    for key in ("decisions", "events", "orders_blocked"):
        if len(json.dumps(output).encode()) <= MAX_RESULT_BYTES - 64 * 1024:
            break
        output[key] = output[key][:50]
    return output


def write_result(out_dir: str, result: dict) -> None:
    path = os.path.join(out_dir, "result.json")
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(result, f)
    os.replace(tmp, path)


def say(msg: str) -> None:
    print(f"platform_entry: {msg}", file=sys.stderr)


def main() -> int:
    t0 = time.monotonic()
    started = datetime.now(timezone.utc)
    spec_path = os.environ.get("REPETE_JOB_SPEC", "/job/job.json")
    out_dir = os.environ.get("REPETE_JOB_OUT", "/job/out")
    state_dir = os.environ.get("REPETE_STATE_DIR", "/state")
    work_root = os.environ.get("REPETE_WORK_ROOT") or None
    app_dir = os.environ.get("REPETE_APP_DIR") or ROOT

    try:
        with open(spec_path, encoding="utf-8") as f:
            spec = json.load(f)
    except (OSError, ValueError) as e:
        say(f"cannot read the job: {e}")
        return EXIT_BAD_INPUT
    errs = check_spec(spec)
    if errs:
        say("bad job: " + "; ".join(errs))
        return EXIT_BAD_INPUT
    mode = spec.get("mode", DEFAULT_MODE)
    dry_run = MODES[mode]

    # An order job is never retried: a second attempt could place the orders twice.
    # The manifest gives paper-cycle one attempt; this is the backstop.
    if not dry_run and spec["attempt"] > 1:
        write_result(out_dir, {"version": 1, "status": "failed", "error": {
            "code": "order_job_not_retried",
            "message": f"paper-cycle runs once; this is attempt {spec['attempt']}. "
                       "Check the copy's paper account before sending a new job."}})
        return EXIT_OK

    missing = [n for n in ("ALPACA_API_KEY", "ALPACA_SECRET_KEY") if not os.environ.get(n)]
    if missing:
        say(f"missing secrets: {', '.join(missing)}. The copy needs its OWN Alpaca "
            "paper account's key pair.")
        return EXIT_PRECONDITION
    if not os.path.isdir(state_dir):
        if not dry_run:
            say(f"no state folder at {state_dir}: paper-cycle keeps its ledger and its "
                "kill switch there, so it does not run without one.")
            return EXIT_PRECONDITION
        state_dir = None  # a dry run starts from empty state
    elif not dry_run and not os.access(state_dir, os.W_OK):
        say(f"the state folder {state_dir} is not writable.")
        return EXIT_PRECONDITION

    # The model: the platform's gateway, the job's own tier, no key (the gateway adds it).
    os.environ["REPETE_LLM_BASE_URL"] = os.environ.get(
        "REPETE_EGRESS_URL", "http://llm-egress:8080/v1")
    os.environ["REPETE_LLM_MODEL"] = spec["tier"]
    os.environ.pop("REPETE_LLM_API_KEY", None)

    platform_job = _load_platform_job()
    job = pack_job(spec)
    res = platform_job.new_result(job, dry_run, started)
    home, work = os.getcwd(), None

    def deadline(signum, frame):
        raise JobDeadline()

    signal.signal(signal.SIGALRM, deadline)
    signal.alarm(max(1, spec["timeoutSeconds"] - DEADLINE_MARGIN))
    try:
        work = prepare_workdir(app_dir, work_root, state_dir, dry_run)
        os.chdir(work)
        code = platform_job.run(job, res)
        signal.alarm(0)
        platform_job.finish(res, t0)
        artifacts = []
        data = res.get("dashboard_data_path")
        if data and os.path.isfile(data) and os.path.getsize(data) <= MAX_ARTIFACT_BYTES:
            shutil.copy2(data, os.path.join(out_dir, "dashboard_data.json"))
            artifacts.append({"path": "dashboard_data.json", "mediaType": "application/json"})
        # The working folder goes away; the page's data travels as an artifact.
        res["dashboard_data_path"] = None
        if code == 0:
            result = {"version": 1, "status": "succeeded", "output": fit(res)}
        else:
            result = {"version": 1, "status": "failed", "error": {
                "code": "cycle_failed",
                "message": (res.get("error") or "the cycle failed")[:2000]}}
        if artifacts:
            result["artifacts"] = artifacts
        write_result(out_dir, result)
        if res.get("error"):
            say(res["error"])
        return EXIT_OK
    except JobDeadline:
        say(f"the job's deadline ({spec['timeoutSeconds']} s) passed during the cycle")
        return EXIT_TIMEOUT
    finally:
        signal.alarm(0)
        os.chdir(home)
        if work:
            # rmtree unlinks the memory/ link; it never goes into the state folder.
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())

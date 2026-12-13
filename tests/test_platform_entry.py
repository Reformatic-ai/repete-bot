"""scripts/platform_entry.py: repete under the agent platform's job contract
(docs/platform-port.md, "On the agent platform"; Jira RW-115).

The platform's worker gives the job /job/job.json, a read-only root file
system, no network but its model gateway and no environment. These tests run
the adapter the same way, offline: a job file, an out folder, a state folder
and a working root in tmp, the shared fake broker, and the platform's rules on
result.json checked by hand (_check_contract_result).
"""
import importlib.util
import json
import os
import re
import time

import jsonschema
import pytest
import yaml

import broker
import main
import review
from conftest import make_bars
from fakes.broker import ConformantBroker

ROOT = os.path.join(os.path.dirname(__file__), "..")


def _load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, "scripts", f"{name}.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


platform_entry = _load("platform_entry")
platform_job = _load("platform_job")

with open(os.path.join(ROOT, "docs", "platform-port", "job-result.schema.json")) as f:
    PACK_RESULT = json.load(f)
with open(os.path.join(ROOT, "platform", "manifest.json")) as f:
    MANIFEST = json.load(f)

BUY_CLOSES = [10] * 6 + [9, 9, 9, 20]  # SMA3 crosses above SMA5 on the last bar: one buy
JOB_ID = "6f1c2a7e-3b4d-4c5e-8f60-718293a4b5c6"
FREEZE = "2026-12-13 test halt\nmode: freeze\n"
CODE = re.compile(r"^[a-z0-9_.-]{1,64}$")


def _check_contract_result(result: dict) -> None:
    """result.json as the platform's JobResult (strict) wants it
    (reformatic-platform packages/protocol/src/job-contract.ts)."""
    assert len(json.dumps(result).encode()) <= platform_entry.MAX_RESULT_BYTES
    assert result["version"] == 1
    if result["status"] == "succeeded":
        assert set(result) <= {"version", "status", "output", "preview", "artifacts"}
        assert isinstance(result["output"], dict)
    else:
        assert result["status"] == "failed"
        assert set(result) <= {"version", "status", "error", "artifacts"}
        assert set(result["error"]) == {"code", "message"}
        assert CODE.match(result["error"]["code"])
        assert 1 <= len(result["error"]["message"]) <= 2000
    for a in result.get("artifacts", []):
        assert set(a) == {"path", "mediaType"}


def _spec(**over):
    spec = {"version": 1, "jobId": JOB_ID, "attempt": 1, "agent": "swing-paper",
            "tier": "local-fast", "input": {"cycle": "close"}, "timeoutSeconds": 600}
    spec.update(over)
    return {k: v for k, v in spec.items() if v is not None}


@pytest.fixture
def platform(tmp_path, monkeypatch, cfg):
    """A worker's view: job.json, out/, state/, a work root, and the app folder
    (config.yaml, knowledge/) the image would carry. The cycle WILL try to buy."""
    app, out, state, work = (tmp_path / n for n in ("app", "out", "state", "work"))
    for d in (app, app / "knowledge", out, state, work):
        d.mkdir()
    cfg["risk"]["brackets"]["atr_period"] = 3  # fixture bars are short

    def relative(x):  # state paths as config.yaml has them: memory/...
        if isinstance(x, dict):
            return {k: relative(v) for k, v in x.items()}
        if isinstance(x, str) and x.startswith(str(tmp_path)):
            return "memory" + x[len(str(tmp_path)):]
        return x
    cfg.update(relative(cfg))
    cfg["publish"]["out_dir"] = "."  # as in config.yaml: the page lands in the work folder
    (app / "config.yaml").write_text(yaml.safe_dump(cfg))

    monkeypatch.chdir(tmp_path)
    for k, v in {"REPETE_JOB_SPEC": tmp_path / "job.json", "REPETE_JOB_OUT": out,
                 "REPETE_STATE_DIR": state, "REPETE_WORK_ROOT": work, "REPETE_APP_DIR": app,
                 # Set here so monkeypatch puts them back after the adapter changes them.
                 "REPETE_LLM_BASE_URL": "http://unused/v1", "REPETE_LLM_MODEL": "unused",
                 "REPETE_LLM_API_KEY": "test-not-for-the-gateway"}.items():
        monkeypatch.setenv(k, str(v))
    monkeypatch.delenv("REPETE_EGRESS_URL", raising=False)
    monkeypatch.setattr(main, "configure_logging", lambda: None)  # keep pytest's handlers
    monkeypatch.setattr(review, "spy_benchmark_bars", lambda cfg, days: [])
    monkeypatch.setattr(platform_entry, "_load_platform_job", lambda: platform_job)

    class FakeBroker(ConformantBroker):
        instances = []

        def __init__(self, cfg):
            super().__init__(make_bars(BUY_CLOSES))
            FakeBroker.instances.append(self)

    monkeypatch.setattr(broker, "Broker", FakeBroker)
    monkeypatch.setattr(main, "Broker", FakeBroker)

    class Run:
        broker = FakeBroker

        def __init__(self):
            self.out, self.state, self.work = out, state, work

        def __call__(self, spec=None, raw=None):
            (tmp_path / "job.json").write_text(raw if raw is not None else json.dumps(spec or _spec()))
            code = platform_entry.main()
            path = out / "result.json"
            result = json.loads(path.read_text()) if path.exists() else None
            if result is not None:
                _check_contract_result(result)
            return code, result
    return Run()


# ---- job.json: the platform's JobSpec, checked strictly ----

def test_a_good_spec_passes():
    assert platform_entry.check_spec(_spec()) == []
    assert platform_entry.check_spec(_spec(mode="paper-cycle", tenantId=JOB_ID, input={})) == []


@pytest.mark.parametrize("over", [
    {"version": 2}, {"version": True}, {"jobId": "t-1"}, {"attempt": 0}, {"attempt": 11},
    {"agent": "hello"}, {"mode": "live"}, {"tenantId": "acme"}, {"tier": "gpt-4"},
    {"timeoutSeconds": 0}, {"timeoutSeconds": 3601}, {"input": []},
    {"input": {"cycle": "noon"}}, {"input": {"dry_run": False}}, {"extra": 1},
    {"jobId": None}, {"input": None},
])
def test_a_bad_spec_fails(over):
    assert platform_entry.check_spec(_spec(**over))


def test_a_bad_job_exits_2_and_runs_nothing(platform):
    code, result = platform(_spec(mode="live"))
    assert code == 2 and result is None
    assert platform.broker.instances == []
    code, result = platform(raw="{not json")
    assert code == 2 and result is None


# ---- preconditions: exit 3, nothing runs ----

def test_no_broker_keys_exits_3(platform, monkeypatch, capsys):
    monkeypatch.delenv("ALPACA_API_KEY")
    code, result = platform()
    assert code == 3 and result is None
    assert "ALPACA_API_KEY" in capsys.readouterr().err
    assert platform.broker.instances == []


def test_a_paper_cycle_without_a_state_folder_exits_3(platform, monkeypatch):
    monkeypatch.setenv("REPETE_STATE_DIR", str(platform.state / "missing"))
    code, result = platform(_spec(mode="paper-cycle"))
    assert code == 3 and result is None
    assert platform.broker.instances == []


def test_a_dry_run_without_a_state_folder_starts_empty(platform, monkeypatch):
    monkeypatch.setenv("REPETE_STATE_DIR", str(platform.state / "missing"))
    code, result = platform()
    assert code == 0 and result["status"] == "succeeded"


# ---- the default mode is the dry run: no order reaches the broker ----

def test_the_default_mode_places_no_orders_and_writes_no_state(platform):
    (platform.state / "keep.txt").write_text("x")
    code, result = platform()
    assert code == 0 and result["status"] == "succeeded"
    out = result["output"]
    assert out["dry_run"] is True and out["job_id"] == JOB_ID and out["cycle"] == "close"
    assert platform.broker.instances, "the cycle never built a broker"
    assert all(b.submitted == [] and b.bracket_calls == [] for b in platform.broker.instances), \
        "the dry run sent an order to the broker"
    assert out["orders_placed"] == [] and len(out["orders_blocked"]) == 1
    assert sorted(os.listdir(platform.state)) == ["keep.txt"]  # nothing written back
    assert "artifacts" not in result
    assert jsonschema.Draft202012Validator(PACK_RESULT).is_valid(out)


# ---- paper-cycle: the order goes to the (paper) broker and state is kept ----

def test_a_paper_cycle_places_the_order_and_keeps_state(platform):
    code, result = platform(_spec(mode="paper-cycle"))
    assert code == 0 and result["status"] == "succeeded"
    out = result["output"]
    assert out["dry_run"] is False and out["cycle_completed"] and out["mode"] == "paper"
    assert len(platform.broker.instances[0].submitted) == 1
    assert [(o["symbol"], o["action"]) for o in out["orders_placed"]] == [("SPY", "buy")]
    assert (platform.state / "ledger.jsonl").exists()  # survived the work folder's removal
    assert result["artifacts"] == [{"path": "dashboard_data.json", "mediaType": "application/json"}]
    assert json.loads((platform.out / "dashboard_data.json").read_text())["regions"]
    assert out["dashboard_data_path"] is None
    assert os.listdir(platform.work) == []  # the working folder is gone
    assert jsonschema.Draft202012Validator(PACK_RESULT).is_valid(out)


def test_a_second_attempt_of_a_paper_cycle_runs_nothing(platform):
    code, result = platform(_spec(mode="paper-cycle", attempt=2))
    assert code == 0 and result["status"] == "failed"
    assert result["error"]["code"] == "order_job_not_retried"
    assert platform.broker.instances == []


def test_a_kept_halt_stops_the_next_paper_cycle(platform):
    (platform.state / "HALT").write_text(FREEZE)
    code, result = platform(_spec(mode="paper-cycle"))
    assert code == 0 and result["output"]["halted"] is True
    assert all(b.submitted == [] for b in platform.broker.instances)
    assert (platform.state / "HALT").read_text() == FREEZE


def test_a_crashed_cycle_is_a_failed_result_and_its_halt_is_kept(platform, monkeypatch):
    import risk

    def halt_then_crash(**kw):
        risk.engage_halt("test: kill switch, then a crash")
        raise RuntimeError("boom")
    monkeypatch.setattr(main, "run_cycle", halt_then_crash)
    code, result = platform(_spec(mode="paper-cycle"))
    assert code == 0 and result["status"] == "failed"
    assert result["error"]["code"] == "cycle_failed" and "boom" in result["error"]["message"]
    assert (platform.state / "HALT").exists()


def test_the_deadline_exits_124_and_still_keeps_a_halt(platform, monkeypatch):
    import risk

    def halt_then_hang(**kw):
        risk.engage_halt("test: kill switch, then a hang")
        time.sleep(30)
    monkeypatch.setattr(main, "run_cycle", halt_then_hang)
    t0 = time.monotonic()
    code, result = platform(_spec(mode="paper-cycle", timeoutSeconds=platform_entry.DEADLINE_MARGIN + 1))
    assert code == 124 and result is None
    assert time.monotonic() - t0 < 10
    assert (platform.state / "HALT").exists()
    assert os.listdir(platform.work) == []


# ---- the model: the platform's gateway, the job's tier, no key ----

def test_the_judge_goes_to_the_gateway_on_the_jobs_tier(platform, monkeypatch):
    seen = {}
    real = main.run_cycle

    def look(**kw):
        seen.update({k: os.environ.get(k) for k in
                     ("REPETE_LLM_BASE_URL", "REPETE_LLM_MODEL", "REPETE_LLM_API_KEY",
                      "LIVE_TRADING_CONFIRMED")})
        return real(**kw)
    monkeypatch.setattr(main, "run_cycle", look)
    code, _ = platform(_spec(tier="local-code"))
    assert code == 0
    assert seen == {"REPETE_LLM_BASE_URL": "http://llm-egress:8080/v1",
                    "REPETE_LLM_MODEL": "local-code", "REPETE_LLM_API_KEY": None,
                    "LIVE_TRADING_CONFIRMED": "NO"}


def test_the_judge_request_has_one_field_the_gateway_refuses_today(monkeypatch):
    """A known gap, pinned so it cannot grow quietly. llm-egress takes a strict
    body (reformatic-platform packages/protocol/src/egress.ts,
    ChatCompletionRequest) and refuses an unknown field with 400. The judge sends
    chat_template_kwargs to turn the model's hidden reasoning off (config.yaml,
    llm.enable_thinking: false): without it a judge call took 47 s instead of
    5 s and ran past its 30 s limit. Fixing it is Oleg's call (docs/platform-port.md,
    open question 2); this test fails if any other field appears."""
    import urllib.request

    import llm_client
    with open(os.path.join(ROOT, "config.yaml")) as f:
        cfg = yaml.safe_load(f)
    sent = []

    class Resp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({"model": "m", "usage": {},
                               "choices": [{"message": {"content": "ok"},
                                            "finish_reason": "stop"}]}).encode()

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: sent.append(req) or Resp())
    monkeypatch.setenv("REPETE_LLM_BASE_URL", "http://llm-egress:8080/v1")
    monkeypatch.setenv("REPETE_LLM_MODEL", "local-fast")
    llm_client.complete_detailed(cfg, "sys", "user", 10)
    body = json.loads(sent[-1].data)
    gateway_fields = {"model", "messages", "max_tokens", "temperature", "top_p", "stop",
                      "seed", "stream"}
    assert set(body) - gateway_fields == {"chat_template_kwargs"}
    assert body["model"] == "local-fast"
    assert all(set(m) == {"role", "content"} for m in body["messages"])


# ---- platform/: the manifest, the schedules and the host list ----

SLUG = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def test_the_manifest_has_the_platforms_shape():
    m = MANIFEST
    assert set(m) == {"format", "agent", "manifestVersion", "jobContractVersions",
                      "defaultMode", "modes"}
    assert m["format"] == 1 and m["agent"] == platform_entry.AGENT
    assert re.match(r"^\d+\.\d+\.\d+$", m["manifestVersion"])
    assert m["jobContractVersions"] == [platform_entry.CONTRACT_VERSION]
    assert m["defaultMode"] == platform_entry.DEFAULT_MODE
    assert set(m["modes"]) == set(platform_entry.MODES)
    keys = {"level", "tier", "timeoutSeconds", "maxAttempts", "budget", "input", "output",
            "profile", "actionKinds", "events", "nextSteps", "stateVersions"}
    for name, mode in m["modes"].items():
        assert SLUG.match(name)
        assert keys <= set(mode) <= keys | {"description"}
        assert mode["level"] in ("L0", "L1", "L2", "L3")  # L4 is never a mode's level
        assert mode["tier"] in platform_entry.TIERS
        assert 1 <= mode["timeoutSeconds"] <= platform_entry.MAX_TIMEOUT_SECONDS
        assert set(mode["budget"]) == {"tokens", "requests"}
        assert len(mode.get("description", "x")) <= 500
        assert mode["output"] == {k: v for k, v in PACK_RESULT.items() if k not in ("$schema", "$id")}
        jsonschema.Draft202012Validator.check_schema(mode["input"])
    # Order jobs are never retried; the dry run may be.
    assert m["modes"]["paper-cycle"]["maxAttempts"] == 1


@pytest.mark.parametrize("inp,ok", [({}, True), ({"cycle": "open"}, True),
                                    ({"cycle": "noon"}, False), ({"dry_run": True}, False)])
def test_the_manifest_input_schema_agrees_with_the_adapter(inp, ok):
    for mode in MANIFEST["modes"].values():
        assert jsonschema.Draft202012Validator(mode["input"]).is_valid(inp) is ok
        assert (platform_entry.check_spec(_spec(input=inp)) == []) is ok


def test_the_timeout_leaves_room_for_the_adapters_own_deadline():
    for mode in MANIFEST["modes"].values():
        assert mode["timeoutSeconds"] > platform_entry.DEADLINE_MARGIN + 60


def test_the_schedules_have_the_platforms_shape():
    with open(os.path.join(ROOT, "platform", "schedules.json")) as f:
        schedules = json.load(f)
    assert set(schedules) == {"swing-paper-open", "swing-paper-close"}
    cron = re.compile(r"^\d{1,2} \d{1,2} \* \* 1-5$")
    want = {"swing-paper-open": ("35 9 * * 1-5", "open"),
            "swing-paper-close": ("45 15 * * 1-5", "close")}
    for name, s in schedules.items():
        assert SLUG.match(name)
        assert set(s) == {"agent", "tenant", "mode", "tier", "cron", "timezone", "input", "enabled"}
        assert s["agent"] == MANIFEST["agent"] and SLUG.match(s["tenant"])
        assert s["mode"] == "paper-cycle" and s["tier"] == MANIFEST["modes"]["paper-cycle"]["tier"]
        assert cron.match(s["cron"]) and s["timezone"] == "America/New_York"
        assert (s["cron"], s["input"]["cycle"]) == want[name]
        assert platform_entry.check_spec(_spec(mode=s["mode"], input=s["input"])) == []
        # Ships off: they go on only after the copy has its own paper account.
        assert s["enabled"] is False


HOST = re.compile(r"https?://([A-Za-z0-9.-]+)")


def _hosts_in(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return set(HOST.findall(f.read()))


def test_every_host_the_cycle_can_call_is_on_the_list():
    """The platform's job network has no way out but its model gateway, so the
    copy's trusted job class needs a list of hosts it may call. This keeps that
    list honest: a feed added to config.yaml without a line here fails."""
    with open(os.path.join(ROOT, "platform", "egress-hosts.json")) as f:
        listed = json.load(f)
    allowed = {h["host"] for h in listed["allow"]}
    not_for_copy = {h["host"] for h in listed["not_for_the_copy"]}
    assert not allowed & not_for_copy
    with open(os.path.join(ROOT, "config.yaml")) as f:
        cfg = yaml.safe_load(f)
    feeds = set()

    def walk(x):
        if isinstance(x, dict):
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
        elif isinstance(x, str):
            feeds.update(HOST.findall(x))
    walk(cfg.get("news") or {})
    assert feeds, "found no news feeds in config.yaml: the scan is broken"
    assert feeds <= allowed, f"news hosts missing from the list: {sorted(feeds - allowed)}"
    for host in ("paper-api.alpaca.markets", "data.alpaca.markets", "query1.finance.yahoo.com"):
        assert host in allowed
    assert "api.alpaca.markets" not in allowed  # the live trading host: never for the copy
    assert all(h["why"] for h in listed["allow"] + listed["not_for_the_copy"])

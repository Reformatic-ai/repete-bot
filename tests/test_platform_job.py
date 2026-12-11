"""scripts/platform_job.py: the job the agent platform runs (docs/platform-port.md).

Offline like the rest of the suite: the cycle runs on the shared fake broker,
and the SPY fetch the dashboard makes is stubbed.
"""
import importlib.util
import json
import os
import urllib.request

import jsonschema
import pytest
import yaml

import broker
import dashboard
import main
import review
from conftest import make_bars
from fakes.broker import ConformantBroker

ROOT = os.path.join(os.path.dirname(__file__), "..")
_spec = importlib.util.spec_from_file_location(
    "platform_job", os.path.join(ROOT, "scripts", "platform_job.py"))
platform_job = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(platform_job)


def _schema(name):
    with open(os.path.join(ROOT, "docs", "platform-port", f"{name}.schema.json")) as f:
        return json.load(f)


INPUT, RESULT = _schema("job-input"), _schema("job-result")
BUY_CLOSES = [10] * 6 + [9, 9, 9, 20]  # SMA3 crosses above SMA5 on the last bar: one buy
REAL_BROKER = broker.Broker


def _valid(instance, schema) -> bool:
    return jsonschema.Draft202012Validator(schema).is_valid(instance)


@pytest.fixture
def job_env(tmp_path, monkeypatch, cfg):
    """A cycle that WILL try to buy: tmp cwd, config, a fake broker class.

    State paths are made RELATIVE (memory/...) as in config.yaml, so the dry
    run's throwaway copy is really what the cycle writes to."""
    monkeypatch.chdir(tmp_path)
    os.makedirs("memory")
    cfg["risk"]["brackets"]["atr_period"] = 3  # fixture bars are short

    def relative(x):
        if isinstance(x, dict):
            return {k: relative(v) for k, v in x.items()}
        if isinstance(x, str) and x.startswith(str(tmp_path)):
            return "memory" + x[len(str(tmp_path)):]
        return x
    cfg.update(relative(cfg))
    with open("config.yaml", "w") as f:
        yaml.safe_dump(cfg, f)
    monkeypatch.setattr(main, "configure_logging", lambda: None)  # keep pytest's handlers
    monkeypatch.setattr(review, "spy_benchmark_bars", lambda cfg, days: [])

    class FakeBroker(ConformantBroker):
        instances = []
        account_positions = None

        def __init__(self, cfg):
            super().__init__(make_bars(BUY_CLOSES), positions=FakeBroker.account_positions)
            FakeBroker.instances.append(self)

    # platform_job blocks orders on broker.Broker; main must build that same class.
    monkeypatch.setattr(broker, "Broker", FakeBroker)
    monkeypatch.setattr(main, "Broker", FakeBroker)

    def run(*flags, job=None, positions=None):
        FakeBroker.account_positions = positions
        with open("job.json", "w") as f:
            json.dump(job or {"schema_version": 1, "job_id": "t-1"}, f)
        code = platform_job.main(["job.json", "--out", "result.json", *flags])
        with open("result.json") as f:
            return code, json.load(f), FakeBroker
    return run


# ---- the two schemas, and the command's own check agreeing with them ----

def test_example_job_matches_the_schema():
    with open(os.path.join(ROOT, "docs", "platform-port", "example-job.json")) as f:
        job = json.load(f)
    assert _valid(job, INPUT)
    assert platform_job.check_job(job) == []


@pytest.mark.parametrize("job", [
    {"schema_version": 1, "job_id": "a"},
    {"schema_version": 1, "job_id": "a", "cycle": "open", "dry_run": False},
])
def test_good_jobs_pass_both_checks(job):
    assert _valid(job, INPUT) and platform_job.check_job(job) == []


@pytest.mark.parametrize("job", [
    [],
    {},
    {"job_id": "a"},
    {"schema_version": 2, "job_id": "a"},
    {"schema_version": True, "job_id": "a"},
    {"schema_version": 1, "job_id": ""},
    {"schema_version": 1, "job_id": 7},
    {"schema_version": 1, "job_id": "a", "cycle": "noon"},
    {"schema_version": 1, "job_id": "a", "dry_run": "yes"},
    {"schema_version": 1, "job_id": "a", "mode": "live"},
])
def test_bad_jobs_fail_both_checks(job):
    assert not _valid(job, INPUT)
    assert platform_job.check_job(job)


def test_a_bad_job_exits_2_with_a_valid_error_result(job_env):
    code, res, fake = job_env(job={"schema_version": 1, "job_id": "a", "mode": "live"})
    assert code == 2 and res["status"] == "error" and "unknown keys" in res["error"]
    assert _valid(res, RESULT)
    assert fake.instances == []  # nothing ran


# ---- no broker keys: a clear stop before anything runs ----

def test_no_broker_keys_stops_with_a_clear_error(job_env, monkeypatch, capsys):
    monkeypatch.delenv("ALPACA_API_KEY")
    monkeypatch.delenv("ALPACA_SECRET_KEY")
    monkeypatch.setattr(platform_job, "run", lambda *a: pytest.fail("the cycle ran"))
    code, res, _ = job_env()
    assert code == 2
    assert res["status"] == "error"
    assert "ALPACA_API_KEY" in res["error"] and "ALPACA_SECRET_KEY" in res["error"]
    assert "missing secrets" in capsys.readouterr().err
    assert _valid(res, RESULT)


# ---- dry run: no order reaches the broker ----

def test_dry_run_places_no_orders(job_env, tmp_path):
    code, res, fake = job_env("--dry-run")
    assert code == 0 and res["status"] == "ok" and res["dry_run"] is True
    assert fake.instances, "the cycle never built a broker"
    # The test's whole point: the fake records every order it is sent.
    assert all(b.submitted == [] and b.bracket_calls == [] for b in fake.instances), \
        "dry run sent an order to the broker"
    assert res["orders_placed"] == []
    assert [b["call"] for b in res["orders_blocked"]] == ["bracket_market_order"]
    assert res["orders_blocked"][0]["args"][:2] == ["SPY", 50]
    buy = [d for d in res["decisions"] if d["action"] == "buy"]
    assert buy and not buy[0]["executed"] and "dry run" in buy[0]["detail"]
    assert res["dashboard_data_path"] is None
    assert os.listdir(tmp_path / "memory") == []  # state stayed in the throwaway copy
    assert _valid(res, RESULT)
    # undo ran: the class is whole again for whoever builds it next
    assert "market_order" not in fake.__dict__ and "__init__" in fake.__dict__


def test_adopting_a_position_already_at_the_broker_is_not_an_order(job_env):
    """A fresh copy pointed at an account that already holds shares books them
    as 'adopted' decisions. Found on the first real dry run: they were being
    reported as placed orders."""
    held = {"SPY": {"qty": 5, "market_value": 100.0, "avg_entry": 20.0, "unrealized_pl": 0.0}}
    code, res, fake = job_env("--dry-run", positions=held)
    assert code == 0
    assert "position_adopted" in [e["event"] for e in res["events"]]
    assert res["orders_placed"] == []
    assert all(b.submitted == [] for b in fake.instances)
    assert _valid(res, RESULT)


def test_the_same_job_without_dry_run_does_place_the_order(job_env, tmp_path):
    """The control: proves the fixture really tries to trade, so the dry-run
    test above is not passing on a cycle that never wanted to."""
    code, res, fake = job_env()
    assert code == 0 and res["status"] == "ok" and res["cycle_completed"]
    assert len(fake.instances[0].submitted) == 1
    assert os.path.exists(tmp_path / "memory" / "ledger.jsonl")
    assert [(o["symbol"], o["action"], o["qty"]) for o in res["orders_placed"]] == [("SPY", "buy", 50)]
    assert res["orders_blocked"] == []
    assert res["dashboard_data_path"] == str(tmp_path / "memory" / "site" / "dashboard_data.json")
    assert _valid(res, RESULT)


# ---- the kill switch survives a run-once container (Jira RW-115, slice A2) ----
#
# risk.HALT_FILE sits in the working directory, and on the platform only memory/
# outlives a run. Without the kept copy, a halt the daily-loss kill switch wrote
# in one job would be gone in the next container, and the next job would trade.

FREEZE = "2026-12-11 test halt\nmode: freeze\n"


def test_a_halt_kept_in_memory_stops_the_next_run(job_env, tmp_path):
    (tmp_path / "memory" / "HALT").write_text(FREEZE)
    code, res, fake = job_env()
    assert code == 0 and res["halted"] is True
    assert all(b.submitted == [] and b.bracket_calls == [] for b in fake.instances), \
        "a kept halt did not stop the cycle"
    assert res["orders_placed"] == []
    assert (tmp_path / "HALT").read_text() == FREEZE
    assert _valid(res, RESULT)


def test_a_halt_engaged_during_a_run_is_kept_for_the_next_container(job_env, tmp_path, monkeypatch):
    import risk
    real = main.run_cycle

    def cycle_then_kill_switch(**kw):
        real(**kw)
        risk.engage_halt("test: daily loss limit")
    monkeypatch.setattr(main, "run_cycle", cycle_then_kill_switch)
    code, res, fake = job_env()
    assert code == 0 and res["halted"] is True
    assert len(res["orders_placed"]) == 1  # the control: this cycle did trade
    built = len(fake.instances)
    kept = (tmp_path / "memory" / "HALT").read_text()
    assert kept == (tmp_path / "HALT").read_text() and "mode: freeze" in kept

    # A fresh container: only memory/ is left. The next job must not trade.
    os.remove(tmp_path / "HALT")
    monkeypatch.setattr(main, "run_cycle", real)
    code, res, fake = job_env(job={"schema_version": 1, "job_id": "t-2"})
    assert code == 0 and res["halted"] is True
    assert all(b.submitted == [] and b.bracket_calls == [] for b in fake.instances[built:])
    assert res["orders_placed"] == []


def test_a_halt_is_kept_even_when_the_cycle_crashes(job_env, tmp_path, monkeypatch):
    import risk

    def halt_then_crash(**kw):
        risk.engage_halt("test: kill switch, then a crash")
        raise RuntimeError("boom")
    monkeypatch.setattr(main, "run_cycle", halt_then_crash)
    code, res, _ = job_env()
    assert code == 1 and res["halted"] is True
    assert (tmp_path / "memory" / "HALT").exists()
    assert _valid(res, RESULT)


def test_the_job_never_deletes_a_halt(job_env, tmp_path):
    """A halt already in the working directory stays, and is kept, even when
    memory/ has none: a halt that is there is the safe side."""
    (tmp_path / "HALT").write_text(FREEZE)
    code, res, fake = job_env()
    assert code == 0 and res["halted"] is True
    assert (tmp_path / "HALT").read_text() == FREEZE
    assert (tmp_path / "memory" / "HALT").read_text() == FREEZE
    assert res["orders_placed"] == []


def test_a_dry_run_honours_a_kept_halt_and_writes_nothing_back(job_env, tmp_path):
    (tmp_path / "memory" / "HALT").write_text(FREEZE)
    code, res, _ = job_env("--dry-run")
    assert code == 0 and res["halted"] is True and res["orders_blocked"] == []
    assert not (tmp_path / "HALT").exists()
    assert sorted(os.listdir(tmp_path / "memory")) == ["HALT"]


def test_no_halt_reads_false(job_env):
    code, res, _ = job_env("--dry-run")
    assert code == 0 and res["halted"] is False


def test_the_trading_client_lets_reads_through_and_refuses_writes(monkeypatch):
    """The backstop under Broker's own methods: on the real Broker class, only
    get_* reaches Alpaca's trading client."""
    calls = []

    class FakeTradingClient:
        def __init__(self, key, secret, paper):
            pass

        def get_account(self):
            calls.append("get_account")
            return "acct"

        def __getattr__(self, name):  # submit_order, close_all_positions, ...
            return lambda *a, **k: calls.append(name)

    monkeypatch.setattr(broker, "TradingClient", FakeTradingClient)
    monkeypatch.setattr(broker, "StockHistoricalDataClient", lambda key, secret: object())
    monkeypatch.setattr(broker, "install_timeout", lambda client, timeout: None)
    blocked = []
    undo = platform_job.block_orders(broker.Broker, blocked)
    try:
        b = broker.Broker({"mode": "paper"})
        assert b.trading.get_account() == "acct"
        for name in ("submit_order", "cancel_orders", "cancel_order_by_id",
                     "replace_order_by_id", "close_position", "close_all_positions"):
            with pytest.raises(platform_job.DryRunBlocked):
                getattr(b.trading, name)("x")
        with pytest.raises(platform_job.DryRunBlocked):
            b.market_order("SPY", 1, "buy")
        with pytest.raises(platform_job.DryRunBlocked):
            b.flatten_all()
    finally:
        undo()
    assert calls == ["get_account"]
    assert len(blocked) == 8
    assert broker.Broker.market_order is not None and "flatten_all" in broker.Broker.__dict__
    assert not isinstance(broker.Broker({"mode": "paper"}).trading, platform_job._ReadOnlyTrading)


def test_the_job_forces_paper_even_if_live_is_asked_for(job_env, cfg, monkeypatch):
    cfg["mode"] = "live"
    with open("config.yaml", "w") as f:
        yaml.safe_dump(cfg, f)
    monkeypatch.setenv("LIVE_TRADING_CONFIRMED", "YES")
    seen = {}

    class FakeTradingClient:
        def __init__(self, key, secret, paper):
            seen["paper"] = paper

    monkeypatch.setattr(broker, "TradingClient", FakeTradingClient)
    monkeypatch.setattr(broker, "StockHistoricalDataClient", lambda key, secret: object())
    monkeypatch.setattr(broker, "install_timeout", lambda client, timeout: None)
    monkeypatch.setattr(main, "run_cycle",  # job_env swapped in a fake; build the real one
                        lambda completed_bars_only=False: REAL_BROKER(cfg))
    code, res, _ = job_env()
    assert code == 0 and res["mode"] == "paper"
    assert seen == {"paper": True}


# ---- the result's benchmark numbers ----

def test_benchmark_reads_the_region_root_like_the_console():
    html = dashboard.benchmark_region({
        "bot_pct": 1.234, "spy_pct": 2.5, "max_dd_pct": -3.0,
        "since": __import__("datetime").datetime(2026, 7, 1),
        "until": __import__("datetime").datetime(2026, 12, 4)})
    got = platform_job.benchmark(html)
    assert got["bot_return_pct"] == 1.23 and got["spy_return_pct"] == 2.5
    assert got["excess_pct"] == -1.27 and got["max_drawdown_pct"] == -3.0
    assert got["basis"] == "after_cost" and got["since"].startswith("2026-07-01")
    assert platform_job.benchmark("") is None


# ---- the judge through a gateway (LiteLLM) ----

def test_llm_gateway_settings_come_from_env(monkeypatch):
    import llm_client
    cfg = {"llm": {"enabled": True, "provider": "local", "base_url": "http://cfg:8000/v1",
                   "model": "m-cfg", "timeout_seconds": 5}}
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

    llm_client.complete_detailed(cfg, "sys", "user", 10)
    assert sent[-1].full_url == "http://cfg:8000/v1/chat/completions"
    assert sent[-1].get_header("Authorization") is None  # the live bot: unchanged
    assert json.loads(sent[-1].data)["model"] == "m-cfg"

    monkeypatch.setenv("REPETE_LLM_BASE_URL", "http://gateway:4444/v1")
    monkeypatch.setenv("REPETE_LLM_MODEL", "m-gw")
    monkeypatch.setenv("REPETE_LLM_API_KEY", "test-gw-key")
    llm_client.complete_detailed(cfg, "sys", "user", 10)
    assert sent[-1].full_url == "http://gateway:4444/v1/chat/completions"
    assert sent[-1].get_header("Authorization") == "Bearer test-gw-key"
    assert json.loads(sent[-1].data)["model"] == "m-gw"
    assert llm_client.probe(cfg) is None
    assert sent[-1].full_url == "http://gateway:4444/v1/models"
    assert sent[-1].get_header("Authorization") == "Bearer test-gw-key"

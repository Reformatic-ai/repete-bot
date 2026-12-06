"""Monthly scorecard vs S&P: measured every month, promised never."""
import json

import scorecard


def _cc(ts, equity):
    return {"type": "event", "event": "cycle_complete", "ts": ts,
            "detail": json.dumps({"equity": equity})}


def _bar(ts, close):
    return {"ts": ts, "close": close}


RECORDS = [
    _cc("2026-06-01T20:00:00+00:00", 100_000.0),
    _cc("2026-06-15T20:00:00+00:00", 99_000.0),    # intramonth dip -> DD
    _cc("2026-06-30T20:00:00+00:00", 102_000.0),   # June: +2.0%
    _cc("2026-07-01T20:00:00+00:00", 102_000.0),
    _cc("2026-07-15T20:00:00+00:00", 101_000.0),   # July: -0.98%
    {"type": "outcome", "ts": "2026-06-20T20:00:00+00:00", "pnl": 500.0,
     "pnl_pct": 5.0, "result": "win", "trade_id": "x", "exit_price": 1},
]

SPY = [
    _bar("2026-06-01T00:00:00+00:00", 600.0),
    _bar("2026-06-30T00:00:00+00:00", 606.0),      # June: +1.0% -> bot beats
    _bar("2026-07-01T00:00:00+00:00", 606.0),
    _bar("2026-07-15T00:00:00+00:00", 612.0),      # July: +0.99% -> bot trails
]


def test_monthly_scorecard_beat_and_trail():
    card = scorecard.monthly_scorecard(
        RECORDS, SPY, scorecard.realized_pnl_by_month(RECORDS))
    months = {m["month"]: m for m in card["months"]}
    assert months["2026-06"]["beat"] is True
    assert months["2026-06"]["bot_ret_pct"] == 2.0
    assert months["2026-06"]["realized_pnl"] == 500.0
    assert months["2026-06"]["max_dd_pct"] < 0          # dip captured
    assert months["2026-07"]["beat"] is False
    assert card["summary"]["months_beaten"] == 1
    assert card["summary"]["months_total"] == 2


def test_scorecard_no_spy_overlap_is_honest():
    card = scorecard.monthly_scorecard(RECORDS, [])
    assert all(m["spy_ret_pct"] is None and m["beat"] is None
               for m in card["months"])
    assert card["summary"]["months_total"] == 0         # nothing claimed


def test_scorecard_empty_history():
    card = scorecard.monthly_scorecard([], SPY)
    assert card["months"] == []
    assert "no equity history" in scorecard.format_lines(card)[0]


def test_format_lines_states_the_goal_honestly():
    card = scorecard.monthly_scorecard(RECORDS, SPY)
    text = "\n".join(scorecard.format_lines(card))
    assert "measured every month, promised never" in text
    assert "beaten 1/2 months" in text


# ---------------------------------------------- since start vs SPY (2026-12-02)

EQ = [("2026-06-01T20:00:00+00:00", 100_000.0),
      ("2026-06-15T20:00:00+00:00", 99_000.0),
      ("2026-06-30T20:00:00+00:00", 102_000.0)]


def test_since_start_matches_spy_over_the_same_dates():
    v = scorecard.since_start_vs_spy(EQ, [], SPY)
    assert round(v["bot_pct"], 6) == 2.0
    assert round(v["spy_pct"], 6) == 1.0
    assert round(v["excess_pct"], 6) == 1.0
    assert round(v["max_dd_pct"], 6) == 1.0          # 100k -> 99k
    assert v["since"].isoformat() == EQ[0][0]
    assert v["until"].isoformat() == EQ[-1][0]


def test_fees_come_off_from_the_point_they_are_charged():
    fees = [("2026-06-10T00:00:00+00:00", 1_000.0),
            ("2026-07-01T00:00:00+00:00", 5_000.0)]   # after the window: ignored
    v = scorecard.since_start_vs_spy(EQ, fees, SPY)
    assert round(v["bot_pct"], 6) == 1.0             # 100k -> 101k after cost
    # peak 100k, trough 99k - 1k = 98k
    assert round(v["max_dd_pct"], 6) == 2.0


def test_window_ends_at_spys_last_close_day():
    bars = [_bar("2026-06-01T00:00:00+00:00", 600.0),
            _bar("2026-06-15T00:00:00+00:00", 630.0)]
    v = scorecard.since_start_vs_spy(EQ, [], bars)
    assert v["until"].isoformat() == EQ[1][0]       # 06-30 equity is past SPY's end
    assert round(v["bot_pct"], 6) == -1.0
    assert round(v["spy_pct"], 6) == 5.0


def test_missing_inputs_give_none_not_zero():
    assert scorecard.since_start_vs_spy(EQ, [], []) is None
    assert scorecard.since_start_vs_spy(EQ[:1], [], SPY) is None
    late = [_bar("2026-06-20T00:00:00+00:00", 600.0),
            _bar("2026-06-30T00:00:00+00:00", 606.0)]
    assert scorecard.since_start_vs_spy(EQ, [], late) is None   # no close at start
    gap = [_bar("2026-05-01T00:00:00+00:00", 600.0),
           _bar("2026-06-30T00:00:00+00:00", 606.0)]
    assert scorecard.since_start_vs_spy(EQ, [], gap) is None    # start close >4 days old


def test_bad_inputs_give_no_region_instead_of_a_wrong_number():
    # Review 2026-12-02: a NaN SPY close is skipped, an undatable fee or a
    # zero-length window gives no region, and nan never reaches the page.
    eq = [("2026-11-02T20:00:00+00:00", 1000.0), ("2026-11-03T22:00:00+00:00", 1010.0)]
    bars = [{"ts": "2026-11-02", "close": 600.0}, {"ts": "2026-11-03", "close": float("nan")},
            {"ts": "2026-11-04", "close": 606.0}]  # the NaN close is nearest the end
    v = scorecard.since_start_vs_spy(eq, [], bars)
    assert round(v["bot_pct"], 2) == 1.0 and round(v["spy_pct"], 2) == 1.0
    assert scorecard.since_start_vs_spy(eq, [(None, 5.0)], bars) is None
    assert scorecard.since_start_vs_spy([eq[0], eq[0]], [], bars) is None
    assert scorecard.since_start_vs_spy([eq[0], (eq[1][0], float("nan"))], [], bars) is None

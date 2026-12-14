import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import eu

FEE = eu.CFG["fee"]


def make(tmp_path, monkeypatch):
    monkeypatch.setattr(eu, "DATA", tmp_path)
    p = eu.Paper(tmp_path / "state.json")
    monkeypatch.setattr(eu, "Paper", lambda: p)
    return eu.EU()


def book(c, bid, ask, t, size=100.0):
    c.bids = [(bid, size), (bid * .999, size)]
    c.asks = [(ask, size), (ask * 1.001, size)]
    c.book_t = t


def test_walk_book():
    assert eu.walk_book([(10, 1), (11, 5)], usd=21) == pytest.approx((2, 21))
    assert eu.walk_book([(10, 1), (9, 5)], qty=3) == pytest.approx((3, 28))


def test_trade_with_fees_and_take_profit(tmp_path, monkeypatch):
    b = make(tmp_path, monkeypatch)
    c, t = b.c["BTC"], 1000.0
    book(c, 99.9, 100.0, t)
    assert b.buy("BTC", "dyk", t) is None
    pos = b.p.s["open"][0]
    assert pos["cost"] == pytest.approx(100)  # 20 % af 500
    assert b.buy("BTC", "dyk", t) == "har allerede mønten"
    book(c, 100.4, 100.5, t + 60)
    b.manage(t + 60)
    assert b.p.s["open"]  # +0,4 % er ikke nok
    book(c, 100.7, 100.8, t + 120)
    b.manage(t + 120)
    x = b.p.s["closed"][0]
    assert x["why"] == "gevinst"
    expect = pos["qty"] * 100.7 * (1 - FEE) - 100
    assert x["pnl"] == pytest.approx(expect) and 0.3 < x["pnl"] < 0.6
    assert b.p.s["cash"] == pytest.approx(500 + expect)


def test_stop_and_time_exit(tmp_path, monkeypatch):
    b = make(tmp_path, monkeypatch)
    t = 1000.0
    for coin in ("BTC", "ETH"):
        book(b.c[coin], 99.9, 100.0, t)
        b.buy(coin, "squeeze", t)
    book(b.c["BTC"], 99.3, 99.4, t + 10)
    book(b.c["ETH"], 100.0, 100.1, t + eu.CFG["max_hold_sec"])
    b.manage(t + 10)
    b.manage(t + eu.CFG["max_hold_sec"])
    assert sorted(x["why"] for x in b.p.s["closed"]) == ["stop", "tid"]


def test_cascade_logs_event_and_follows_price(tmp_path, monkeypatch):
    b = make(tmp_path, monkeypatch)
    c, t = b.c["SOL"], 5000.0
    book(c, 99.9, 100.1, t)
    for _ in range(4):
        c.hawkes.add(t, -1)
    monkeypatch.setattr(eu.time, "time", lambda: t)
    lam, mu = c.hawkes.read(t)
    assert lam >= eu.m.cascade_threshold(mu, eu.CFG)
    # samme logik som ticker
    b.p.s["events"].append({"t": t, "coin": "SOL", "strategy": "dyk", "mid": c.mid, "ofi": 0, "net": -1,
                            "lam": lam, "after": []})
    book(c, 100.9, 101.1, t + 61)
    b.track(t + 61)
    assert b.p.s["events"][0]["after"] == [pytest.approx(0.01)]
    assert "Prisen efter en kaskade" in eu.status({**b.p.s, "value": 500})

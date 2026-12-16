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
    assert "Prisen efter et signal" in eu.status({**b.p.s, "value": 500})


def run_mode(mode, code):
    import os, subprocess
    env = {**os.environ, "EU_MODE": mode}
    r = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).parent, env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


PRELUDE = """
import eu
b = eu.EU.__new__(eu.EU)
b.c = {x: eu.Coin(0) for x in eu.CFG['assets']}
def book(c, mid, t, ofi=0.0):
    c.bids, c.asks, c.book_t, c.ofi = [(mid * .9999, 100)], [(mid * 1.0001, 100)], t, ofi
def hist(c, f, t0, t1):
    for s in range(t0, t1):
        c.prices.add(s, f(s))
"""


def test_fald_signal():
    out = run_mode("fald", PRELUDE + """
c, t = b.c['SOL'], 10000
hist(c, lambda s: 100.0, t - 900, t)
book(c, 99.0, t); print(b.signal('SOL', c, t, False))
book(c, 98.4, t); print(b.signal('SOL', c, t, False))
c.last_signal = t - 60; print(b.signal('SOL', c, t, False))
print(eu.DATA.name)
""")
    assert out.split() == ["None", "fald", "None", "datafald"]


def test_trend_signal_and_trailing_stop(tmp_path):
    out = run_mode("trend", PRELUDE + """
c, t = b.c['ETH'], 10000
hist(c, lambda s: 100.0 + (s % 7) * .01, t - 3600, t)
book(c, 100.2, t, ofi=.5); print(b.signal('ETH', c, t, False))
book(c, 100.2, t, ofi=-.5); print(b.signal('ETH', c, t, False))
book(c, 100.0, t, ofi=.5); print(b.signal('ETH', c, t, False))
print(eu.CFG['trail'])
""")
    assert out.split() == ["trend", "None", "None", "0.008"]


def test_folger_signal():
    out = run_mode("folger", PRELUDE + """
t = 10000
for k in ('BTC', 'XRP'):
    hist(b.c[k], lambda s: 100.0, t - 120, t)
book(b.c['BTC'], 100.3, t); book(b.c['XRP'], 100.05, t)
print(b.signal('XRP', b.c['XRP'], t, False))
book(b.c['XRP'], 100.25, t); print(b.signal('XRP', b.c['XRP'], t, False))
print(b.signal('BTC', b.c['BTC'], t, False))
""")
    assert out.split() == ["folger", "None", "None"]


def test_trailing_stop_sells(tmp_path, monkeypatch):
    b = make(tmp_path, monkeypatch)
    monkeypatch.setitem(eu.CFG, "trail", .008)
    monkeypatch.setitem(eu.CFG, "take_profit", .10)
    c, t = b.c["BNB"], 1000.0
    book(c, 99.9, 100.0, t)
    b.buy("BNB", "trend", t)
    book(c, 102.0, 102.1, t + 60)
    b.manage(t + 60)
    book(c, 101.1, 101.2, t + 120)
    b.manage(t + 120)
    x = b.p.s["closed"][0]
    assert x["why"] == "gevinst" and x["pnl"] > 0


def test_polymarket_helpers():
    raw = {"outcomes": '["Up","Down"]', "clobTokenIds": '["u1","d1"]'}
    assert eu.up_token(raw) == "u1"
    book = {"bids": [{"price": ".70"}, {"price": ".68"}], "asks": [{"price": ".74"}]}
    assert eu.book_mid(book, .05) == pytest.approx(.72)
    assert eu.book_mid(book, .03) is None
    assert eu.book_mid({"bids": [], "asks": []}, .05) is None


def test_poly_signal():
    out = run_mode("poly", PRELUDE + """
t = 3000 + 100
c = b.c['ETH']; book(c, 100.0, t)
c.poly_up, c.poly_t, c.poly_round = .75, t - 2, 3000
print(b.signal('ETH', c, t, False))
c.poly_up = .25; print(b.signal('ETH', c, t, False))
c.poly_up = .55; print(b.signal('ETH', c, t, False))
c.poly_up, c.last_signal = .75, 3010; print(b.signal('ETH', c, t, False))
c.last_signal, c.poly_round = 0, 2700; print(b.signal('ETH', c, t, False))
print(eu.CFG['log_only'])
""")
    assert out.split("\n") == ["op", "ned", "None", "None", "None", "['ned', 'op']"]

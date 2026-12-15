"""eu: kaskade-signalet brugt på almindelig kryptohandel (spot). KUN PAPIRPENGE.

Ingen gearing og ingen short: botten køber selve mønten og sælger den igen.
To strategier testes side om side efter en likvidationskaskade:
  dyk     = longs blev tvangslukket, prisen faldt. Køb og håb på et rebound.
  squeeze = shorts blev tvangslukket, prisen steg. Køb og håb på mere fart.
Hver handel betaler 0,1 % i gebyr ved køb og igen ved salg, og køber til
sælgernes pris og sælger til købernes pris i OKX' ordrebog.
Desuden logges, hvad prisen gjorde 1, 5, 15, 30 og 60 min efter HVER kaskade,
så indstillingerne senere kan vælges ud fra data.
"""
import argparse
import asyncio
import json
import os
import subprocess
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import model as m

ROOT = Path(__file__).parent
# EU_MODE vælger forsøg, hvert med egen saldo og egen mappe:
#   kaskade = køb efter likvidationskaskader (data)
#   fald    = køb efter et kraftigt fald på 15 minutter (datafald)
#   trend   = køb, når prisen slår sin højeste pris den sidste time (datatrend)
#   folger  = køb en altcoin, der halter efter et hurtigt BTC-hop (datafolger)
#   poly    = køb, når Polymarkets 5-minutters marked er sikker på "op" (datapoly).
#             Botten LÆSER kun Polymarkets offentlige priser og handler aldrig derinde.
MODE = os.environ.get("EU_MODE", "kaskade")
DATA = ROOT / ("data" if MODE == "kaskade" else "data" + MODE)
CFG = json.loads((ROOT / "config.json").read_text())
if MODE != "kaskade":
    CFG.update(json.loads((ROOT / f"config{MODE}.json").read_text()))
DK = ZoneInfo("Europe/Copenhagen")
NAMES = {"kaskade": {"dyk": "Dyk (køb efter fald)", "squeeze": "Squeeze (køb under stigning)"},
         "fald": {"fald": "Fald (køb efter kraftigt fald)"},
         "trend": {"trend": "Trend (køb ved ny top)"},
         "folger": {"folger": "Følger (halter efter BTC)"},
         "poly": {"op": "Op (Polymarket tror på stigning)", "ned": "Ned (kun logget, kan ikke handles)"}}[MODE]
TITLE = {"kaskade": "kaskader på almindelig kryptohandel", "fald": "køb efter kraftige fald", "trend": "køb ved ny top",
         "folger": "altcoins, der halter efter BTC", "poly": "Polymarket som signal"}[MODE]


def walk_book(levels, usd=None, qty=None):
    """Udfyld en ordre gennem bogens niveauer [(pris, antal)]. Returnerer (antal, beløb)."""
    got = paid = 0.0
    for price, size in levels:
        take = size if usd is None else min(size, (usd - paid) / price)
        if qty is not None:
            take = min(take, qty - got)
        if take <= 0:
            break
        got += take
        paid += take * price
    return got, paid


GAMMA = "https://gamma-api.polymarket.com/markets"
CLOB = "https://clob.polymarket.com/book"


def fetch(url, **params):
    import requests
    r = requests.get(url, params=params, timeout=6, headers={"User-Agent": "eu-paper-bot (read-only)"})
    r.raise_for_status()
    return r.json()


def up_token(raw):
    return dict(zip(json.loads(raw["outcomes"]), json.loads(raw["clobTokenIds"]))).get("Up")


def book_mid(book, max_spread):
    """Midten mellem bedste bud og udbud, eller None hvis bogen er tom eller for bred."""
    bids = [float(x["price"]) for x in book.get("bids", [])]
    asks = [float(x["price"]) for x in book.get("asks", [])]
    if not bids or not asks or min(asks) - max(bids) > max_spread:
        return None
    return (min(asks) + max(bids)) / 2


class Coin:
    def __init__(self, t):
        self.hawkes = m.Hawkes(CFG["hawkes_alpha"], CFG["hawkes_beta"], t)
        self.bids = self.asks = []
        self.book_t = self.ofi = self.ofi_t = 0.0
        self.hot = False
        self.prices = m.Prices(keep=4000)
        self.last_signal = 0.0
        self.poly_up = self.poly_t = 0.0
        self.poly_round = 0

    @property
    def mid(self):
        return (self.bids[0][0] + self.asks[0][0]) / 2 if self.bids and self.asks else 0.0


class Paper:
    def __init__(self, path=DATA / "state.json"):
        self.path = path
        self.s = json.loads(path.read_text()) if path.exists() else {
            "cash": float(CFG["start_usd"]), "open": [], "closed": [], "events": [],
            "since": time.time(), "liqs": {}, "skips": {}}

    def save(self):
        self.path.parent.mkdir(exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.s, indent=1))
        tmp.replace(self.path)

    def value(self, coins):
        """Kontanter plus åbne handler til den pris, de kan sælges til nu."""
        v = self.s["cash"]
        for p in self.s["open"]:
            c = coins.get(p["coin"])
            bid = c.bids[0][0] if c and c.bids else p["entry"]
            v += p["qty"] * bid * (1 - CFG["fee"])
        return v

    def skip(self, why):
        self.s["skips"][why] = self.s["skips"].get(why, 0) + 1


class EU:
    def __init__(self):
        t = time.time()
        self.p = Paper()
        self.c = {x: Coin(t) for x in CFG["assets"]}
        self.feeds = {}
        self.seen = set()

    def log(self, *a):
        print(datetime.now(DK).strftime("%H:%M:%S"), *a, flush=True)

    # ---------- data ----------
    def liq(self, src, coin, push):
        if coin in self.c:
            self.c[coin].hawkes.add(time.time(), push)
            self.p.s["liqs"][src] = self.p.s["liqs"].get(src, 0) + 1

    def on_okx(self, d):
        ch = d.get("arg", {}).get("channel")
        for row in d.get("data", []):
            inst = row.get("instId") or d["arg"].get("instId", "")
            coin = inst.split("-")[0]
            if ch == "liquidation-orders" and inst.endswith("-USDT-SWAP") and coin in self.c:
                for x in row["details"]:
                    key = (inst, x["ts"], x["bkPx"], x["sz"], x["side"])
                    if key not in self.seen:
                        if len(self.seen) > 20000:
                            self.seen.clear()
                        self.seen.add(key)
                        self.liq("OKX", coin, 1 if x["side"] == "buy" else -1)
            elif ch == "books5" and coin in self.c and row["bids"] and row["asks"]:
                t, c = time.time(), self.c[coin]
                c.bids = [(float(b[0]), float(b[1])) for b in row["bids"]]
                c.asks = [(float(a[0]), float(a[1])) for a in row["asks"]]
                c.book_t = t
                v = m.ofi(sum(b[1] for b in c.bids), sum(a[1] for a in c.asks))
                c.ofi += min(1.0, (t - c.ofi_t) / CFG["ofi_smooth_sec"]) * (v - c.ofi)
                c.ofi_t = t

    def on_bybit(self, d):
        if str(d.get("topic", "")).startswith("allLiquidation"):
            for x in d["data"]:
                self.liq("Bybit", x["s"].removesuffix("USDT"), -1 if x["S"] == "Buy" else 1)

    def on_binance(self, d):
        if d.get("e") == "forceOrder" and d["o"]["s"].endswith("USDT"):
            self.liq("Binance", d["o"]["s"].removesuffix("USDT"), 1 if d["o"]["S"] == "BUY" else -1)

    def on_gate(self, d):
        if d.get("event") == "update":
            for x in d["result"]:
                self.liq("Gate", x["contract"].split("_")[0], 0)

    async def feed(self, name, url, sub, handler, ping=None):
        import websockets
        n = 0
        while True:
            try:
                async with websockets.connect(url, open_timeout=10, max_size=None) as ws:
                    if sub:
                        await ws.send(json.dumps(sub() if callable(sub) else sub))
                    self.feeds[name] = "forbundet"
                    idle = 0
                    while True:
                        try:
                            raw = await asyncio.wait_for(ws.recv(), 15)
                            idle = 0
                        except asyncio.TimeoutError:
                            idle += 1
                            if name == "OKX" and idle > 2:
                                raise ConnectionError("ingen data")
                            if ping:
                                await ws.send(ping)
                            continue
                        if raw == "pong":
                            continue
                        d = json.loads(raw)
                        if name == "OKX" and d.get("event") == "error":
                            self.log("OKX afviste en kanal:", raw[:200])
                            continue
                        if d.get("event") == "error" or d.get("success") is False or d.get("error"):
                            raise ConnectionError(raw[:150])
                        handler(d)
            except Exception as e:
                self.feeds[name] = f"nede ({type(e).__name__})"
                self.log(name, "afbrudt:", repr(e)[:200])
            n += 1
            await asyncio.sleep(min(60, 3 * n))

    def feed_tasks(self):
        coins = CFG["assets"]
        okx = [{"channel": "liquidation-orders", "instType": "SWAP"}]
        okx += [{"channel": "books5", "instId": f"{c}-USDT"} for c in coins]
        return [
            self.feed("OKX", "wss://ws.okx.com:8443/ws/v5/public", {"op": "subscribe", "args": okx}, self.on_okx, "ping"),
            self.feed("Bybit", "wss://stream.bybit.com/v5/public/linear",
                      {"op": "subscribe", "args": [f"allLiquidation.{c}USDT" for c in coins]}, self.on_bybit, '{"op":"ping"}'),
            self.feed("Binance", "wss://fstream.binance.com/market/ws/!forceOrder@arr", None, self.on_binance),
            self.feed("Gate", "wss://fx-ws.gateio.ws/v4/ws/usdt",
                      lambda: {"time": int(time.time()), "channel": "futures.public_liquidates", "event": "subscribe",
                               "payload": [f"{c}_USDT" for c in coins]}, self.on_gate),
        ]

    # ---------- handel ----------
    def fresh(self, c, t):
        return c.bids and c.asks and t - c.book_t < 5

    def buy(self, coin, strategy, t):
        c, s = self.c[coin], self.p.s
        if any(p["coin"] == coin for p in s["open"]):
            return "har allerede mønten"
        if not self.fresh(c, t):
            return "gammel pris"
        bank = self.p.value(self.c)
        locked = sum(p["cost"] for p in s["open"])
        budget = min(bank * CFG["max_bet"], CFG["max_exposure"] * bank - locked, s["cash"])
        if budget < 5:
            return "risikoloft nået"
        qty, paid = walk_book(c.asks, usd=budget / (1 + CFG["fee"]))
        if qty <= 0:
            return "tom ordrebog"
        cost = paid * (1 + CFG["fee"])
        s["cash"] -= cost
        s["open"].append({"coin": coin, "strategy": strategy, "t": t, "qty": qty, "entry": paid / qty,
                          "cost": cost, "best": paid / qty, "worst": paid / qty, "ofi": c.ofi,
                          "net": c.hawkes.net})
        self.log("KØB", coin, strategy, f"{qty:.6g} à {paid / qty:.6g} for ${cost:.2f}")
        return None

    def sell(self, pos, t, why):
        c, s = self.c[pos["coin"]], self.p.s
        qty, got = walk_book(c.bids, qty=pos["qty"])
        if qty < pos["qty"] * 0.999:  # bogen er for tynd: sælg resten til sidste pris
            got += (pos["qty"] - qty) * c.bids[-1][0]
        proceeds = got * (1 - CFG["fee"])
        s["cash"] += proceeds
        s["open"].remove(pos)
        s["closed"].append({**pos, "exit": got / pos["qty"], "end": t, "why": why,
                            "pnl": proceeds - pos["cost"]})
        self.log("SALG", pos["coin"], pos["strategy"], why, f"{proceeds - pos['cost']:+.2f}")

    def manage(self, t):
        for pos in list(self.p.s["open"]):
            c = self.c[pos["coin"]]
            if not self.fresh(c, t):
                continue
            bid = c.bids[0][0]
            pos["best"], pos["worst"] = max(pos["best"], bid), min(pos["worst"], bid)
            r = bid / pos["entry"] - 1
            if CFG.get("trail") and pos["best"] > pos["entry"] and bid <= pos["best"] * (1 - CFG["trail"]):
                self.sell(pos, t, "gevinst" if r > 0 else "stop")
            elif r >= CFG["take_profit"]:
                self.sell(pos, t, "gevinst")
            elif r <= -CFG["stop_loss"]:
                self.sell(pos, t, "stop")
            elif t - pos["t"] >= CFG["max_hold_sec"]:
                self.sell(pos, t, "tid")

    def track(self, t):
        """Udfyld prisen efter hver kaskade, når tiden er gået."""
        for e in self.p.s["events"]:
            if len(e["after"]) < len(CFG["horizons_sec"]):
                h = CFG["horizons_sec"][len(e["after"])]
                if t >= e["t"] + h:
                    c = self.c[e["coin"]]
                    e["after"].append(c.mid / e["mid"] - 1 if self.fresh(c, t) and e["mid"] else None)
        self.p.s["events"] = self.p.s["events"][-3000:]

    def signal(self, coin, c, t, hot):
        """Navnet på strategien, hvis der er et købssignal nu, ellers None."""
        if not self.fresh(c, t):
            return None
        if MODE == "kaskade":
            if hot and not c.hot and c.hawkes.net:
                return "squeeze" if c.hawkes.net > 0 else "dyk"
            return None
        if t - c.last_signal < CFG["cooldown_sec"]:
            return None
        if MODE == "fald":
            top = c.prices.high(t - CFG["drop_window_sec"], t)
            return "fald" if top and c.mid / top - 1 <= -CFG["drop"] else None
        if MODE == "trend":
            top = c.prices.high(t - CFG["trend_window_sec"], t - 60)
            return "trend" if top and c.mid > top * (1 + CFG["breakout"]) and c.ofi > CFG["ofi_min"] else None
        if MODE == "poly":
            start = int(t) // 300 * 300
            if c.poly_round != start or t - c.poly_t > CFG["poly_max_age"] or c.last_signal >= start:
                return None
            if start + 300 - t < CFG["poly_min_left"]:
                return None
            if c.poly_up >= CFG["poly_min"]:
                return "op"
            if c.poly_up <= 1 - CFG["poly_min"]:
                return "ned"
            return None
        if MODE == "folger" and coin != "BTC":
            b = self.c["BTC"]
            b0, a0 = b.prices.at(t - CFG["lead_sec"]), c.prices.at(t - CFG["lead_sec"])
            if b0 and a0 and self.fresh(b, t):
                rb, ra = b.mid / b0 - 1, c.mid / a0 - 1
                if rb >= CFG["btc_jump"] and ra < rb * CFG["lag_share"]:
                    return "folger"
        return None

    async def poller(self):
        """Læser Polymarkets pris på "op" i den igangværende 5-minutters runde."""
        tokens = {}
        while True:
            start = int(time.time()) // 300 * 300
            for coin, c in self.c.items():
                slug = f"{coin.lower()}-updown-5m-{start}"
                try:
                    if slug not in tokens:
                        if len(tokens) > 100:
                            tokens.clear()
                        rows = await asyncio.to_thread(fetch, GAMMA, slug=slug)
                        tokens[slug] = up_token(rows[0]) if rows else None
                    if tokens[slug]:
                        mid = book_mid(await asyncio.to_thread(fetch, CLOB, token_id=tokens[slug]), CFG["poly_max_spread"])
                        if mid is not None:
                            c.poly_up, c.poly_t, c.poly_round = mid, time.time(), start
                except Exception as e:
                    self.log("Polymarket", coin, repr(e)[:150])
            self.feeds["Polymarket"] = "forbundet" if any(time.time() - c.poly_t < 30 for c in self.c.values()) else "ingen pris"
            await asyncio.sleep(CFG["poll_sec"])

    async def ticker(self):
        while True:
            t = time.time()
            for c in self.c.values():
                if self.fresh(c, t):
                    c.prices.add(t, c.mid)
            for coin, c in self.c.items():
                lam, mu = c.hawkes.read(t)
                hot = lam >= m.cascade_threshold(mu, CFG)
                strategy = self.signal(coin, c, t, hot)
                c.hot = hot
                if strategy:
                    c.last_signal = t
                    self.p.s["events"].append({"t": t, "coin": coin, "strategy": strategy, "mid": c.mid,
                                               "ofi": c.ofi, "net": c.hawkes.net, "lam": lam, "after": []})
                    self.log("SIGNAL", coin, strategy, f"OFI {c.ofi:+.2f}")
                    why = "kun logget" if strategy in CFG.get("log_only", []) else self.buy(coin, strategy, t)
                    if why:
                        self.p.skip(why)
            self.manage(t)
            self.track(t)
            await asyncio.sleep(1 - time.time() % 1)

    # ---------- rapport ----------
    def report(self, running=True):
        t = time.time()
        self.p.s.update(mode=MODE, names=NAMES)
        self.p.s["prices"] = {k: f"{c.mid:.6g}" if self.fresh(c, t) else "ingen pris" for k, c in self.c.items()}
        self.p.s["mu"] = {k: c.hawkes.mu(t) for k, c in self.c.items()}  # til dashboardet
        self.p.s.update(updated=t, running=running, feeds=dict(self.feeds),
                        value=self.p.value(self.c))
        self.p.save()
        (DATA / "STATUS.md").write_text(status(self.p.s))

    async def reporter(self, every, commit):
        await asyncio.sleep(90)
        while True:
            self.report()
            if commit:
                await asyncio.to_thread(push, self.log)
            await asyncio.sleep(every)

    async def run(self, seconds, commit):
        jobs = self.feed_tasks() + [self.ticker(), self.reporter(300, commit)] + ([self.poller()] if MODE == "poly" else [])
        tasks = [asyncio.create_task(x) for x in jobs]
        done, _ = await asyncio.wait(tasks, timeout=seconds, return_when=asyncio.FIRST_COMPLETED)
        for x in tasks:
            x.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.report(running=False)
        if commit:
            push(self.log)
        for x in done:
            x.result()


def status(s):
    when = lambda t: datetime.fromtimestamp(t, DK).strftime("%d/%m %H:%M")
    closed, value = s["closed"], s.get("value", s["cash"])
    out = [f"# eu: {TITLE} (papirpenge)", "",
           f"Opdateret {when(s.get('updated', time.time()))}. {'Kører.' if s.get('running', True) else 'Session slut.'} "
           f"Startet {when(s['since'])}.", "",
           "| | |", "|---|---|",
           f"| **Værdi** | **${value:,.2f}** |",
           f"| Resultat | ${value - CFG['start_usd']:+,.2f} |",
           f"| Afsluttede handler | {len(closed)} ({sum(x['pnl'] > 0 for x in closed)} med gevinst) |",
           f"| Åbne handler | {len(s['open'])} |",
           f"| Betalt i gebyr | ca. ${sum(x['cost'] * CFG['fee'] * 2 for x in closed):,.2f} |",
           f"| Signaler set | {len(s['events'])} |", ""]
    if len(closed) < 300:
        out += ["Under 300 handler: resultatet kan sagtens være held eller uheld.", ""]
    out += ["## Pr. strategi", "", "| Strategi | Handler | Med gevinst | Resultat |", "|---|---|---|---|"]
    for k, name in NAMES.items():
        q = [x for x in closed if x["strategy"] == k]
        out.append(f"| {name} | {len(q)} | {sum(x['pnl'] > 0 for x in q)} | ${sum(x['pnl'] for x in q):+,.2f} |")
    hz = CFG["horizons_sec"]
    out += ["", "## Prisen efter et signal", "",
            "Gennemsnitlig kursændring efter hvert signal, uanset om botten handlede. "
            "En handel koster ca. 0,2 % i gebyr frem og tilbage plus spread.", "",
            "| Efter | " + " | ".join(f"{h // 60} min" for h in hz) + " |", "|---|" + "---|" * len(hz)]
    for k, name in NAMES.items():
        row = []
        for i in range(len(hz)):
            v = [e["after"][i] for e in s["events"] if e["strategy"] == k and len(e["after"]) > i and e["after"][i] is not None]
            row.append(f"{sum(v) / len(v) * 100:+.2f} % (n={len(v)})" if v else "–")
        out.append(f"| {name} | " + " | ".join(row) + " |")
    if closed:
        out += ["", "## Seneste handler", "", "| Tid | Mønt | Strategi | Udgang | Resultat |", "|---|---|---|---|---|"]
        out += [f"| {when(x['t'])} | {x['coin']} | {x['strategy']} | {x['why']} | ${x['pnl']:+.2f} |"
                for x in reversed(closed[-15:])]
    out += ["", "## Datakilder", "", "| Kilde | Status | Likvidationer |", "|---|---|---|"]
    out += [f"| {k} | {v} | {s['liqs'].get(k, 0)} |" for k, v in sorted(s.get("feeds", {}).items())]
    if s.get("prices"):
        out += ["", "## Mønter på OKX", "", "| Mønt | Pris |", "|---|---|"]
        out += [f"| {k} | {v} |" for k, v in s["prices"].items()]
    if s["skips"]:
        out += ["", "## Hvorfor den lod være", "", "| Grund | Antal |", "|---|---|"]
        out += [f"| {k} | {v} |" for k, v in sorted(s["skips"].items(), key=lambda x: -x[1])]
    return "\n".join(out) + "\n"


def push(log):
    def git(*a):
        return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True, timeout=60)
    try:
        git("add", DATA.name)
        git("commit", "-m", f"eu {MODE}: papir-status " + datetime.now(DK).strftime("%d/%m %H:%M"))
        for _ in range(3):
            git("pull", "--rebase", "origin", "main")
            if git("push", "origin", "HEAD:main").returncode == 0:
                return
        log("push fejlede")
    except subprocess.TimeoutExpired:
        log("push tog for lang tid")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=int, default=3600)
    ap.add_argument("--commit", action="store_true")
    a = ap.parse_args()
    asyncio.run(EU().run(a.seconds, a.commit))

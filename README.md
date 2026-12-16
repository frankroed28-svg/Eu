# eu

**Kun papirpenge.** Ingen wallet, ingen nøgler og ingen kode, der kan sende en ordre. Starter med $500.

Samme kaskade-signal som v3, men brugt på almindelig kryptohandel (spot), som er lovligt i EU. Ingen gearing og ingen short: botten køber selve mønten og sælger den igen.

Se resultatet i [data/STATUS.md](data/STATUS.md). Det opdateres cirka hvert 5. minut.

Dashboard: https://frankroed28-svg.github.io/Eu/ (siden ligger på branch `gh-pages`).

## Sådan virker den

1. Lytter på tvangslukninger (likvidationer) i BTC, ETH, SOL, XRP, DOGE, HYPE og BNB fra OKX, Bybit, Binance og Gate.
2. En Hawkes-proces måler, om de kommer hurtigere og hurtigere. Bliver tempoet højt nok, er det en kaskade.
3. To strategier testes:
   - **Dyk:** longs blev tvangslukket, og prisen faldt. Botten køber og håber på et rebound.
   - **Squeeze:** shorts blev tvangslukket, og prisen steg. Botten køber og håber på mere fart.
4. Den sælger ved +0,6 % (gevinst), −0,6 % (stop) eller efter 30 minutter.
5. Den køber til sælgernes pris og sælger til købernes pris i OKX' ordrebog og betaler 0,1 % i gebyr hver vej.

Indsatsen er 20 % af værdien pr. handel og højst 60 % i alt. Én handel ad gangen pr. mønt.

Botten logger også, hvad prisen gjorde 1, 5, 15, 30 og 60 minutter efter **hver** kaskade. Det er det vigtigste tal: hvis prisen i snit ikke flytter sig mere end gebyret, kan ingen indstillinger redde strategien.

## Ærligt talt

- Gevinst, stop og 30 minutter er mine startgæt. De skal justeres ud fra tabellen "Prisen efter en kaskade", når der er nok data.
- Priserne er fra OKX mod USDT. I EU handler man typisk mod euro eller USDC, men prisen er næsten den samme.
- Papirhandler er venligere end virkeligheden: botten kommer aldrig for sent.

## Start og stop

- **Start:** sker af sig selv. Når en runde slutter (ca. 23 timer), starter botten den næste. En vagt tjekker desuden, om den er gået i stå.
- **Stop:** åbn Actions, vælg "eu vagt", tryk ... og *Disable workflow*. Stop derefter kørslen af "eu" med *Cancel workflow*.
- **Nulstil:** slet `data/state.json`, mens botten er stoppet.

## Tre ekstra forsøg

Kører ved siden af, hver med egne $500, egen mappe og egen kørsel. Samme gebyr, samme indsats (20 %, højst 60 % i spil) og samme ærlige priser fra OKX' ordrebog. Ingen af dem bruger likvidationer til at købe.

| Forsøg | Køber når | Sælger ved | Status |
|---|---|---|---|
| **Fald** | prisen er faldet 1,5 % fra toppen de sidste 15 minutter | +1 %, −1,5 % eller efter 2 timer | [datafald](datafald/STATUS.md) |
| **Trend** | prisen slår den højeste pris fra den sidste time, og der er flest købere i bogen | 0,8 % under den bedste pris undervejs, −1,5 % eller efter 4 timer | [datatrend](datatrend/STATUS.md) |
| **Følger** | BTC er steget 0,25 % på et minut, og en altcoin er steget under halvt så meget | +0,5 %, −0,5 % eller efter 15 minutter | [datafolger](datafolger/STATUS.md) |

Alle tal er startgæt. Hvert forsøg logger kursen efter hvert signal, så de kan justeres ud fra data. Hvert forsøg venter efter et signal (30, 30 og 10 minutter), før samme mønt kan give et nyt.

## Polymarket som signal

Kører ved siden af med egne $500 i `datapoly`. Botten **læser** kun Polymarkets offentlige priser og handler aldrig derinde. Når Polymarkets 5-minutters marked giver "op" mindst 70 % i den igangværende runde, køber botten selve mønten på almindelig vis og sælger ved +0,4 %, −0,4 % eller efter 15 minutter. Er Polymarket mindst 70 % sikker på "ned", logges det kun, for man kan ikke satse på fald uden gearing. Ét signal pr. mønt pr. runde. Se [datapoly/STATUS.md](datapoly/STATUS.md).

## Ændring 16/12: kun logning for Kaskade, Følger og Polymarket

Efter 2 dage flyttede prisen sig i snit under ±0,1 % efter signalerne i Kaskade, Følger og Polymarket, mens hver handel koster ca. 0,2 % plus spread. Tabene svarede derfor stort set til gebyrerne. De tre handler ikke længere, men logger stadig hvert signal og kursen bagefter. Fald og Trend handler videre, fordi prisen i snit steg efter deres signaler, men der er endnu for få handler til at stole på.

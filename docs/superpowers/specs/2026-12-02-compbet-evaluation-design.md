# compbet – vyhodnocovanie upozornení (CLV, výsledky, kto koriguje)

*Návrh · 2. 12. 2026 · schválený prístup: CLV z uložených kurzov Pinnacle + výsledky z Niké*

## Prečo

compbet posiela upozornenia, keď je kurz Niké vyšší ako férový kurz Pinnacle (bez marže).
Predpoklad projektu: Niké reaguje na správy pomalšie než Pinnacle, takže niektoré
upozornenia sú skutočná hodnota. Používateľ zatiaľ nič nevsadil a chce vedieť, **či
upozorneniam veriť a ktorým**:
- či systém ako celok porazí trh;
- ktoré ligy, športy, trhy a výšky výhody zarábajú;
- **kto robí korekciu**:
  - ak Niké dobehne Pinnacle, išlo o oneskorenie, ktoré sa dá využiť;
  - ak Pinnacle dobehne Niké, malo pravdu Niké a výhoda bola falošná.

Hodnotia sa **všetky upozornenia** ako virtuálna stávka 1 jednotky, nie skutočné stávky
používateľa.

## Ciele

1. Ku každému upozorneniu po začiatku zápasu dopočítať:
   - **CLV**;
   - **pohyb Niké** a **pohyb Pinnacle** od upozornenia po začiatok;
   - **verdikt „kto koriguje“**;
   - **reakčný čas Niké**.
2. Po skončení zápasu stiahnuť z Niké **výsledok** tipu (výhra / prehra / vrátené) a
   dopočítať **zisk** virtuálnej jednotky.
3. Zobraziť súhrny podľa športu, ligy, trhu a pásma výhody na stránke Štatistiky.
   Upozornenia v zozname dostanú stĺpce CLV a Výsledok, detail dostane rozbor.

## Mimo rozsahu (non-goals)

- Evidencia skutočných stávok používateľa.
- Tipsport a Fortuna (Milestone 2, samostatne).
- Štatistické testy významnosti. Pri súhrnoch sa len ukazuje počet, aby bolo vidno veľkosť vzorky.
- Súhrny do Telegramu.
- Spätné stiahnutie výsledkov zápasov bez upozornenia.

## Anti-ciele

- Žiadna záťaž, ktorá by Niké mohla dráždiť:
  - výsledky sa sťahujú len pre zápasy s upozornením, pomaly a sekvenčne;
  - jeden zápas sa skúša nanajvýš raz za cyklus.
- Vyhodnotenie nesmie spomaliť ani rozbiť zber kurzov a posielanie upozornení. Chyba
  vyhodnotenia sa zaloguje a cyklus pokračuje.
- Žiadne nové párovanie názvov. Všetko ide cez ID, ktoré už máme.

## Obmedzenia

- Python 3.12, SQLAlchemy 2, Alembic (nová migrácia `0003_…`), PostgreSQL 16, FastAPI + Jinja2.
- **Web je bez JavaScriptu.** Grafy sú serverové SVG (`compbet/web/chart.py`).
- Testy nikdy nevolajú živé Niké/Pinnacle ani živý web. Odpovede Niké idú do `tests/fixtures/nike/`.
- Nikdy nevypisovať `.env` ani token.
- Beží doma v Docker Compose. Niké z Azure nefunguje (Cloudflare 429), čo pre tento návrh nevadí.

## Zvolený prístup a alternatívy

| | Prístup | Výhody / nevýhody | Rozhodnutie |
|---|---|---|---|
| 1 | CLV z uložených kurzov Pinnacle + výsledky z Niké podľa `sportEventId` | Bez nového párovania. Výsledok je presne podľa pravidiel Niké, teda tak, ako by vyplatilo. Stačia 1–2 dotazy na zápas. | **zvolené** |
| 2 | Len CLV, výsledky neskôr | Rýchlejšie, ale zisk by ostal odhadom. | zamietnuté |
| 3 | Výsledky z inej služby | Nové párovanie, iné pravidlá vyhodnotenia (predĺženie, vrátené). | zamietnuté |

## Dáta, ktoré už existujú

- **`alert`**: `bookmaker_event_id` (Niké riadok), `event_id`, `market_type`, `line`,
  `outcome`, `sk_odds`, `fair_odds`, `edge`, `created_at`, `muted`, `pin_overround`.
  - `outcome` je **kanonický (Pinnacle) tip**. Tip na strane Niké je
    `detector.sk_outcome(outcome, be.swapped)`.
  - `muted` sú „tiché“ upozornenia (pravidlo vysokých kurzov).
- **`odds_change`** ukladá **len zmeny** kurzu (`observed_at`, `odds`, pri pozastavení `NULL`).
  Platná hodnota v čase *t* je posledná zmena s `observed_at ≤ t`.
- Pinnacle sa v posledných 6 h pred začiatkom sťahuje každých 45 s, živé zápasy sa
  nesťahujú. **Posledná hodnota pred `start_time` je uzatvárací kurz.**
- Férový kurz počíta `fairodds.fair_odds(odds, settings.margin_method)` zo všetkých tipov
  trhu: 1X2 tri, moneyline a počet gólov dva, pri počte gólov rovnaká čiara.
- Za 1. – 2. 12. vzniklo 53 upozornení na 50 rôznych tipov (zápas, trh, čiara, tip).

## Výsledky z Niké (recon 2. 12. 2026)

Overené v prehliadači na ukončenom zápase NHL Los Angeles – Vegas (`sportEventId` 1016365968).

1. `GET https://www.nike.sk/api-gw/nikeone/v1/boxes/sport-events?sportEventId=<id>`
   - Vracia `sportEvents`, `boxes` (obsahujú `boxId`, napr. `bi-3-318-11`) a `bets`, ale
     len hlavný trh boxu.
2. `GET https://www.nike.sk/api-gw/nikeone/v1/boxes/extended/sport-event-id?boxId=<boxId>&hideCollapsedMarkets=true&sportEventId=<id>`
   - Vracia všetky trhy zápasu, v tomto prípade 317 riadkov `bets`.
3. Každý `bet` obsahuje:
   - `marketId`, `betParams` (čiara pri počte gólov, napr. `["2.5"]`);
   - `bettingState` (`"FINISHED"` po vyhodnotení);
   - `result` `{homeScore, awayScore, scoreToShow}`;
   - `selectionGrid[0][*]`, kde každý tip má `tip` (49/88/50 ako v zberači), `name` a
     **`winState`**: `"Win"`, `"Losing"`, alebo `null`, keď sa vklad vracia (napr. čiara 1.0
     pri 1 góle).
4. Overené hodnoty:
   - 363 (1X2 v riadnom čase) pri 3:3: X = Win;
   - 324 (víťaz vrátane predĺženia): Los Angeles = Win;
   - 389 (počet gólov 0.5 / 1.0 / 1.5…): Win/Losing, pri 1.0 `null`.
5. Hlavičky stačia rovnaké ako v `collectors/nike.py` (`HEADERS`, `Content-Language: sk`).
   Pri 401/403 platí rovnaký postup ako v zberači: GET homepage a jeden nový pokus.

Mapovanie na naše trhy je rovnaké ako v `collectors/nike.py`:
- futbal: 361 (1X2), 3675 (počet gólov);
- hokej: 363 (1X2), 324 (víťaz vrátane predĺženia);
- tenis: 367 (víťaz zápasu).

Tip sa hľadá podľa `tip` (49/88/50); pri počte gólov 49 = menej, 50 = viac, a ešte podľa
`betParams[0]` = čiara.

## Návrh

### 1. Uložené vyhodnotenie (nová tabuľka `alert_eval`, 1 : 1 k `alert`)

Polia:
- `alert_id` (PK, FK na `alert`);
- `pin_fair_close`: férový uzatvárací kurz Pinnacle pre tip upozornenia;
- `sk_close`: posledný kurz Niké pred začiatkom, pre tip na strane Niké;
- `clv`;
- `sk_move`, `pin_move`, `gap_close`;
- `verdict`;
- `sk_first_move_at`: prvá zmena kurzu Niké po upozornení, alebo `NULL`;
- `closed_at`: kedy sa vyhodnotila uzatváracia časť;
- `result`: `win` | `loss` | `void` | `unknown` | `NULL` (ešte nevyhodnotené);
- `profit`;
- `result_tries`, `result_checked_at`, `settled_at`.

**Uzatváracia časť** sa počíta, keď je `now ≥ event.start_time + 5 min` (rezerva na
posledný zber). Počíta sa z DB raz a výsledok sa uloží.

Ak niečo chýba, uloží sa `NULL` a v UI sa zobrazí „–“:
- Pinnacle nemá pred začiatkom všetky tipy trhu;
- pri počte gólov čiara pred začiatkom zmizla;
- posledná hodnota je pozastavená (`NULL`).

**Vzorce** (logaritmicky, aby sa časti presne sčítali; v UI sa zobrazujú ako % zmeny):

| Veličina | Vzorec | Význam |
|---|---|---|
| `gap0` | `ln(sk_odds / fair_odds)` | rozdiel pri upozornení (≈ výhoda) |
| `sk_move` | `ln(sk_close / sk_odds)` | záporné = Niké znížilo kurz smerom k Pinnacle |
| `pin_move` | `ln(pin_fair_close / fair_odds)` | kladné = Pinnacle sa pohol smerom k Niké |
| `gap_close` | `ln(sk_close / pin_fair_close)` | rozdiel pri začiatku |
| `clv` | `sk_odds / pin_fair_close − 1` | percentá, „porazil si uzatvárací trh“ |

Platí `gap_close = gap0 + sk_move − pin_move`. Uzavretá časť je `closed = gap0 − gap_close`.

**Verdikt „kto koriguje“** (`verdict`), v tomto poradí:
1. `diverged` („rozišli sa“): `gap_close > gap0 · 1.25`.
2. `none` („nikto“): `closed < 0.25 · gap0`.
3. Podiely na uzavretej časti: Niké `n = −sk_move / closed`, Pinnacle `p = pin_move / closed`.
   - `nike` („Niké dobehlo“), ak `n ≥ 0.6`;
   - inak `pinnacle` („Pinnacle dobehol“), ak `p ≥ 0.6`;
   - inak `both` („obaja“).
4. Hranice 0.25 / 0.6 / 1.25 sú konštanty v kóde (nie v `.env`) a upraví sa podľa praxe.
   Hraničné prípady (`gap0 ≤ 0`, chýbajúce dáta) dajú `verdict = NULL`.

**Reakčný čas Niké:**
- `sk_first_move_at` = prvý `odds_change` Niké pre tento tip s `observed_at > alert.created_at`
  a `< start_time`. Zmena na `NULL` (pozastavenie) sa počíta tiež: pozastavenie je reakcia.
- Zobrazuje sa ako minúty od upozornenia.

**Výsledková časť:**
- Skúša sa, keď `now ≥ start_time + 3 h`, je ešte nevyhodnotená a od posledného pokusu
  prešlo ≥ 30 min.
- Dotazy: endpoint 1 (zistí `boxId`), potom endpoint 2. Ak je tip už v odpovedi 1, druhý
  dotaz sa neposiela.
- Nájde sa bet: `marketId` + čiara + tip na strane Niké.
  - Ak `bettingState == "FINISHED"`:
    - `winState == "Win"` → `win`, `profit = sk_odds − 1`;
    - `winState == "Losing"` → `loss`, `profit = −1`;
    - `winState == null` → `void`, `profit = 0`.
  - Iný `winState` (napr. polovičná výhra) → `unknown` + log.
  - Ak nie je FINISHED alebo trh chýba, zvýši sa `result_tries` a skúsi sa neskôr.
- Po **3 dňoch** od začiatku sa zápas vzdá: `result = unknown`.
- Zisk sa počíta z kurzu **pri upozornení** (`alert.sk_odds`).
- Všetky upozornenia toho istého zápasu sa vyhodnotia z tej istej odpovede (cache v rámci cyklu).

**Kde to beží:** v procese `app`, nová slučka v `runner.py` vedľa existujúcich, každých
5 min:
1. dopočíta uzatváracie časti (len DB);
2. pre nanajvýš 20 zápasov stiahne výsledky, sekvenčne, ≥ 0.25 s medzi dotazmi.

Chyba siete alebo parsovania sa zaloguje a pokus sa zapíše. Zber ani detektor sa nezastavia.
Slučka používa vlastné `httpx.AsyncClient` alebo zdieľaný klient z runnera; rozhodne builder
podľa existujúceho kódu.

Existujúce upozornenia (od 1. 12.) sa vyhodnotia samé pri prvom behu. Výsledky z Niké sú
dostupné aspoň pár dní; staršie skončia `unknown`.

### 2. Jedna virtuálna stávka na tip

V súhrnoch sa počíta **jedno upozornenie na kľúč** (`bookmaker_event_id`, `market_type`,
`line`, `outcome`), a to **prvé** (najnižšie `id`) v rámci filtra:
- ak sa tiché upozornenia nezahŕňajú, je to prvé hlasité;
- inak prvé vôbec.

Zoznam upozornení ukazuje vyhodnotenie pri každom riadku. Opakovania majú vlastné CLV
a zisk z vlastného kurzu, do súhrnu sa však nerátajú.

### 3. Web

**Štatistiky (`/stats`)** sa rozšíria o vyhodnotenie. Stránka ostane jedna, v menu
„Štatistiky“. Filtre: obdobie (existujúce), šport, „aj tiché“.

Hore súhrn:
- počet stávok a z toho vyhodnotených;
- priemerné CLV a podiel CLV > 0;
- zisk v jednotkách a ROI (= zisk / počet vyhodnotených výhra|prehra|vrátené);
- rozdelenie „kto koriguje“.

Tabuľky podľa **športu**, **ligy** (Pinnacle liga z `event.league`), **trhu** a **pásma
výhody** (`< 5 %`, `5–10 %`, `10–20 %`, `≥ 20 %` podľa `alert.edge`). Stĺpce:

| Stĺpec | Obsah |
|---|---|
| Stávok | počet |
| Priem. CLV | priemer zo stávok s CLV |
| CLV > 0 | podiel |
| Zisk | jednotky |
| ROI | % |
| Kto koriguje | `Niké x % · Pin y % · nikto z %` (ostatné verdikty sa zmestia do tooltipu `title`) |
| Niké reaguje | medián minút do prvej zmeny |

Ligy sa radia podľa počtu stávok. Pri malom počte (< 10) je riadok sivý.

**Upozornenia (`/alerts`, Aktuálne aj Archív):**
- V tabuľke „Posledných 24 h“ a v archíve pribudnú stĺpce **CLV** a **Výsledok**:
  výhra / prehra / vrátené / –, so ziskom.
- Riadky „Platí teraz“ sa nemenia (zápas ešte nezačal).

**Detail upozornenia (`/a/<id>`):**
- Rozbor (zobrazí sa, keď existuje `alert_eval`):
  ```
  Pri upozornení   Niké 2,40   Pinnacle férový 2,14   rozdiel +12,1 %
  Pred začiatkom   Niké 2,15   Pinnacle férový 2,12   rozdiel  +1,4 %
  → Niké dobehlo (uzavrelo 88 % rozdielu, prvá zmena po 4 min) · CLV +13,2 % · Výsledok: výhra +1,40
  ```
- Graf: séria Pinnacle bude **férový kurz** v čase namiesto kurzu s maržou, prepočítaný
  pri každej zmene ktoréhokoľvek tipu trhu. Pribudnú **zvislé čiary** pre čas upozornenia
  a začiatok zápasu (`chart.svg_lines` dostane voliteľné značky).

## Prehľad zmien v kóde (orientačne)

- `db/models.py` + migrácia `0003`: `AlertEval`.
- Nový modul `compbet/evaluation.py`:
  - čisté výpočty: vzorce, verdikt, výber kľúča;
  - uzatváracia časť z DB;
  - spracovanie výsledku z JSON.
- Nový `compbet/collectors/nike_results.py` (alebo funkcia v `nike.py`): dva dotazy a
  parsovanie `winState`.
- `runner.py`: slučka vyhodnotenia.
- `web/stats.py`, `web/queries.py`, šablóny `stats.html`, `alerts.html`,
  `alert_detail.html`, `web/chart.py`.
- Testy:
  - jednotkové pre vzorce a verdikty (každá vetva vrátane hraníc a chýbajúcich dát);
  - parsovanie fixtures z Niké (výhra, prehra, vrátené, nedokončené, chýbajúci trh, swapped);
  - DB testy uzatváracej časti;
  - webové testy stránok.

## Upresnenia po kontrole návrhu (rozhodnutia autora)

1. **Uzatvárací kurz a NULL riadky.** Zberače píšu `odds = NULL`, keď tip zmizne zo snímky.
   - Meranie na 80 kľúčoch z 1. – 2. 12.:
     - Niké nemalo pred začiatkom žiadny NULL ako poslednú hodnotu;
     - Pinnacle mal 4, ale žiadny v posledných 15 min.
   - Pravidlo (pre Pinnacle aj Niké, každý tip zvlášť):
     - **uzatvárací kurz = hodnota platná v čase `start − 1 min`**;
     - ak je tam NULL, vezme sa posledná nenulová hodnota, ale len ak jej platnosť
       skončila najviac 60 min pred začiatkom;
     - inak NULL a v UI „–“.
   - **Čerstvosť:** uzatvárací kurz sa použije len vtedy, ak daný zberač (Pinnacle,
     resp. Niké) mal úspešný beh (`collector_run`) ukončený v intervale
     `[start − 15 min, start + 5 min]`. Inak hodnota nie je čerstvá → NULL.
     - Tým je každý tip z rovnakej „snímky“. Ukladajú sa len zmeny, takže nezmenený tip
       má stále poslednú hodnotu.
   - `sk_first_move_at` počíta **len zmenu na inú nenulovú hodnotu alebo NULL**, po ktorom
     do 2 min nenasleduje návrat na rovnaký kurz.
     - Zmiznutie tipu tesne pred začiatkom (posledných 5 min) sa za reakciu nepovažuje.
2. **Strana Niké sa zmrazí.** Pri výpočte uzatváracej časti sa do `alert_eval.sk_outcome`
   uloží `sk_outcome(alert.outcome, be.swapped)` a výsledok sa hľadá podľa neho.
   - Ak v čase výpočtu `be.event_id != alert.event_id` (párovanie sa medzitým zrušilo
     alebo zmenilo):
     - uloží sa `alert_eval` so `status = 'unpaired'`;
     - nič sa nepočíta ani nesťahuje;
     - v súhrnoch sa nepočíta.
   - Raz vypočítaná uzatváracia časť sa už neprepočítava.
3. **Začiatok zápasu.**
   - Uzatváracia časť používa `event.start_time` (Pinnacle, kanonický). Počíta sa až pri
     `now ≥ event.start_time + 5 min`, teda keď sa už čas nemôže posunúť.
   - Časovače výsledkov (3 h, 3 dni) používajú `max(event.start_time, be.start_time)`.
     Pri 9 z 53 upozornení sa časy líšia.
   - Odložený zápas vyhodnotí Niké sama (zrušený → `null` → `void`).
4. **Uzatvárací kurz Pinnacle po tipoch.** Rieši bod 1: posledná hodnota každého tipu
   plus kontrola čerstvosti behu.
5. **Hokej a tenis sú jednoznačné.**
   - `alert.market_type` rozlišuje `1x2` (hokej = 363, riadny čas) a `moneyline`
     (hokej = 324 vrátane predĺženia, tenis = 367). Detektor ich nemieša.
   - Výsledok sa berie presne z `winState` daného trhu. Napr. 3:3 v hokeji → X v 363 = Win.
6. **Súhrny – výber stávky.** Prvé upozornenie na kľúč sa počíta vždy, aj keď má
   `clv = NULL`, a na opakovanie sa nepadá.
   - V priemeroch CLV a verdiktov sa NULL vynecháva.
   - Počet stávok ho zahŕňa.
7. **ROI a nevyhodnotené.**
   - ROI = zisk / počet stávok s výsledkom `win|loss|void`.
   - Súhrn ukazuje aj **„bez výsledku: N“**: `unknown` + ešte nevyhodnotené, aby nič
     nezmizlo potichu.

`alert_eval` preto dostáva aj stĺpce `sk_outcome` a `status`: `closed` | `unpaired` |
`no_data`.

## Necháva sa na builderovi

- Presné rozloženie modulov a mien, pokiaľ sedí s vyššie uvedeným rozhraním.
- Ako zdieľať HTTP klienta a session factory v runneri.
- Indexy pre dotazy na `odds_change`. Existuje `ix_odds_change_lookup`.
- Vzhľad tabuliek v rámci existujúceho CSS v `base.html`.

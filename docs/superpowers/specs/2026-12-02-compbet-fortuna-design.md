# compbet – Fortuna ako druhá stávkovka + nastavenia pripravené na admin

*Návrh · 2. 12. 2026*

## Prečo

compbet porovnáva kurzy slovenských stávkoviek s férovým kurzom Pinnacle. Upozorní, keď je
kurz stávkovky vyšší, a potom vyhodnocuje CLV, výsledky a „kto koriguje“. Dnes beží len Niké.

Fortuna je druhá veľká slovenská stávkovka. Používateľ chce:
- viac príležitostí;
- porovnanie, **ktorá stávkovka zaostáva viac**;
- všetky časové a prahové hodnoty pripravené tak, aby ich neskôr menil na **admin stránke**
  bez zásahu do kódu a bez reštartu.

Tipsport sa nepridáva. Je za ochranou proti robotom (Cloudflare challenge + ďalšie služby) a
obchádzanie ochrany je mimo rozsahu (rozhodnutie z 2. 12.).

## Ciele

1. Zberač kurzov Fortuny (futbal, hokej, tenis) s rovnakými trhmi ako Niké, zapojený do
   existujúceho zberu, párovania, detektora, Telegramu a webu.
2. Vyhodnocovanie (CLV, verdikt, výsledky, zisk) funguje aj pre Fortunu. Výsledky prichádzajú
   z výsledkového API Fortuny.
3. Štatistiky dostanú filter a tabuľku **podľa stávkovky**. Zoznam upozornení ukazuje stávkovku.
4. Všetky prevádzkové nastavenia (zber, detektor, vyhodnocovanie) sú v jednom registri s
   popisom, skupinou, jednotkou a povoleným rozsahom. Slučky si ich čítajú **v každom cykle**
   cez jedného poskytovateľa nastavení, takže neskoršia admin stránka zmení hodnoty bez reštartu.

## Mimo rozsahu

- Samotná admin stránka (formulár, ukladanie do DB, heslo). Pripravuje sa len základ.
- Tipsport.
- Akcia Fortuny „Safe bet 90:00“ (vrátenie stávky, keď sa výsledok zmení v nadstavenom
  čase). Zatiaľ sa ignoruje. Výhoda tipu sa tým mierne podhodnotí, čo je bezpečná chyba.
- Počet gólov v hokeji (rovnako ako pri Niké; nie je isté, či ide o riadny čas).
- Spoločné vyhodnocovanie výsledkov naprieč stávkovkami. Každá stávkovka sa vyhodnocuje zo
  svojho zdroja.

## Anti-ciele

- Neťažiť Fortunu tak, aby nás začala blokovať. Detail zápasu (~170 kB) sa sťahuje len pre
  futbalový počet gólov, len v blízkom okne a nie častejšie ako nastavený interval.
- Pridanie Fortuny nesmie zhoršiť Niké. Chyba alebo výpadok Fortuny nezastaví zber Niké,
  detektor ani vyhodnocovanie Niké.
- Žiadna zmena správania pri predvolených hodnotách. Po presune konštánt do nastavení musia
  všetky existujúce testy prejsť bez zmeny očakávaných hodnôt.

## Obmedzenia

- Python 3.12, SQLAlchemy 2, Alembic, PostgreSQL 16 (testy SQLite), FastAPI + Jinja2 bez
  JavaScriptu, httpx, pydantic-settings.
- Testy nikdy nevolajú živé API ani živý web. Odpovede Fortuny sa uložia ako fixtures do
  `tests/fixtures/fortuna/`.
- Nikdy nevypisovať `.env` ani tokeny.
- Beží doma v Docker Compose. Fortuna funguje z domu obyčajnými požiadavkami (overené 2. 12.).

## Prístupy

| | Prístup | Rozhodnutie |
|---|---|---|
| 1 | Nový zberač `FortunaCollector` podľa vzoru `NikeCollector`; zvyšok aplikácie je už viacstávkovkový (párovanie, detektor, web podľa `bookmaker_id`). Rozšíri sa len vyhodnocovanie výsledkov a štatistiky. | **zvolené**: jediná rozumná cesta |
| 2 | Všeobecný „konfigurovateľný“ zberač pre ľubovoľnú stávkovku | zamietnuté: API Fortuny a Niké sú úplne odlišné, abstrakcia by nič neušetrila |

**Nastavenia:**

| | Prístup | Rozhodnutie |
|---|---|---|
| A | Rozšíriť existujúce `Settings` (pydantic) o všetky hodnoty s metadátami (`Field(ge, le, description)` + skupina). Pribudne `SettingsProvider`, ktorého `current()` vráti aktuálne nastavenia. Dnes to sú `.env` + predvolené hodnoty, neskôr aj prekrytie z DB. | **zvolené** |
| B | Hneď tabuľka nastavení v DB | zamietnuté teraz: patrí k admin stránke (mimo rozsahu) |

## API Fortuny (recon 2. 12. 2026)

Hostiteľ: `https://api.ifortuna.sk/offer`.

**Hlavičky:** browser `User-Agent`, `Accept: application/json`,
`Origin: https://www.ifortuna.sk`, `Referer: https://www.ifortuna.sk/`. Bez prihlásenia a
bez cookies.

**Športy:** futbal `ufo:sprt:00`, hokej `ufo:sprt:0w`, tenis `ufo:sprt:0x`.

### Ponuka

- `GET /structure/api/v1_0/sport/{sportId}/matches?timeFilter=all&pageSize=500&page=N`
  - Vracia `{sport, categories, tournaments, fixtures[], pagingInfo}`.
  - `pagingInfo` má `pageNumber`, `pageCount`, `totalCount`, `hasNext`.
  - Overené: `pageSize` sa rešpektuje (500 → 2 strany pre 808 futbalových zápasov).
    **Parameter čísla strany treba overiť.** `pageNumber=1` bol ignorovaný. Skúsiť `page`;
    ak nefunguje, nájsť ho v sieťovej komunikácii webu (nekonečné rolovanie) alebo použiť
    `timeFilter` po dňoch (`today`, `tomorrow`, `tomorrow_1` …), ktoré sa zmestia na jednu stranu.
  - `fixtures[]`:
    - `id` (`ufo:mtch:…`), `kind` (`PREMATCH` | `LIVE`; LIVE sa preskakuje);
    - `name` („Komárno - Banská Bystrica“);
    - `participants[]` s `type` HOME/AWAY a `name`;
    - `startDatetime` (ms od epochy, UTC);
    - `tournamentId`, `totalMarketCount`, `sportradarIds`.
  - Ligu dáva `tournaments[]`: `id` → `name`, napr. „1. Slovensko“, „Priateľské zápasy - ženy“,
    „Brazília - Paulista (U20)“.

### Kurzy v prehľade (veľa zápasov naraz)

- `GET /markets/api/v1_0/fixtures/markets/overview?fixtureIds=id1,id2,…`
  - Vracia `{fixtureId: [market…]}`.
  - Market má `marketTypeId`, `name`, `specifiers`, `outcomes[]`.
  - Outcome má `name` (`1` / `0` / `2`), `longName`, `odds` (desatinné), `displayType` (`OPEN` …).
  - **Najväčší počet ID na požiadavku treba overiť.** Navrhujem dávky po 50.

| Šport | Trh | `marketTypeId` | Tipy |
|---|---|---|---|
| futbal | „Výsledok zápasu“ | `ufo:mtyp:00-00` | `1` / `0` / `2` → ONE_X_TWO |
| hokej | „Výsledok zápasu“ | `ufo:mtyp:0w-00` | `1` / `0` / `2` → ONE_X_TWO (predpoklad: riadny čas, overiť) |
| hokej | „Víťaz zápasu do rozhodnutia“ | `ufo:mtyp:0w-0d` | `1` / `2` → MONEYLINE |
| tenis | „Víťaz zápasu“ | `ufo:mtyp:0x-01` | `1` / `2` → MONEYLINE |

Ignorujú sa varianty ako `ufo:mtyp:0x-3t` „Víťaz zápasu (stávka sa vracia pri prehre 1:2)“,
dvojtipy a „bez remízy“.

### Detail zápasu (všetky trhy)

- `GET /markets/api/v1_0/fixture/{fixtureId}/markets`
  - Vracia zoznam marketov, ~170 kB na zápas.
- Futbalový počet gólov: `marketTypeId == "ufo:mtyp:00-0u"`.
  - Názov je „Počet gólov X“ a jeden market je jedna čiara.
  - Tipy „Menej ako X“ → UNDER, „Viac ako X“ → OVER.
  - Čiaru brať zo `specifiers`, ak sú vyplnené, inak z názvu.
  - Štvrtinové čiary sa vynechávajú (`is_quarter_line`), rovnako ako pri Niké.

### Výsledky

- `GET /result/api/v1_0/sport/{sportId}/tournaments?date=YYYY-MM-DD&overviewMarkets=false`
  - Turnaje s výsledkami v daný deň (`id`, `name`).
- `GET /result/api/v1_0/tournament/{tournamentId}/fixtures?date=YYYY-MM-DD&overviewMarkets=true`
  - `fixtures[]` s `id`, `participants`, `score {homeScore, awayScore}` a `note`.
  - `markets[]` pre prehľadové trhy s `fixtureId`, `marketTypeId` a `outcomes[]`, kde každý
    tip má **`result`**: `WINNING` | `LOSING`. Ďalšie hodnoty treba overiť, napr. pre vrátené.
- **Overené:** NHL 1. 12., Pittsburgh – Columbus 3:5: 1X2 „2“ = `WINNING`, ostatné `LOSING`.
- **Dátum** je pravdepodobne miestny dátum začiatku (Europe/Bratislava). Treba overiť; pri
  nenájdení skúsiť aj susedný deň.

## Návrh

### 1. Nastavenia pripravené na admin

**Register.** Všetky prevádzkové hodnoty budú polia triedy `Settings`
(`compbet/config.py`). Každé pole s:
- `description`: slovenský popis pre formulár;
- `ge` / `le`: povolený rozsah;
- `json_schema_extra={"group": …, "unit": …, "admin": True}`.

Skupiny: `zber`, `detektor`, `vyhodnotenie`.

**Neupraviteľné cez admin** (`admin: False`): `database_url`, `telegram_bot_token`,
`telegram_chat_id`, `pinnacle_api_key`, `web_base_url`.

**Funkcia `admin_fields() -> list[AdminField]`** vygeneruje z registra zoznam pre budúci
formulár: názov, popis, skupina, jednotka, typ, min, max, predvolená a aktuálna hodnota.

**Poskytovateľ.** `SettingsProvider` s `current() -> Settings`.
- Dnes vracia nastavenia z `.env` + predvolených hodnôt.
- Neskôr ich prekryje hodnotami z DB. Na to slúži metóda `apply(overrides: dict)`, ktorá
  validuje rozsahy cez pydantic a pri chybe hodí `ValueError`.
- Runner aj web dostanú jedného poskytovateľa. **Každá slučka si zavolá `current()` na
  začiatku každého cyklu**: zberače pre okná a intervaly, pipeline pre detektor, vyhodnocovanie
  pre časy a hranice.
- Objekty, ktoré si dnes `Settings` pamätajú (napr. pipeline), dostanú poskytovateľa namiesto
  hodnoty.

**Presun konštánt.** Konštanty z `compbet/evaluation.py` sa stanú poľami `Settings`.
Predvolené hodnoty zostávajú rovnaké:

| Pole | Predvolená hodnota | Rozsah |
|---|---|---|
| `eval_close_delay_minutes` | 5 | 1–60 |
| `eval_close_at_minutes` | 1 | 0–15 |
| `eval_null_fallback_minutes` | 60 | 5–240 |
| `eval_fresh_before_minutes` | 15 | 1–120 |
| `eval_fresh_after_minutes` | 5 | 0–60 |
| `eval_bounce_minutes` | 2 | 0–30 |
| `eval_ignore_last_minutes` | 5 | 0–60 |
| `eval_result_after_hours` | 3 | 1–24 |
| `eval_result_retry_minutes` | 30 | 5–360 |
| `eval_result_give_up_days` | 3 | 1–14 |
| `eval_results_per_run` | 20 | 1–200 |
| `eval_interval_seconds` | 300 | 60–3600 |
| `verdict_none_below` | 0.25 | 0–1 |
| `verdict_share` | 0.6 | 0.5–1 |
| `verdict_diverged_above` | 1.25 | 1–5 |

- Funkcie vo `evaluation.py` dostanú `settings` ako parameter (väčšina ho už má).
- Čisté funkcie (`verdict`, `moves`) dostanú hranice ako voliteľné parametre s predvolenými
  hodnotami, aby existujúce testy prešli.
- `_RUN_MAX`, `_EPS` a presnosti ostávajú konštanty (nie sú to prevádzkové nastavenia).

**Existujúce polia** dostanú rozsahy:

| Pole | Rozsah |
|---|---|
| `edge_threshold` | 0.005–0.5 |
| `realert_step` | 0–0.5 |
| `freshness_seconds` | 30–900 |
| `near_window_hours` | 1–24 |
| `far_window_hours` | 6–168 |
| `near_interval_seconds` | 15–600 |
| `far_interval_seconds` | 60–3600 |
| `stale_minutes` | 5–240 |
| `max_overround` | 0.01–0.3 |
| `high_odds_cutoff` | 2–100 |
| `high_odds_edge` | 0–1 |
| `move_drop` | 0–1 |
| `move_window_minutes` | 1–240 |
| `max_overround_move` | 0.01–0.5 |
| `margin_method` | enum: `power` \| `proportional` |

`edge_threshold_by_sport` zostáva slovník (admin ho rieši neskôr).

Okrem toho platí **vzťahová kontrola** (validátor modelu):
- `near_window_hours < far_window_hours`;
- `eval_fresh_after_minutes ≤ eval_close_delay_minutes`. Inak by sa uzatváracia časť
  počítala skôr, než by sa dala overiť čerstvosť.

**Nové polia:**

| Pole | Predvolená hodnota | Rozsah | Skupina |
|---|---|---|---|
| `nike_enabled` | true | | zber |
| `fortuna_enabled` | true | | zber |
| `fortuna_totals_window_hours` | 2 | 0–24 | zber |
| `fortuna_request_delay_seconds` | 0.25 | 0–5 | zber |

- Vypnutý zberač sa v ďalšom cykle nespustí, nič sa nemaže.
- Pri zapnutí sa rozbehne bez reštartu: slučka beží stále a v každom cykle len kontroluje
  `*_enabled`.

### 2. Zberač Fortuny

**Modul `compbet/collectors/fortuna.py`**, kód `fortuna_sk`, názov „Fortuna“. Spĺňa protokol
`Collector` (`fetch(client, now, window_hours) -> list[ScrapedEvent]`).

**Postup jedného zberu pre každý šport:**
1. Stiahne `sport/{id}/matches` (všetky strany).
2. Ponechá `PREMATCH` s `now < start ≤ now + window_hours`.
3. Stiahne prehľad kurzov v dávkach.
4. Vyrobí `ScrapedEvent`:
   - `external_id` = ID zápasu Fortuny;
   - `league` = názov turnaja;
   - `home` / `away` podľa `participants[].type`;
   - `url` = odkaz na zápas na webe. Tvar treba overiť; inak `https://www.ifortuna.sk/` +
     SEO cesta zo `sportSeoName` / `categorySeoName` / `tournamentSeoName` / `seoName`.

**Futbalový počet gólov:**
- Pre zápasy s `start ≤ now + fortuna_totals_window_hours` stiahne detail zápasu.
- Najviac raz za `fortuna_totals_interval_seconds` na zápas. Medzitým sa použijú
  naposledy stiahnuté čiary (cache v zberači).
- Tipy pozastavené / nie `OPEN` a kurzy ≤ 1 vyradia celý trh, rovnako ako pri Niké.

**Tempo a chyby:**
- Požiadavky idú sekvenčne, s odstupom `fortuna_request_delay_seconds`.
- HTTP alebo tvarová chyba → `CollectorError`, rovnaký kontrakt ako Niké. Zber sa zapíše ako
  neúspešný a slučka prejde na backoff.

**V runneri** sa zberač zaregistruje rovnako ako Niké: blízka a ďaleká slučka, vlastný zámok.

### 3. Párovanie a detektor

- **Bez zmeny algoritmu.** `match_unmatched` už beží pre každú stávkovku okrem Pinnacle a
  detektor už prechádza všetky stávkovky.
- Normalizácia názvov, slovník štátov a pravidlá pre ženy a mládež platia rovnako. Fortuna
  píše po slovensky („Priateľské zápasy - ženy“, „(U20)“). Fortuna píše mládež ako „(U20)“,
  čo `_YOUTH_NUM` už pozná.
- Aliasy sa učia pre každú stávkovku zvlášť (existujúce správanie).
- **Overiť na živých dátach po spustení:**
  - podiel automatických párov;
  - nové skratky typické pre Fortunu, ktoré sa doplnia do slovníka štátov.

### 4. Vyhodnocovanie výsledkov pre Fortunu

`settle_results` dnes rieši len `nike_sk`. Zovšeobecní sa na **zdroj výsledkov podľa
stávkovky**:
- Slovník `bookmaker_code → ResultSource`.
- `ResultSource` vie pre skupinu čakajúcich vyhodnotení jednej stávkovky vrátiť pre každé
  vyhodnotenie `win` | `loss` | `void` | `unknown` | „zatiaľ nič“.
- Spoločná logika zostáva v `settle_results`:
  - časovače (3 h, 30 min, 3 dni);
  - zaznamenanie pokusu;
  - izolácia chýb;
  - commit pred sieťovým volaním.

**Fortuna:**
1. Pre každý (šport, dátum) čakajúcich zápasov stiahne zoznam turnajov s výsledkami.
2. Pre turnaje, ktorých `name` sa zhoduje s `league_raw` čakajúceho zápasu, stiahne
   `fixtures?overviewMarkets=true`.
3. Nájde zápas podľa ID.

Vyhodnotenie tipu:
- **1X2 a víťaz zápasu:** `result` tipu (`WINNING` → win, `LOSING` → loss, ďalšie hodnoty
  podľa overenia, napr. vrátený → void, inak unknown + log).
- **Futbalový počet gólov:** zo `score`. Súčet > čiara → OVER vyhral; < čiara → UNDER vyhral;
  = čiara (celé čiary) → void. Ak má zápas `note` (napr. predĺženie, kontumácia), výsledok
  je `unknown`, lebo nie je isté, že skóre je z riadneho času.
- Zápas sa nenašiel alebo nemá skóre → „zatiaľ nič“ a skúsi sa neskôr.

Zámok Fortuny a jej tempo platia aj pre výsledkové požiadavky (ako pri Niké).

### 5. Web

- **Upozornenia:** v zozname (Platí teraz, Posledných 24 h, Archív) sa pri zápase zobrazí
  stávkovka. Filter podľa stávkovky pribudne do filtra upozornení.
- **Štatistiky:** filter stávkovky + tabuľka **„Podľa stávkovky“** s rovnakými stĺpcami ako
  ostatné.
- **Stav zberu:** Fortuna sa zobrazí automaticky (existuje tabuľka `collector_run`).
- **Telegram:** text už obsahuje názov stávkovky, takže sa nemení.

## Prehľad zmien (orientačne)

- `config.py`:
  - metadáta polí, nové polia, rozsahy;
  - `admin_fields()`;
  - `SettingsProvider`.
- `runner.py`:
  - poskytovateľ nastavení v každej slučke;
  - registrácia Fortuny;
  - `*_enabled`;
  - zdroje výsledkov.
- `evaluation.py`:
  - konštanty → nastavenia;
  - `ResultSource` (Niké, Fortuna).
- Nový `collectors/fortuna.py` + testy s fixtures.
- `web/app.py`, `web/stats.py`, `web/queries.py`, šablóny upozornení a štatistík.
- `.env.example`: ak existuje, doplniť nové polia s komentárom (bez tajomstiev).

## Upresnenia po kontrole návrhu (rozhodnutia autora; majú prednosť pred textom vyššie)

1. **Počet gólov Fortuny bez cache.**
   - Detektor posudzuje čerstvosť podľa `bookmaker_event.last_seen_at`. Znovu odoslané
     čiary z cache by sa javili ako čerstvé, hoci môžu byť 5 min staré. Výsledkom by boli
     falošné upozornenia a pokazené CLV a verdikt.
   - Vynechanie čiar zo snímky zase zapíše NULL, teda „tip zmizol“.
   - Preto:
     - detail zápasu sa sťahuje **v každom blízkom cykle**, bez cache;
     - len pre futbalové zápasy so začiatkom do `fortuna_totals_window_hours`, predvolene
       **2 h** (rozsah 0–24; 0 = počet gólov Fortuny vypnutý);
     - pole `fortuna_totals_interval_seconds` sa **nezavádza**.
   - Ďaleká slučka detaily nesťahuje vôbec.
   - Zápasy, ktoré do okna pre počet gólov nepatria, posielajú len prehľadové trhy. Počet
     gólov pre ne neexistuje, takže nevzniká žiadny NULL.
   - Pri prechode zápasu z okna von (zápas začal) sa nič nemení; zápas aj tak vypadne z
     ponuky.
2. **Výsledky podľa názvu turnaja.**
   - Turnaj sa hľadá podľa `name == league_raw`. Ponuka aj výsledky idú z toho istého
     systému Fortuny, preto sa zhoda predpokladá.
   - Ak sa v daný deň turnaj s takým názvom nenájde, zaloguje sa varovanie (raz za zápas)
     a skúsi sa neskôr. Celodenný zoznam turnajov sa neprechádza, kvôli záťaži.
   - Na živých dátach sa overí, koľko výsledkov Fortuny sa nájde.
3. **Iné hodnoty `result`** než `WINNING` / `LOSING` → `unknown` + log. Pri `unknown`
   je zisk `None` a do zisku ani ROI sa nepočíta (existujúce správanie). `note` pri
   bežných zápasoch býva prázdne (overené na NHL 1. 12.), takže pravidlo „`note` → unknown“
   sa týka len výnimiek.
4. **Kľúč verdiktu `nike` zostáva v DB.** Znamená „slovenská stávkovka“. Mení sa len text
   v UI:
   - detail: „{stávkovka} dobehla“ → „Niké dobehla“ / „Fortuna dobehla“;
   - štatistiky: „SK x % · Pin y % · nikto z %“ a v `title` „SK = stávkovka“.
   - Migrácia dát netreba.
5. **Dve upozornenia na ten istý tip z dvoch stávkoviek sú v poriadku.** Sú to dve rôzne
   miesta, kde sa dá vsadiť. V súhrne sa rátajú ako dve stávky, v tabuľke „Podľa stávkovky“
   každá pri svojej.
6. **Živá zmena nastavení platí od ďalšieho cyklu každej slučky.**
   - Zberačové slučky si v každom cykle prečítajú okno a interval (blízka:
     `near_window_hours`, `near_interval_seconds`; ďaleká: `far_*`) a `*_enabled`.
   - Health slučka si v každom kontrole prečíta `stale_minutes`. `HealthTracker` dostane
     hodnotu pri každom volaní, nie v konštruktore.
   - Jitter konštanty zostávajú v kóde.
   - Prebiehajúci spánok sa nepreruší.

## Necháva sa na builderovi

- Presné rozloženie modulov a mien, ak sedí s vyššie uvedenými rozhraniami.
- Overenie bodov označených „treba overiť“ priamo na API počas implementácie. Uloženie
  odpovedí ako fixtures (zostrihaných).
- Vzhľad nových prvkov v rámci existujúceho CSS.

# compbet – sledovanie oneskorenia kurzov slovenských stávkových kancelárií

Dátum: 2026-11-30
Stav: návrh na schválenie

## 1. Zámer a prečo

Slovenské stávkové kancelárie (Tipsport.sk, Fortuna SK, Niké) reagujú na nové
informácie (zranenie, choroba v tíme, zmena zostavy…) pomalšie ako svetová
„ostrá“ kancelária **Pinnacle**. Pinnacle pohne kurzom do pár sekúnd, slovenská
kancelária niekedy až o niekoľko minút. Počas tohto okna je kurz v slovenskej
kancelárii vyšší, než by mal byť – a na to sa oplatí staviť.

Aplikácia má:

1. **Nepretržite sťahovať kurzy** z Pinnacle a slovenských kancelárií a ukladať
   celú históriu ich zmien.
2. **Okamžite upozorniť** (Telegram), keď kurz v slovenskej kancelárii prevyšuje
   férový kurz Pinnacle (po odpočítaní marže) o viac ako nastavený prah.
3. **Vyhodnocovať** nad históriou: ktoré ligy / športy / kancelárie reagujú
   najpomalšie, ako dlho okná trvajú, a či by stávky na upozornenia boli
   dlhodobo ziskové. Toto je pôvodný cieľ používateľa – nájsť ligy, kde
   kancelária „netrafí kurz“.

Používateľ je jeden človek, ktorý stavia ručne na základe upozornení.

## 2. Ciele, nie-ciele, anti-ciele

**Ciele**
- Sťahovanie kurzov pred zápasom každých 30–60 s pre všetky ligy, ktoré ponúka
  Pinnacle aj aspoň jedna slovenská kancelária.
- Športy: futbal, hokej, tenis (ďalšie neskôr bez prerábania).
- Typy stávok: víťaz zápasu (1X2 vo futbale/hokeji, víťaz v tenise) a počet
  gólov / gamov nad–pod (over/under) na hlavných čiarach.
- Spoľahlivé párovanie zápasov naprieč kanceláriami.
- Upozornenie na mobil do pár sekúnd od zistenia.
- História všetkých zmien kurzov, výsledky zápasov, vyhodnotenie.

**Nie-ciele (teraz)**
- Automatické podávanie stávok – používateľ stavia ručne.
- Live stávky počas zápasu (pri 30–60 s intervale nemajú zmysel). *(moje
  rozhodnutie – dá sa doplniť neskôr)*
- Platené dátové zdroje – rozhodnutie používateľa: všetko zadarmo.
- Viac používateľov, prihlasovanie, verejné nasadenie.

**Anti-ciele (zlyhanie, aj keby to „fungovalo“)**
- Záplava falošných upozornení kvôli zle spárovaným zápasom alebo starým
  dátam – používateľ by upozorneniam prestal veriť.
- Zablokovanie IP adresy kanceláriou kvôli agresívnemu sťahovaniu.
- Upozornenie príde až po tom, čo kancelária kurz opravila.

## 3. Obmedzenia a fakty

- **Žiadne platené API nepokrýva Tipsport.sk, Fortuna SK ani Niké** (overené
  2026-11-30: The Odds API, odds-api.io, OddsPapi, SportsGameOdds). Slovenské
  kancelárie sa musia sťahovať z ich webov (interné JSON rozhrania, ktoré
  používa ich web / mobilná aplikácia).
- **Pinnacle zrušil verejné API 23. 7. 2025.** Kurzy sa dajú získať z ich
  verejného webu (neoficiálne „guest“ rozhranie, ktoré používa pinnacle.com).
  Môže kedykoľvek zmiznúť alebo sa zmeniť. Používateľ overil, že pinnacle.com
  je z jeho slovenského pripojenia dostupný → Pinnacle sa sťahuje priamo,
  bez VPN. Aplikácia ho len číta, nestavia sa tam. Ak by sa neskôr stal
  nedostupným, riešenie je VPN kontajner len pre zberač Pinnacle (SK
  kancelárie ostanú na slovenskej IP).
  - Záloha: The Odds API ($59–119 / mes. pri minútovom sťahovaní, Pinnacle tam
    je tiež sťahovaný z webu s možným oneskorením).
- Sťahovanie je proti podmienkam používania kancelárií – len pre osobnú
  potrebu, šetrná frekvencia, bez obchádzania ochrán agresívnymi metódami.
- Kancelárie obmedzujú účty, ktoré systematicky stavia na „oneskorené“ kurzy.
  Aplikácia to nerieši, ale vyhodnotenie by malo ukázať, či sa to oplatí aj
  pri nízkych limitoch.
- Musí bežať 24/7. Nasadenie cez Docker Compose: najprv na PC používateľa,
  neskôr bez zmien na VPS.
- **Rozsah sledovania vs. šetrnosť** *(moje rozhodnutie)*: sledujú sa zápasy
  so začiatkom do 48 h. Frekvencia podľa času do začiatku: ≤ 6 h → 30–60 s,
  6–48 h → 5–10 min. Pri konflikte vyhráva šetrnosť (nezablokovanie), nie
  úplnosť pokrytia. Požiadavky na kanceláriu sa združujú (celá liga / šport
  jednou požiadavkou, ak to rozhranie umožňuje).
- **Headless prehliadač** *(moje rozhodnutie)*: ak JSON rozhranie kancelárie
  bez prehliadača nefunguje (JS výzva typu Cloudflare), je prípustné použiť
  Playwright na získanie session/cookies, potom ďalej obyčajné HTTP.
  Nepoužívajú sa služby na lámanie captchy ani rotácia IP adries.
- **Platená záloha** *(moje rozhodnutie)*: The Odds API sa teraz
  neimplementuje. Výpadok Pinnacle = pozastaviť upozornenia + správa na
  Telegram. Zberač Pinnacle je za rovnakým rozhraním, takže adaptér sa dá
  doplniť neskôr.

## 4. Zvažované prístupy

| Prístup | Výhody | Nevýhody |
|---|---|---|
| **A) Python** (zvolené) | najlepšie knižnice na sťahovanie, fuzzy porovnávanie textov, štatistiku a grafy | možno menej známe prostredie |
| B) C# / .NET | typovosť, možno bližšie prostrediu používateľa | slabší ekosystém pre analytiku |
| C) No-code (n8n a pod.) | rýchly štart | nezvládne minútové sťahovanie, párovanie ani štatistiku – zamietnuté |

Ďalšie rozhodnutia pri dátach:
- **Zadarmo, vlastné sťahovanie všetkého** (zvolené používateľom) vs. platený
  zdroj pre Pinnacle (zamietnuté – drahé a aj tak oneskorené).

**Používateľ zvolil A) Python a bezplatné vlastné sťahovanie.**

## 5. Návrh

### 5.1 Časti systému

```
 ┌───────────── zberače (každý zvlášť, plánované) ─────────────┐
 │ pinnacle   tipsport_sk   fortuna_sk   nike_sk               │
 └───────┬─────────┬────────────┬───────────┬──────────────────┘
         ▼ normalizované snímky kurzov (spoločný formát)
 ┌──────────────────────────────┐
 │ ukladanie (len zmeny kurzov) │──► PostgreSQL
 └──────────────┬───────────────┘
                ▼
 ┌──────────────┐   ┌────────────────────┐   ┌──────────────┐
 │ párovanie    │──►│ detektor výhody    │──►│ Telegram bot │
 │ zápasov      │   │ (férový kurz, prah)│   └──────────────┘
 └──────────────┘   └────────────────────┘
 ┌──────────────┐   ┌────────────────────┐
 │ výsledky     │──►│ vyhodnotenie +     │──► webový prehľad (Streamlit)
 │ zápasov      │   │ štatistiky         │
 └──────────────┘   └────────────────────┘
```

- **Zberače:** jeden modul na kanceláriu so spoločným rozhraním
  (`fetch() -> list[normalizovaná udalosť s trhmi a kurzami]`). Pridanie /
  oprava kancelárie nezasahuje do zvyšku. Interval konfigurovateľný na
  kanceláriu (štart 30–60 s), náhodný rozptyl, rešpektovanie chýb (backoff).
  Pinnacle sa sťahuje najčastejšie – je to referencia.
- **Ukladanie:** každá snímka sa porovná s posledným známym kurzom; zapíše sa
  len zmena (+ čas „naposledy videné“ sa aktualizuje lacno). Tak je história
  malá aj po mesiacoch.
- **Párovanie zápasov:** kandidáti podľa športu a času začiatku (± tolerancia),
  potom podobnosť názvov tímov / hráčov (normalizácia diakritiky, skratiek,
  fuzzy porovnanie). Tabuľka aliasov tímov a líg sa učí:
  - vysoká istota → spárované automaticky,
  - stredná istota → čaká na ručné potvrdenie vo webovom prehľade (aj
    rýchle potvrdenie cez Telegram je v poriadku),
  - potvrdené páry sa uložia ako aliasy a nabudúce idú automaticky.
  Upozornenia sa posielajú **len** pre spárované zápasy s vysokou istotou /
  potvrdené.
- **Férový kurz:** z kurzov Pinnacle sa odstráni marža. Štart: proporcionálna
  metóda (`p_i = (1/o_i) / Σ(1/o_j)`); metóda je vymeniteľná (power / Shin)
  *(moje rozhodnutie)*. Férový kurz = `1 / p_i`.
- **Porovnávajú sa len totožné trhy** *(moje rozhodnutie)*: žiadne
  prepočty medzi rôznymi typmi stávok.
  - Hokej: 1X2 v riadnom hracom čase SK kancelárie sa porovnáva len s 1X2
    v riadnom čase na Pinnacle (ak ho Pinnacle pre ligu nemá, liga sa pre
    tento trh nesleduje). Víťaz vrátane predĺženia len s moneyline Pinnacle.
  - Over/under: len presne rovnaká čiara u oboch (napr. 2,5 ↔ 2,5).
    Štvrťové čiary Pinnacle (2,25, 2,75) sa ignorujú.
  - Tenis: víťaz zápasu ↔ moneyline; ak kancelária rieši skreč inak,
    upozornenie to uvedie (pravidlá ponechané na staviteľa).
- **Detektor výhody:** pre každý spárovaný trh a výsledok
  `výhoda = kurz_SK / férový_kurz_Pinnacle − 1`. Upozornenie, ak:
  - výhoda ≥ prah (štart 3 %, konfigurovateľné aj per šport/liga),
  - oba kurzy sú čerstvé (posledné stiahnutie < ~90 s),
  - zápas ešte nezačal,
  - pre tento výsledok sa už neposlalo upozornenie (opakuje sa len pri
    výraznom zvýšení výhody).
  Kontext v upozornení: kedy a o koľko sa pohol Pinnacle (signál „Pinnacle
  zareagoval, SK ešte nie“), odkaz na zápas v SK kancelárii.
- **Telegram bot:** jeden súkromný chat. Príklad:
  `⚽ Slovan – Trnava (Niké liga), 18:00 | Tipsport: 2 → 2,45 | Pinnacle férový 2,10 | +16,7 % | Pinnacle sa pohol pred 3 min (2,40 → 2,15)`
- **Výsledky zápasov:** po skončení zápasu sa doplní výsledok, aby sa dalo
  vyhodnotiť. Zdroj ponechaný na staviteľa (napr. stránky výsledkov
  kancelárií alebo bezplatný výsledkový zdroj).
- **Vyhodnotenie a prehľad (Streamlit):**
  - pre každé upozornenie: či kancelária kurz neskôr opravila a za ako dlho,
    **CLV** (porovnanie s posledným kurzom Pinnacle pred začiatkom – najlepší
    rýchly ukazovateľ, či šlo o skutočnú výhodu), výsledok a zisk/strata pri
    rovnakom vklade,
  - per liga / šport / kancelária: počet okien, priemerná dĺžka oneskorenia,
    priemerná výhoda, CLV, hypotetická návratnosť,
  - kalibrácia: ako dobre férové pravdepodobnosti SK kancelárie a Pinnacle
    sedia so skutočnými výsledkami (Brier / log-loss) per liga – pôvodná
    otázka „kde sa kancelária netrafí“,
  - fronta zápasov čakajúcich na ručné spárovanie.

### 5.2 Dátový model (náčrt)

- `bookmaker` – Pinnacle, Tipsport SK, Fortuna SK, Niké.
- `sport`, `league` (+ `league_alias` per kancelária).
- `team` (+ `team_alias` per kancelária) – tenisoví hráči tiež ako „team“.
- `event` – kanonický zápas: šport, liga, domáci, hostia, čas začiatku, stav,
  výsledok.
- `bookmaker_event` – zápas tak, ako ho vidí kancelária (jej ID, názvy, čas) →
  odkaz na `event` + istota spárovania + spôsob (auto / ručne).
- `market` – typ (`1x2`, `moneyline`, `total`) + čiara (napr. 2,5).
- `odds_change` – `bookmaker_event`, trh, výsledok (`home`/`draw`/`away`/
  `over`/`under`), kurz, čas zistenia. Iba zmeny.
- `alert` – čo, kedy, výhoda, kurzy v tom momente; neskôr doplnené CLV,
  výsledok, čas opravy kurzu.
- `collector_run` – každý beh zberača (kancelária, čas, úspech / chyba,
  počet udalostí) – na rozpoznanie medzier v dátach.

### 5.3 Žiadna strata dát (požiadavka používateľa)

Celá história kurzov a konečné výsledky sa ukladajú natrvalo – sú základom
spätnej analýzy „kde sa kancelária netrafí“. Nič sa automaticky nemaže.

- Ukladanie „len zmien“ je bezstratové: z postupnosti zmien sa dá presne
  zrekonštruovať kurz v ľubovoľnom okamihu. Prvý videný kurz aj posledný kurz
  pred začiatkom (záverečný kurz) sú vždy uložené.
- **Výpadky zberu sa zaznamenávajú** (`collector_run`: kancelária, čas, úspech /
  chyba, počet udalostí), aby analýza vedela rozlíšiť „kurz sa nemenil“ od
  „nemali sme dáta“.
- Nerozpoznané / nespárované zápasy sa tiež ukladajú (kurzy nezávisia od
  spárovania), takže ich možno spárovať aj spätne.
- Konečný výsledok zápasu sa ukladá k `event` (skóre, prípadne skóre po
  riadnom čase pre hokej, skreč v tenise).
- **Zálohy:** denný `pg_dump` mimo kontajnera (iný disk / cloud úložisko),
  uchovávanie aspoň 14 dní.

### 5.4 Nasadenie

Docker Compose: PostgreSQL, služba zberačov + detektora, Streamlit. Konfigurácia
(Telegram token, prahy, intervaly) v `.env` / konfiguračnom súbore. Beží 24/7
na PC používateľa, neskôr server.

- **GitHub** slúži na kód (repozitár), nie na beh – GitHub Actions nie sú
  určené na nepretržitý beh (cron min. 5 min, bez záruky presnosti).
- **Azure** je možný cieľ (VM B1s / B2s s Docker Compose, alebo Container Apps
  + Azure Database for PostgreSQL). Riziko: dátacentrové a zahraničné IP môžu
  SK kancelárie blokovať – pred presunom overiť, či zberače z Azure fungujú.

## 6. Riziká

- Zmena / zablokovanie neoficiálneho Pinnacle rozhrania → záloha The Odds API.
- Zmeny webov SK kancelárií rozbijú zberač → zberače izolované, monitoring
  „kancelária X neposlala dáta N minút“ → upozornenie na Telegram.
- Zlé párovanie → falošné upozornenia → upozorňovať len na isté páry.
- Obmedzenie účtov používateľa kanceláriami – mimo rozsahu aplikácie.

## 7. Ponechané na staviteľa

- Presné endpointy a formáty dát jednotlivých kancelárií (treba zistiť
  prieskumom ich webov / aplikácií).
- Knižnice (HTTP klient, plánovač, fuzzy matching, ORM / migrácie).
- Zdroj výsledkov zápasov.
- Presné prahy istoty párovania a tolerancia času začiatku.
- Poradie implementácie; odporúčanie: Pinnacle + jedna SK kancelária +
  ukladanie + párovanie + Telegram ako prvý funkčný celok, potom ďalšie
  kancelárie a vyhodnotenie.

# compbet – webový prehľad a pravidlo pre vysoké kurzy (návrh)

Dátum: 2026-12-01 · Nadväzuje na `2026-11-30-compbet-design.md` (milestone 1 je hotový
a beží na PC používateľa v Docker Compose).

## 1. Zámer a prečo

Používateľ dostáva na Telegram upozornenia, keď je kurz na Niké vyšší ako férový
kurz odvodený z Pinnacle. Samotná správa nestačí na rozhodnutie, či staviť. Chce:

1. **Mobil – detail upozornenia** (hlavný dôvod): po kliknutí na odkaz v
   Telegrame do pár sekúnd vidieť, **či sa oplatí staviť** – kurz Niké vs
   férový kurz, výhodu, marže oboch kancelárií, vývoj kurzov a hlavne **či sa
   Pinnacle práve hýbe a Niké ešte nie** (to je okno, ktoré chce využiť).
2. **PC – práca a kontrola**: párovanie zápasov (dnes len cez CLI, ~190
   čakajúcich), stav zberu (beží? posledné behy, chyby, počty), zoznam
   upozornení, jednoduché štatistiky.

Popri tom sa mení pravidlo upozornení pre kurzy nad 10 (sekcia 5), lebo pri
outsideroch je férový kurz neistý a výsledky veľmi náhodné.

## 2. Ciele, ne-ciele, anti-ciele

**Ciele**
- Mobilný detail upozornenia, rýchly na mobile, sám sa obnovuje.
- Odkaz na detail priamo v Telegram správe.
- PC prehľad so záložkami: Upozornenia, Párovanie, Stav zberu, Štatistiky.
- Potvrdzovanie / zamietanie párov z webu (náhrada CLI).
- Pravidlo pre kurzy nad 10.

**Ne-ciele (teraz)**
- Prístup mimo domácej siete (Tailscale / Cloudflare / port forwarding) –
  používateľ výslovne odložil; neskôr možno celé na MS Azure.
- Prihlasovanie / používatelia.
- Vyhodnotenie výsledkov, CLV, kalibrácia – prídu so zberom výsledkov
  (milestone 2); Štatistiky sú na to len pripravené.
- Podávanie stávok alebo prihlasovanie do Niké. Stávku podáva používateľ sám.

**Anti-ciele (zlyhanie, aj keby to technicky fungovalo)**
- Mobilný detail, ktorý sa načítava dlho alebo je na mobile neprehľadný.
- Detail, ktorý ukazuje „oplatí sa“ bez upozornenia, že referencia Pinnacle
  je nespoľahlivá (vysoká marža).
- Web, ktorý spomalí alebo ohrozí zber a detekciu (zber má prednosť).
- Strata dát – web nesmie nič mazať okrem toho, čo robí `reject_match`
  (aliasy daného párovania; kurzy a upozornenia ostávajú).

## 3. Obmedzenia

- Beží na PC používateľa (Windows, Docker Desktop), spolu s existujúcimi
  službami `db`, `app`, `backup`. Neskorší presun na Azure nesmie byť zablokovaný.
- Prístup len z domácej siete: PC prehliadač aj mobil na domácej Wi-Fi.
  Mimo domu Telegram správa príde, odkaz sa neotvorí – akceptované.
- Bez prihlasovania (domáca sieť). Web publikovať na porte dostupnom v LAN.
- Python 3.12, existujúci kód (SQLAlchemy modely, `matcher`, `fairodds`,
  `detector`) sa znovu používa, nie duplikuje.
- Slovenské formátovanie: desatinná čiarka, čas Europe/Bratislava.
- Bezpečnosť: Telegram token sa nesmie dostať do webu ani logov.

## 4. Prístupy (zvážené)

**Webová technológia**
- A) Streamlit (pôvodný plán) – rýchlo hotové tabuľky, ale na mobile
  ťažkopádny (celý prepočet pri kliknutí, pomalé na mobilných dátach,
  automatické obnovovanie cez doplnok, slabé vlastné URL na detail).
- **B) FastAPI + serverom renderované šablóny (Jinja2) + htmx + malá knižnica
  na graf – zvolené** (rozhodnutie asistenta, používateľ nenamietal).
  Mobilný detail presne podľa náčrtu, vlastná adresa každého upozornenia,
  jednoduché obnovovanie, ľahké nasadenie na Azure neskôr. Cena: viac kódu
  pre tabuľky na PC.

**Prístup z mobilu mimo domu**
- Tailscale (odporúčané) / Cloudflare Tunnel / port forwarding (neodporúčané).
- **Rozhodnutie používateľa: teraz neriešiť**, len domáca sieť.

## 5. Pravidlo pre kurzy nad 10 (rozhodnuté používateľom)

- Kurz SK kancelárie **≤ 10**: bez zmeny (výhoda ≥ 3 %, resp. podľa športu).
- Kurz SK kancelárie **> 10**: upozorniť len ak
  - výhoda ≥ 10 %, **alebo**
  - Pinnacle sa za posledných pár minút výrazne pohol **smerom k tomuto
    výsledku** (kurz na tento výsledok klesol) a Niké kurz od toho pohybu
    nezmenil – a zároveň platí bežná hranica výhody.
- **Ukladá sa všetko**: história kurzov ostáva kompletná; hranica mení len to,
  čo ide na Telegram. Neskôr sa z dát overí, či sa kurzy nad 10 oplácali.
- **Marža Pinnacle pri pohybe (rozhodnutie používateľa, 1A):** keď sa Pinnacle
  na daný výsledok výrazne pohne, trh sa nevyradí až do marže **12 %**
  (inak platí 7 %). Takéto upozornenie nesie varovanie, že férový kurz je
  menej presný (Telegram aj detail). Dôvod: pri prudkom pohybe po správe
  Pinnacle maržu dočasne zvýši (2026-12-01 Heerenveen – De Treffers:
  12,41 → 9,94 pri marži 11,8 %) a práve tieto chvíle chce používateľ zachytiť.
  Platí pre všetky kurzy, nielen nad 10. Hranica 12 % je konfigurovateľná.

**Upresnenia (rozhodnutia asistenta po kontrole návrhu):**
- *Výrazný pohyb*: kurz Pinnacle na daný výsledok klesol o ≥ 5 % (oproti
  hodnote spred pohybu) za posledných 15 min. Konfigurovateľné.
- *Niké stojí*: pre daný výsledok nevznikol na SK strane žiadny `odds_change`
  od času pohybu Pinnacle.
- Pohyb je v Telegram správe aj na detaile uvedený ako dôvod upozornenia.
- Hranica 10 % pre kurzy nad 10 je jedna pre všetky športy, konfigurovateľná;
  hranica kurzu 10 sa kontroluje pri každom vyhodnotení na aktuálnom SK kurze.
- **Tiché upozornenia**: výhoda nad 10, ktorá pravidlo nesplní, sa uloží ako
  upozornenie so stavom „tiché“ (nejde na Telegram, neopakuje sa odosielanie,
  na webe filtrovateľné). Ak neskôr pravidlo splní, upozornenie sa pošle hneď
  (prechod tiché → odosielané nepodlieha kroku `realert_step`). Vyžaduje
  migráciu tabuľky `alert`.

## 6. Návrh

### 6.1 Mobilný detail upozornenia (`/a/<alert_id>`)

Obsah (zhora nadol, podľa schváleného náčrtu):
- Šport, liga, čas začiatku; zápas.
- **Hlavný blok**: trh a výsledok, kurz SK, férový kurz, výhoda, ako dávno
  vzniklo upozornenie. Zobrazuje **aktuálny** stav (z posledných kurzov), nie
  len stav v čase upozornenia; ak výhoda medzitým zanikla, jasne to ukázať.
- **Blok pohybu**: ak sa Pinnacle na tento výsledok pohol a SK nie – o koľko,
  za aký čas, a ako dlho je SK kurz nezmenený.
- **Varovanie o spoľahlivosti**: ak marža Pinnacle presahuje limit (7 %),
  zreteľne upozorniť, že férový kurz je neistý.
- **Tabuľka** všetkých výsledkov trhu: SK, Pinnacle, férový; marža (súčet
  prevrátených kurzov − 1) pre SK aj Pinnacle.
- **Graf** vývoja kurzu daného výsledku (SK a Pinnacle) za posledné ~2 h.
- Tlačidlo „Otvoriť na Niké“ (URL zápasu) a „Ostatné trhy“ – stránka zápasu
  so všetkými spoločnými trhmi (SK, Pinnacle, férový, výhoda).
- Tlačidlo **„Zlé párovanie – zrušiť“** (rozhodnutie používateľa, 2A):
  vykoná `reject_match` (párovanie sa vráti medzi čakajúce, kurzy sa nemažú).
- Ak bolo párovanie medzitým zrušené / zmenené: ukázať stav v čase
  upozornenia a zreteľný oznam „párovanie zrušené“, bez prepočtu.
- Stránka sa sama obnovuje (rádovo každých 10–15 s).

### 6.2 PC prehľad

- **Upozornenia**: zoznam (najnovšie hore), filter šport / liga / tiché,
  výhoda, kurzy, stav (odoslané / neodoslané / tiché), odkaz na detail.
- **Párovanie**: čakajúce SK zápasy s kandidátmi z Pinnacle (skóre), tlačidlá
  Potvrdiť / Zamietnuť (aj „prehodené domáci/hostia“), ekvivalent CLI
  `pending`, `candidates`, `confirm`, `reject`. Navyše zoznam automaticky
  spárovaných zápasov s možnosťou párovanie zrušiť (2A).
- **Stav zberu**: pre každú kanceláriu stav, posledný beh (pred koľko),
  počet zápasov, behy a chyby za 24 h, pás behov za 24 h (OK/chyba),
  posledné chyby s textom, tabuľka posledných behov (čas, trvanie, zápasy).
- **Štatistiky**: počty upozornení podľa športu / ligy a obdobia;
  vyhodnotenie doplní milestone 2.

### 6.3 Telegram

Správa upozornenia dostane odkaz na detail
(`<WEB_BASE_URL>/a/<alert_id>`), ak je `WEB_BASE_URL` nastavená.

### 6.4 Nasadenie

Nová služba `web` v `docker-compose.yml` z rovnakého obrazu, port dostupný
v domácej sieti. Web číta z tej istej databázy; zapisuje len pri párovaní.

## 7. Ponechané na staviteľa

- Knižnica na graf, presný interval obnovovania, vzhľad (len musí byť
  čitateľný na mobile).
- Číslo portu, štruktúra URL okrem `/a/<alert_id>`.
- Indexy / migrácie potrebné pre rýchle dotazy webu.

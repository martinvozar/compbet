# compbet – záložka „Nespárované“ a slovník štátov (krátky návrh)

Dátum: 2026-12-01 · Čaká na schválenie používateľom.

## Zámer
Na webe vidno len čakajúce (`pending`) a automatické páry. Nespárované SK
zápasy (dnes ~240 budúcich) sú neviditeľné, hoci veľa z nich sú skutočné
zhody s inak napísaným názvom (MHA Martin = MHC Mountfield Martin, Frölunda =
Frolunda HC) – skóre 50–69 nestačí na „čakajúce“ (≥ 70). Používateľ ich chce
vidieť a potvrdiť; potvrdením sa systém naučí aliasy a ďalšie zápasy týchto
tímov sa spárujú samy. Reprezentácie zlyhávajú na slovenských názvoch štátov
(Slovinsko vs Slovenia, skóre 59), preto slovník štátov.

## Zistenia (živé dáta 2026-12-01)
- Futbal + hokej, najlepší kandidát 30–69 %: ~64 zápasov, väčšinou skutočné zhody.
- Tenis: 103 zo 133 nespárovaných má kandidáta pod 30 % – turnaje ITF, ktoré
  Pinnacle neponúka. Párovať nie je čo.
- Pod 30 % je kandidát zväčša iný zápas v rovnakom čase.
- Ženské a mládežnícke reprezentácie: Niké má kategóriu v názve ligy
  („Medzištátny ženy“, „Kvalifikácia ME 19 ženy“) a pri mládeži aj v názve
  tímu („Švédsko 19“); Pinnacle len v názve ligy („International - Friendlies
  Women“, „Premier League Cup U21“), tímy bez značky.

## Prístupy
- **A) Kandidáti sa počítajú pri načítaní stránky (zvolené)** – použije
  existujúce `candidates()` ako záložka Čakajúce. Bez migrácie. Cena: stránka
  môže trvať 1–3 s (≈ 100 zápasov); obmedzíme na zápasy do 7 dní.
- B) Ukladať najlepšie skóre pri každom kole párovania – rýchla stránka, ale
  migrácia a zápis navyše v zbere. Zbytočné pri jednom používateľovi.
- Slovník: **celý názov tímu = štát** (po odstránení značky kategórie) sa
  nahradí anglickým názvom. Nahrádzanie slov kdekoľvek v názve zamietnuté –
  kluby s názvom štátu/mesta by sa mohli spárovať zle.

## Návrh
1. **Záložka „Nespárované“** na stránke Párovanie (`/matching?view=unmatched`),
   s počtom v názve záložky ako ostatné.
   - Budúce SK zápasy so stavom `unmatched` začínajúce do 7 dní, ktorých
     najlepší kandidát má **≥ 40 %**; zoradené od najvyššieho skóre.
   - Pri každom 3 najlepší kandidáti so skóre, tlačidlá **Potvrdiť** a
     **Potvrdiť (otočené)** (ako Čakajúce, rovnaký `POST /be/{id}/confirm`,
     učí aliasy) a **Zamietnuť** (natrvalo, `rejected`).
   - Bez automatického obnovovania (ako ostatné záložky Párovania).
2. **Slovník štátov SK → EN** v normalizácii názvov (`normalize.py`),
   ~60 štátov vrátane viacslovných (Severné Macedónsko → north macedonia,
   Čierna Hora → montenegro, Bosna a Hercegovina, Česko/Česká republika →
   czech republic, Severné Írsko, Južná Kórea, USA…). Použije sa, len keď
   celý názov tímu (bez značky kategórie ako „19“, „ž.“) je štát; značka
   kategórie ostáva. Pinnacle názvy sa porovnávajú cez rovnakú normalizáciu.
3. **Záložka „Názvy“** (doplnené používateľom 2026-12-01): prehľad, ako sú
   tímy spárované – Pinnacle názov ↔ Niké názov, zoskupené šport → štát →
   liga. Štát = časť názvu ligy Pinnacle pred „ - “ („Germany - Cup“ →
   Germany); ligy bez štátu („NHL“, „ITF …“) pod „Medzinárodné / ostatné“.
   Zdroj: spárované zápasy (auto aj ručne, aj minulé), každá dvojica názvov
   raz za ligu. Stĺpec „ako“: rovnaký názov / naučený alias (ručne
   potvrdený) / podobnosť (auto). Filter šport (predvolený futbal) a hľadanie
   textu. Len na čítanie (mazanie aliasov z webu – neskôr, ak bude treba).
4. **Poistky bez zmeny**: prahy auto 90 / náskok 10 / čakajúce 70, tolerancia
   času, strop 75 pre rozdielnu kategóriu v názve tímu (Niké „Švédsko 19“ vs
   Pinnacle „Sweden“ → najviac čakajúce, nikdy auto).

## Ne-ciele
Prevod azbuky (Čerepovec → Cherepovets) – tieto tímy sa naučia potvrdením.
Porovnávanie kategórie podľa názvu ligy. Ručné vyhľadávanie zápasu Pinnacle
pre riadky bez kandidáta. Zmena prahov.

## Ponechané na staviteľa
Presný zoznam štátov (aspoň Európa, väčšie štáty Ameriky, Ázie a Afriky,
ktoré sa vyskytujú v dátach), vzhľad záložky.

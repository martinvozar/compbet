# compbet – lepšie využitie naučených aliasov pri párovaní (krátky návrh)

Dátum: 2026-12-01 · Schválené používateľom 2026-12-01.

## Zámer
Používateľ potvrdzuje párovania (napr. Niké „Čerepovec“ = Pinnacle „Severstal
Cherepovets“) a chce, aby si to systém pamätal a čakajúcich párov ubúdalo.
Dnes sa alias použije len vtedy, keď sú známe **oba** tímy zápasu, a čakajúce
páry sa už nikdy neprepočítajú.

## Návrh (schválený)
1. **Zhoda po stranách**: strana zápasu, ktorej názov je známy (rovnaký názov
   alebo potvrdený alias pre danú kanceláriu a šport), má skóre 100; druhá
   strana sa porovná textovo ako doteraz; skóre páru = minimum z oboch strán.
   Platí aj pre otočené poradie v tenise.
2. **Prahy bez zmeny**: auto ≥ 90 a náskok ≥ 10 pred druhým kandidátom,
   čakajúce ≥ 70, tolerancia začiatku (15 min, tenis 6 h), strop 75 pre
   kategórie (ženy / rezervy / mládež) na textovej strane.
3. **Prepočet čakajúcich**: každé kolo párovania posudzuje okrem
   nespárovaných aj čakajúce budúce zápasy (`pending`). Lepšie skóre → auto
   (zmizne zo zoznamu); kandidát sa aktualizuje; pod 70 → späť nespárované
   (`event_id` = None). `rejected`, `auto`, `manual` sa nemenia.
   Čakajúce riadky odpárované používateľom (bez udalosti) sa neprepočítavajú –
   čakajú na ručné potvrdenie.

## Zvážené a zamietnuté
- Automaticky párovať, keď sedí jeden známy tím a čas (bez ohľadu na druhý
  tím) – riskantné (tím môže mať v ten deň dva zápasy v rôznych súťažiach;
  zlé párovanie = falošné upozornenie).

## Ne-ciele
Zmena prahov, učenie aliasov bez ručného potvrdenia, zmena CLI.

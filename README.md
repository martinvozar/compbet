# compbet

Služba, ktorá 24/7 sleduje kurzy Pinnacle a Niké, ukladá históriu do PostgreSQL
a posiela upozornenia cez Telegram, keď slovenský bookmaker zaostáva za Pinnacle.
(Tipsport je odložený na ďalší míľnik.)

## Nastavenie

1. Skopíruj `.env.example` na `.env` a vyplň hodnoty.
2. Telegram bot:
   - V Telegrame napíš `@BotFather`, pošli `/newbot` a získaj **token**.
   - Napíš svojmu botovi ľubovoľnú správu.
   - Otvor `https://api.telegram.org/bot<TOKEN>/getUpdates` a nájdi `chat` -> `id`.
   - Vlož `TELEGRAM_BOT_TOKEN` a `TELEGRAM_CHAT_ID` do `.env`.
   - Bez nich sa upozornenia ukladajú do databázy, ale neodosielajú sa.
3. Voliteľne `EDGE_THRESHOLD` (predvolene `0.03` = 3 % výhoda) v `.env`.

`DATABASE_URL` v `.env` slúži pre lokálny beh (použi `127.0.0.1`, nie `localhost` - port
databázy je publikovaný iba na IPv4 loopback a `localhost` sa na Windows rieši cez IPv6, čo spôsobí
výrazné oneskorenie pripojenia); v Dockeri ho `docker-compose.yml`
prepíše na hostiteľa `db`.

## Spustenie

```
docker compose up -d --build     # spustí db, app a backup
docker compose ps
docker compose logs -f app       # logy
docker compose stop              # zastavenie (dáta ostávajú)
docker compose start             # opätovné spustenie
```

Nikdy nepoužívaj `docker compose down -v` - zmaže zozbierané dáta.
Po zmene `.env` spusti `docker compose up -d` (alebo `docker compose restart app`).

## CLI (ručné párovanie udalostí)

```
docker compose exec app python -m compbet.cli pending
docker compose exec app python -m compbet.cli candidates <bookmaker_event_id>
docker compose exec app python -m compbet.cli confirm [--swapped] <bookmaker_event_id> <event_id>
docker compose exec app python -m compbet.cli reject <bookmaker_event_id>
```

## Zálohy

Služba `backup` spraví prvú zálohu pri štarte kontajnera a potom každých 24 hodín
`pg_dump -Fc` do `./backups/compbet-RRRRMMDD.dump`; súbory staršie ako 14 dní maže.

Zálohy by nemali ležať na tom istom disku ako dáta databázy. Nastav premennú `BACKUP_DIR`
(v `.env`, napr. `BACKUP_DIR=D:/compbet-backups`) na iný disk alebo na synchronizovaný
priečinok (OneDrive a pod.); predvolene je to `./backups`. V ďalších príkazoch nahraď
`backups/` svojím adresárom.

Neúspešný dump sa zopakuje až 3-krát s odstupom 60 s. Jednorazová záloha:

```
docker compose exec backup bash /backup.sh --once
```

V Git Bash môže byť potrebné pridať `MSYS_NO_PATHCONV=1` pred príkaz
(inak Git Bash prepíše cestu `/backup.sh`).

### Obnova zo zálohy

VAROVANIE: obnova prepíše aktuálne dáta v databáze. Najprv zastav služby, ktoré
do nej zapisujú:

```
docker compose stop app backup
docker compose cp backups/compbet-RRRRMMDD.dump db:/tmp/restore.dump
docker compose exec db pg_restore -U compbet -d compbet --clean --if-exists /tmp/restore.dump
docker compose exec db rm /tmp/restore.dump
docker compose start app backup
```

Tento postup funguje v PowerShelli a cmd. V Git Bash Windows prepíše cesty začínajúce `/`
(napr. `/tmp/restore.dump`), preto pred príkazy `docker compose cp` a `docker compose exec`
pridaj `MSYS_NO_PATHCONV=1` (napr. `MSYS_NO_PATHCONV=1 docker compose exec db pg_restore ...`),
alebo použi PowerShell. V PowerShelli
nepoužívaj presmerovanie `<` ani `Get-Content` - poškodili by binárny dump.

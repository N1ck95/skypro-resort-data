# SkyPro · dati dei comprensori

Piste, impianti e rifugi dei comprensori sciistici, pronti per la navigazione offline nell'app iOS
SkyPro. Pubblicati su GitHub Pages da una GitHub Action ogni settimana. Questo repository contiene solo
la generazione dei dati: l'app non è qui.

## Perché

L'app scaricava i dati direttamente da Overpass (OpenStreetMap), che spesso è sovraccarico
("502: all query workers are busy") o ha mirror guasti. Qui i dati si preparano una volta a settimana,
in modo paziente (con pause e ritentativi), e l'app scarica un file statico già pronto: veloce e senza code.

## Fonti

- **[OpenSkiMap](https://openskimap.org)**: comprensori, piste e impianti derivati da OpenStreetMap,
  già associati al comprensorio e con la quota di ogni punto. Gli export si aggiornano ogni notte.
- **Overpass (OpenStreetMap)**: ristoranti, bar e rifugi (OpenSkiMap non li include), cercati a celle di
  0,25° solo per le nazioni in `POI_COUNTRIES` (di default le Alpi).

Licenza dei dati: [ODbL](https://opendatacommons.org/licenses/odbl/) · © OpenStreetMap contributors, OpenSkiMap.org.

## Cosa viene pubblicato

```
v1/index.json                elenco: id, nome, nazione, regione, rettangolo, km di piste, file, dimensione
v1/areas/<id>.json.deflate   un comprensorio, JSON compatto compresso DEFLATE "raw" (RFC 1951)
```

Un comprensorio:

```json
{"v":1, "id":"…", "n":"Campiglio Dolomiti di Brenta", "cc":"IT", "r":"Trento", "updated":"2026-12-08",
 "runs":  [{"n":"Spinale Direttissima", "r":"…", "d":"advanced", "c":[[46.22,10.84], …]}],
 "lifts": [{"n":"Spinale Express", "r":null, "k":"gondola", "c":[[46.22,10.82], …]}],
 "pois":  [{"n":"Rifugio Graffer", "k":"hut", "c":[46.21,10.86]}]}
```

- le piste vanno dall'alto verso il basso e gli impianti da valle a monte (orientati con la quota);
- coordinate `[lat, lon]` con 6 decimali; difficoltà `novice/easy/intermediate/advanced/expert/freeride`;
- in iOS si decomprime con `(data as NSData).decompressed(using: .zlib)`.

Sono inclusi solo i comprensori di sci alpino aperti con almeno una pista.

## Uso in locale

Serve solo Python 3.10+ (nessuna dipendenza). Scarica circa 1 GB da OpenSkiMap.

```sh
python3 scripts/build.py --out site --countries IT --no-pois   # prova veloce: solo Italia, senza rifugi
python3 scripts/build.py --out site                            # tutto, con i rifugi delle Alpi
python3 -m http.server -d site 8000                            # anteprima su http://localhost:8000
```

## Pubblicazione

1. Crea il repository su GitHub e fai il push di questa cartella.
2. In **Settings › Pages › Build and deployment** scegli **Source: GitHub Actions**.
3. Avvia la prima volta a mano: **Actions › Pubblica i dati dei comprensori › Run workflow**.
   Poi parte da sola ogni lunedì.
4. I dati sono su <https://n1ck95.github.io/skypro-resort-data/v1/index.json>: l'app usa questo
   indirizzo (`ResortDataSource.configuredURL`).

L'esecuzione automatica è ogni lunedì alle 03:17 UTC. GitHub sospende le esecuzioni pianificate dopo 60 giorni
senza attività nel repository: il job `keepalive` crea un commit vuoto quando l'ultimo ha più di 50 giorni.
Per cambiare frequenza basta modificare la riga `cron` nel workflow.

La Action pubblica il risultato come artefatto di Pages: i dati non finiscono nella cronologia git.
GitHub Pages ha un limite di 1 GB per sito: lo script avvisa se ci si avvicina.

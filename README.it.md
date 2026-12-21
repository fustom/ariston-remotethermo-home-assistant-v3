# Elco / Ariston NET remotethermo per Home Assistant

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://github.com/hacs/integration)

[🇬🇧 English](README.md) | 🇮🇹 Italiano

Integrazione Home Assistant per caldaie e pompe di calore **Ariston NET / remotethermo** (Ariston, Elco, ...), ottimizzata per i sistemi ibridi **Elco / Ariston Galevo**.

È un fork di [fustom/ariston-remotethermo-home-assistant-v3](https://github.com/fustom/ariston-remotethermo-home-assistant-v3) (upstream 0.20.7), a sua volta ispirato all'[integrazione v2 di chomupashchuk](https://github.com/chomupashchuk/ariston-remotethermo-home-assistant-v2). Comunica con la vera API cloud di Ariston (non con il sito web), si configura dall'interfaccia e crea dispositivi ed entità. Tutte le entità upstream sono mantenute; le aggiunte sono elencate qui sotto.

## Cosa aggiunge questo fork

### Sensori di consumo (Galevo)

Elettricità e gas, divisi tra riscaldamento e acqua calda sanitaria, per **oggi**, **ieri**, **ultimi 30 giorni** e **ultimo mese**, più i totali riscaldamento + acqua calda e i contatori **"dall'inizio"**.

- Il gas è mostrato in **m³ (Smc)**. Il cloud fornisce solo kWh, quindi il valore viene convertito con un fattore configurabile (*Opzioni → kWh gas per Smc*, default `10.69`, intervallo 5-15). Il valore in kWh resta disponibile nell'attributo `kwh`.
- Il cloud conserva circa 21 mesi di storico, quindi i contatori "dall'inizio" sono costruiti in locale: i mesi chiusi vengono sommati una sola volta a una base persistente e il mese corrente viene aggiunto dai valori giornalieri. Non diminuiscono mai, nemmeno dopo riavvii o lunghe interruzioni.
- I sensori vengono creati solo per i tipi di consumo effettivamente restituiti dal tuo account cloud.
- I vecchi sensori di consumo, poco accurati, vengono rimossi automaticamente all'aggiornamento.

### Sensori aggiuntivi in sola lettura

Valori letti dalle voci di menu del cloud e dai dati dell'impianto (ad esempio offset di mandata del riscaldamento, temperature extra e contatori). Le entità che il cloud non restituisce per il tuo impianto non vengono create.

### Impostazioni di menu modificabili (Galevo)

Impostazioni del menu "6.x" del sito Ariston NET, scritte tramite `dataItems/set` usando l'id del portale (es. `U_6.15.2` → `U6_15_2`):

| Entità                             | Id portale       | Tipo             |
| ---------------------------------- | ---------------- | ---------------- |
| Delta ACS da fotovoltaico          | `U6_15_2`        | number           |
| Auto inverno z1 / soglia / ritardo | `U6_3_5_0_0/1/2` | switch / numbers |
| Sanificazione / intervallo         | `U6_9_5_0/1`     | switch / number  |
| Modalità carica accumulo           | `U6_9_3`         | select           |
| Logica energy manager              | `U6_12_0`        | select           |

Vengono esposte solo le impostazioni a livello utente, mai i parametri installatore. Ogni entità ha un attributo `source`: `cloud` (valore letto dal cloud), `last written` (valore impostato da Home Assistant, ripristinato dopo un riavvio) oppure `initial (assumed)`.

> **Nota:** solo `U6_15_2` è stato verificato su un impianto reale. Gli altri id e i limiti dei campi numerici sono ipotesi prudenti. Segnala pure qualsiasi comportamento anomalo.

### Robustezza

- La libreria ariston usa il **resolver DNS di sistema**, evitando gli errori c-ares "Timeout while contacting DNS servers".
- Gli errori del cloud (HTTP 500, timeout) rendono non disponibile il coordinator coinvolto e vengono ritentati, invece di generare traceback o bloccare le altre entità.

## Installazione

### HACS (repository personalizzato)

1. HACS → ⋮ → *Repository personalizzati* → aggiungi `https://github.com/superkekko/Elco-Remotethermo-HomeAssistant`, categoria *Integrazione*.
2. Installa **Ariston** e riavvia Home Assistant.
3. *Impostazioni → Dispositivi e servizi → Aggiungi integrazione → Ariston*.

### Manuale

Copia `custom_components/ariston` nella cartella `config/custom_components`, riavvia e aggiungi l'integrazione dall'interfaccia.

> Se usi l'integrazione originale, rimuovila prima: entrambe usano il dominio `ariston`.

## Compatibilità

L'upstream è stato testato su Ariston Alteas One 24, Velis Evo, Velis Lux e Lydos Hybrid. Le aggiunte di questo fork sono state sviluppate e verificate su un **Galevo ibrido** Elco / Ariston. Gli altri sistemi mantengono il comportamento upstream; sentiti libero di aprire una issue o una pull request.

## Sviluppo

La suite di test usa le fixture pytest di Home Assistant e richiede almeno il 90% di copertura. Gira su Python 3.14.2, come la CI.

```bash
python -m pip install --require-hashes --only-binary=:all: -r requirements_test.txt
python -m pytest
```

Per aggiornare le dipendenze di test, modifica `requirements_test.in` e rigenera il lock con hash:

```bash
uv pip compile requirements_test.in --python 3.14.2 --python-version 3.14.2 --universal --generate-hashes --upgrade --output-file requirements_test.txt
```

## Crediti

[fustom](https://github.com/fustom) per l'integrazione upstream e la libreria API ottenuta con reverse engineering, [chomupashchuk](https://github.com/chomupashchuk) per il lavoro originale della v2.

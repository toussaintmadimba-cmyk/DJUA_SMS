# Spécification backend / dashboard — état des composants (D2C)

Destinataires : équipe backend DJUA. Le format est défini dans `docs/sms_protocol_d2c.md`. **Aujourd'hui, le backend s'abonne à `djua/test/+/#` mais ne reconnaît que `telemetry`, `geofence` et `geofence/events` : les D2C seront reçus puis ignorés tant que ce qui suit n'est pas implémenté.**

## 1. Réception

### MQTT

- Topic : `<prefix>/<kit_id>/components/events` (préfixe actuel : `djua/test`), QoS 1, non retenu.
- Livraison at-least-once : le même message peut arriver deux fois. Déduplication par `message_id`.

### HTTP

- `POST`, corps JSON identique au payload MQTT.
- URL : `HTTP_COMPONENTS_URL` si configurée, sinon `HTTP_BACKEND_URL` (aujourd'hui `/api/iot/<kit_id>/telemetry`). Dans ce cas, le backend doit distinguer le D2C de la télémétrie par **`"protocol": "D2C"`** ou par l'en-tête **`X-DJUA-Topic`** (qui se termine par `/components/events`).
- En-têtes : `Content-Type: application/json`, `X-DJUA-Topic`, `Idempotency-Key` (= `message_id`, ex. `D2:DJUA-KIN-000001:9IX`), plus les en-têtes d'authentification configurés.
- Répondre **2xx seulement une fois le message durablement pris en compte**. Toute autre réponse provoque des retries avec backoff : 5xx, 408 et 429 rapides, les autres 4xx au délai maximal.
- Une même `Idempotency-Key` reçue deux fois doit renvoyer 2xx **sans** créer de second événement.

## 2. Modèle

```text
component_events(kit_id, message_id UNIQUE, sequence, detected_at, received_at,
                 boot, component, present, changed, fault_code, csq, auth_status)
component_state(kit_id, component, present, fault_code, since, last_message_sequence, last_detected_at)
```

- `detected_at` = `timestamp` du JSON (heure du **boîtier** au moment de la détection). S'il est absent (`validity.rtc` = false), utilisez `gateway_received_at` et marquez l'heure comme approximative.
- Un D2C donne 7 lignes `component_events` (une par composant), avec `changed` = true pour les composants concernés.

## 3. Table « État des composants requis »

| Composant JSON | Connecté | Actif | OK | Déconnecté |
| --- | --- | --- | --- | --- |
| `battery` | `present` | tension D2T2 récente valide | aucun défaut | `present=false` ; `fault`=RANGE → « tension critique », IO/TIMEOUT → « capteur muet » |
| `solar` | `present` | voir §4 (jour/nuit) | aucun défaut | `present=false` = capteur muet (jamais « nuit ») |
| `ac` | `present` | puissance AC D2T2 > 0 | aucun défaut | `fault=NONE` → coupure de la sortie onduleur ; sinon PZEM en panne |
| `dc_loads` | `present` | puissance DC D2T2 > 0 | aucun défaut | aucune voie mesurée |
| `gps` | `present` | position D2T2 valide | aucun défaut | pas de fix depuis 120 s |
| `rtc` | `present` | — | — | horloge invalide (horodatages approximatifs) |
| `gsm` | `present` | D2T2 reçues dans les délais (§7) | `csq` ≥ 10 | coupure réseau (connue après coup, §6) |
| **onduleur** | **inféré, §5** | | | |

`csq` : 0 à 31 (≈ −113 + 2×csq dBm), `null` = inconnu. Ce n'est **pas** le signal de la passerelle.

## 4. Solaire jour/nuit

Le firmware ne déclare jamais le solaire perdu sur un 0 V. Règle serveur :

1. calculer lever et coucher du soleil à la position du kit (dernière position GPS valide, sinon position d'installation) et à la date du jour ;
2. de jour, plus d'une heure après le lever et avant le coucher : puissance solaire D2T2 ≈ 0 pendant N intervalles consécutifs → alerte « production solaire nulle en journée » (panneau débranché, ombre, régulateur) ;
3. de nuit : 0 W est normal, aucun état d'alerte.

## 5. Onduleur (inféré, jamais « sain » sans capteur)

L'onduleur n'a pas de capteur. Son entrée vient de la batterie surveillée et l'entrée AC du PZEM est prise sur sa sortie.

| Batterie | AC | État onduleur affiché |
| --- | --- | --- |
| présente | présente | « Fonctionnement probable » (jamais « OK ») |
| présente | absente avec `fault=NONE` | « Onduleur arrêté ou en défaut probable » |
| absente | absente | « Non alimenté (cause probable : batterie) » |
| — | absente avec défaut PZEM | « Inconnu (capteur AC en panne) » |

Rapprochement : si la batterie et l'AC sont perdues à **moins de ~60 s** d'intervalle (`detected_at`), dans le même D2C ou dans deux D2C successifs, la cause probable est la **batterie**. Créez une seule alerte racine « batterie » avec l'AC en conséquence.

## 6. Durées et ordre des messages

- Durée de panne d'un composant = `detected_at` du D2C « retrouvé » − `detected_at` du D2C « perdu ».
- **GSM** : le D2C « GSM perdu » arrive **après** le retour du réseau, avec son heure de détection d'origine, suivi du D2C « GSM retrouvé ». La coupure se reconstruit donc après coup.
- **Ordre** : trier par `sequence` (croissante, partagée avec D2T/D2T2/D2E) ou par `detected_at`. Un D2C arrivé en retard (séquence plus petite que la dernière appliquée) est **ajouté à l'historique sans rétrograder** l'état courant de `component_state`.
- `STATE` porte l'état complet : le dernier D2C (plus grande séquence) suffit à corriger un état si un message s'est perdu.
- `boot: true` : le boîtier a redémarré. Tous les composants reprennent l'état donné, sans fermer de panne en cours si le composant est toujours absent.

## 7. Chien de garde « boîtier silencieux »

Il n'y a pas de battement D2C : la vie du boîtier se mesure aux **D2T2**.

- intervalle attendu par kit = `interval_seconds` des dernières D2T2 (30 s en test, valeur de production à configurer par kit) ;
- alerte « boîtier silencieux » si aucun D2T2 n'est reçu pendant K intervalles (K = 3 recommandé, plus la latence SMS observée) ;
- l'alerte se ferme à la réception d'un D2T2 ou d'un D2C. Les D2C reçus ensuite peuvent expliquer la cause (GSM perdu, etc.).

## 8. Points ouverts

- route HTTP et authentification réelles du backend : à confirmer avant de renseigner `HTTP_COMPONENTS_URL` ;
- seuils exacts (K, durée « solaire nul en journée », seuil `csq`) : à valider sur le terrain.

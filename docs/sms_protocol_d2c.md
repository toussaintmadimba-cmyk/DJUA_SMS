# Protocole SMS D2C — changement d'état des composants

D2C (« Component state Change ») indique **quand un composant du kit disparaît et quand il revient**. C'est un nouveau format : D1, D2T, D2T2 et D2E ne changent pas.

Chaîne complète :

```text
ESP32 (iot_box) -> SMS D2C -> SIM868 -> DJUA_SMS (Pi 5) -> SQLite -> outbox -> MQTT et/ou HTTP -> backend
```

Vecteurs de conformité partagés : `tests/vectors/d2c_conformance.json` (copie identique dans `iot_box/tests/d2c/`).

## 1. Forme filaire

```text
D2C,DEV,SEQ,RTC,UPTIME,CHG,STATE,FAULTS,CSQ,FLAGS,AUTH
```

11 champs séparés par des virgules, sans espace, au plus 160 septets GSM-7, alphabet `A-Z a-z 0-9 , - _`.

| Champ | Encodage | Règle |
| --- | --- | --- |
| `D2C` | littéral | protocole |
| `DEV` | `[A-Z0-9-]{1,32}` | identifiant du kit |
| `SEQ` | base 36 canonique | 1 à 2³²−1 ; séquence durable **partagée** avec D2T, D2T2 et D2E |
| `RTC` | base 36, ou `-` | epoch UTC de la **détection** ; `-` si et seulement si `FLAGS` bit 0 = 0 |
| `UPTIME` | base 36 | `millis()` du boîtier au même instant |
| `CHG` | 2 caractères base 36 | masque des composants qui viennent de changer, ≤ 127 |
| `STATE` | 2 caractères base 36 | état de **tous** les composants, 1 = présent, ≤ 127 |
| `FAULTS` | base 36 canonique | 5 quartets de défaut, ≤ `0xFFFFF` |
| `CSQ` | base 36 | `AT+CSQ` du modem **du boîtier** : 0 à 31, ou 99 = inconnu |
| `FLAGS` | 2 caractères base 36 | bit 0 = RTC valide ; bit 1 = état initial après démarrage ; autres bits = 0 |
| `AUTH` | 11 caractères Base64URL, ou `-` | HMAC-SHA256 tronqué à 8 octets, calculé sur tout ce qui précède la dernière virgule |

Base 36 : chiffres puis lettres **majuscules**, sans zéro de tête, sauf pour les champs à largeur fixe de 2 caractères.

## 2. Bits des composants (`CHG` et `STATE`)

| Bit | Composant | Présent signifie |
| --- | --- | --- |
| 0 | Batterie | INA228 batterie répond et tension ≥ `BATTERY_MIN_VALID_V` |
| 1 | Solaire | INA228 solaire répond. **0 V la nuit reste présent.** |
| 2 | AC (sortie onduleur) | PZEM répond et tension ≥ `AC_LOST_VOLTAGE_V` (50 V par défaut) |
| 3 | Charges DC | au moins une voie DC1/DC2/DC3/TV mesurée |
| 4 | GPS | position valide dans les `GPS_LOST_AFTER_MS` (120 s) |
| 5 | RTC | DS1302 valide et en marche |
| 6 | GSM | modem du boîtier enregistré sur le réseau |

L'onduleur n'a pas de bit : il n'a pas de capteur. Le serveur le déduit de l'AC et de la batterie (voir `docs/backend_spec_d2c.md`).

## 3. Quartets de défaut (`FAULTS`)

`FAULTS = BAT | SOL << 4 | AC << 8 | DC << 12 | GPS << 16`. RTC et GSM n'ont pas de quartet.

| Code | Nom | Sens |
| --- | --- | --- |
| 0 | `NONE` | aucun défaut |
| 1 | `DISABLED` | composant non installé / désactivé dans le firmware |
| 2 | `CONFIGURATION` | configuration capteur invalide |
| 3 | `ADDRESS_CONFLICT` | conflit d'adresse I²C |
| 4 | `IO` | capteur muet sur le bus |
| 5 | `WRONG_DEVICE` | mauvais composant à cette adresse |
| 6 | `NOT_READY` | conversion non prête |
| 7 | `OVERFLOW` | dépassement de mesure |
| 8 | `RANGE` | hors plage (ex. batterie sous le seuil) |
| 9 | `TIMEOUT` | délai dépassé ; pour le GPS : pas de fix |
| 10 | `CRC` | trame capteur corrompue |
| 11 | `PROTOCOL` | réponse capteur incohérente |
| 12 | `COUNTER_RESET` | compteur d'énergie réinitialisé |

Règles :

- un composant **présent** a toujours un quartet à 0 ;
- le quartet GPS ne peut valoir que 0, 1 ou 9 ;
- 13, 14 et 15 sont réservés et rejetés ;
- **AC absente avec un défaut 0** = le PZEM répond mais la tension est sous 50 V : vraie coupure de la sortie onduleur, pas panne de capteur.

## 4. Trame initiale et trames de changement

- `FLAGS` bit 1 = 1 : trame initiale après démarrage, `CHG` = 0, `STATE` complet.
- `FLAGS` bit 1 = 0 : changement, `CHG` ≠ 0.
- Toute autre combinaison est rejetée (`FLAG_DEPENDENCY`).

Comme `STATE` porte toujours l'état complet, **le dernier D2C reçu suffit** à connaître l'état du kit, même si un message précédent s'est perdu.

Il n'y a pas de battement périodique : la télémétrie D2T2 régulière prouve déjà que le boîtier est vivant.

## 5. Exemples (clé de test publique 00..1F)

```text
D2C,DJUA-KIN-000001,9IX,T70400,255S0,05,3E,8,I,01,cm7X9uxsaME     (61 septets)
```

Batterie et AC perdues (`CHG` = `05`), batterie hors plage (défaut 8), AC sans défaut capteur, CSQ 18, détection le 2025-12-09 à 13:00:00 GMT+1.

```text
D2C,DJUA-KIN-000001,9HO,T702RK,N5C,00,33,CN40,2R,03,4HbinyT6RV0  (63 septets)
```

Trame initiale : tout présent sauf le GPS (pas de fix, défaut 9), CSQ inconnu.

Pire cas (identifiant de 32 caractères, toutes les valeurs au maximum) : **89 septets**, donc toujours un seul SMS.

## 6. Validation et codes d'erreur passerelle

| Cas | Code |
| --- | --- |
| nombre de champs ≠ 11 | `FIELD_COUNT` |
| caractère hors alphabet / espace | `D2_CHARSET` / `UNEXPECTED_WHITESPACE` |
| base 36 minuscule ou invalide | `INVALID_BASE36` |
| zéro de tête, largeur fixe non respectée | `NON_CANONICAL_BASE36` |
| valeur hors plage (SEQ = 0, CSQ 32..98, quartet ≥ 13, GPS ∉ {0,1,9}…) | `OUT_OF_RANGE` |
| bits réservés de `FLAGS` | `INVALID_FLAGS` |
| `RTC` incohérent avec `FLAGS` bit 0, composant présent avec défaut | `FLAG_VALUE_MISMATCH` |
| trame initiale avec `CHG` ≠ 0, ou changement avec `CHG` = 0 | `FLAG_DEPENDENCY` |
| `AUTH` mal formé | `INVALID_AUTH` |
| HMAC faux / absent en production / expéditeur non lié | `AUTH_INVALID` / `AUTH_REQUIRED` / `SENDER_*` |

Sécurité : exactement celle de D2T/D2T2/D2E (`verify_d2_security`). En production, `AUTH` = `-` est refusé et l'expéditeur E.164 doit être lié au `device_id`.

## 7. Topic, JSON et idempotence

- Topic : `<MQTT_TOPIC_PREFIX>/<kit_id>/components/events`.
- `message_id` : `D2:<kit_id>:<SEQ base 36>`, comme les autres trames D2.
- Une réémission identique donne `DUPLICATE_LOGICAL` (une seule outbox). Le même `message_id` avec un contenu différent donne `MESSAGE_ID_CONFLICT`.
- Aucune migration SQLite : `protocol_version` vaut `D2C`.

```json
{
  "protocol": "D2C",
  "message_id": "D2:DJUA-KIN-000001:9IX",
  "sequence": 12345,
  "kit_id": "DJUA-KIN-000001",
  "uptime_ms": 3600000,
  "gateway_received_at": "2025-12-09T12:00:07+00:00",
  "timestamp": "2025-12-09T13:00:00+01:00",
  "timezone": "GMT+1",
  "boot": false,
  "components": {
    "battery": {"present": false, "changed": true, "fault_code": 8, "fault": "RANGE"},
    "solar": {"present": true, "changed": false, "fault_code": 0, "fault": "NONE"},
    "ac": {"present": false, "changed": true, "fault_code": 0, "fault": "NONE"},
    "dc_loads": {"present": true, "changed": false, "fault_code": 0, "fault": "NONE"},
    "gps": {"present": true, "changed": false, "fault_code": 0, "fault": "NONE"},
    "rtc": {"present": true, "changed": false},
    "gsm": {"present": true, "changed": false}
  },
  "gsm_signal": {"csq": 18},
  "validity": {"rtc": true},
  "auth_status": "VERIFIED"
}
```

- `timestamp` est l'heure de **détection** du boîtier, pas l'heure de réception. Il est absent si la RTC est invalide (`validity.rtc` = false).
- `gsm_signal.csq` vaut `null` quand le boîtier ne connaît pas son signal.
- `kit_id` est toujours présent : le worker HTTP en tire le device_id.

## 8. Transport

- **MQTT** : publié tel quel par l'outbox (QoS 1, PUBACK, at-least-once). Aucun code MQTT spécifique.
- **HTTP** : traité comme `/geofence/events`. Il passe avant la télémétrie dans le lot, utilise `HTTP_COMPONENTS_URL` (vide = `HTTP_BACKEND_URL`, même substitution du device_id), avec les en-têtes `X-DJUA-Topic` et `Idempotency-Key` (= `message_id`). Voir `docs/http_transport.md`.

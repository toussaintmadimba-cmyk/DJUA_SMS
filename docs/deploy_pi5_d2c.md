# Déploiement D2C sur la Raspberry Pi 5

Procédure manuelle, à exécuter par l'opérateur sur la Pi. Elle ne demande **aucune migration SQLite** : D2C réutilise les tables existantes. Les commandes supposent que le dépôt est cloné dans `~/DJUA_SMS` et que le service s'appelle `djua-sms-gateway` (`deploy/pi5/djua-sms-gateway.service`). Adaptez le chemin si besoin.

## 0. Avant de commencer

- Notez la version actuelle, pour pouvoir revenir en arrière :

  ```bash
  cd ~/DJUA_SMS && git rev-parse HEAD | tee ~/djua_avant_d2c.txt
  ```

- Les fichiers `config/gateway.env` ne sont plus suivis par Git (commit `fb9e962`). **Un `git pull` qui contient ce commit supprimera `config/gateway.env` sur la Pi.** Sauvegardez-le d'abord (étape 2).

## 1. Arrêter le service

```bash
sudo systemctl stop djua-sms-gateway
systemctl is-active djua-sms-gateway    # doit afficher : inactive
```

Les SMS qui arrivent pendant l'arrêt restent dans la carte SIM du SIM868. Ils seront relus au redémarrage (recovery `CMGL`).

## 2. Sauvegarder la base et la configuration

```bash
cd ~/DJUA_SMS
STAMP=$(date +%Y%m%d-%H%M%S)
mkdir -p ~/djua_backups/$STAMP
cp -a data ~/djua_backups/$STAMP/data            # base SQLite (DATABASE_PATH, par défaut data/djua_sms_gateway.db)
cp -a config/gateway.env ~/djua_backups/$STAMP/   # vraie configuration, avec les clés
ls -la ~/djua_backups/$STAMP
```

Si `DATABASE_PATH` pointe ailleurs que `data/`, sauvegardez aussi ce fichier ainsi que ses compagnons `-wal` et `-shm`.

## 3. Mettre à jour le code

```bash
cd ~/DJUA_SMS
git fetch origin
git switch TEST && git pull --ff-only     # ou la branche/le tag validé
cp -a ~/djua_backups/$STAMP/gateway.env config/gateway.env   # restaure la config si le pull l'a supprimée
git log -1 --oneline
```

## 4. (Optionnel) URL HTTP dédiée aux composants

Seulement si `BACKEND_TRANSPORT` vaut `http` ou `both`, et une fois la route backend confirmée. Ajoutez vous-même dans `config/gateway.env` :

```bash
HTTP_COMPONENTS_URL=https://<backend>/api/iot/{device_id}/components
```

Vide ou absente : les D2C partent vers `HTTP_BACKEND_URL` (même substitution du device_id). Le backend doit alors les reconnaître par `"protocol": "D2C"` ou par l'en-tête `X-DJUA-Topic`.

Vérifiez la configuration sans démarrer :

```bash
PYTHONPATH=src:. .venv/bin/python scripts/run_gateway.py --config config/gateway.env --check-config
```

## 5. Redémarrer et vérifier

```bash
sudo systemctl start djua-sms-gateway
systemctl status djua-sms-gateway --no-pager
journalctl -u djua-sms-gateway -f
```

Messages attendus à l'arrivée d'un D2C :

| Journal | Sens |
| --- | --- |
| `SMS_STORED sms_id=…` | SMS brut durablement en SQLite |
| `MQTT_OUTBOX_CREATED … protocol=D2C` | D2C accepté, mis en outbox |
| `HTTP_OUTBOX_PUBLISHED …` / PUBACK MQTT | livré au backend |
| `SMS_D2C_INVALID … code=…` | trame mal formée (voir `docs/sms_protocol_d2c.md` §6) |
| `SMS_D2C_SECURITY_REJECTED … code=AUTH_INVALID` | clé HMAC différente entre boîtier et passerelle |
| `SMS_D2C_SECURITY_REJECTED … code=SENDER_DEVICE_MISMATCH` | numéro SIM du boîtier non lié dans `D2_SENDER_BINDINGS_JSON` |
| `SMS_D2C_DUPLICATE_MESSAGE_ID` | réémission identique, ignorée (normal) |

Pour provoquer un D2C : débranchez puis rebranchez un capteur (par exemple le PZEM). Comptez environ 30 s de détection, puis l'envoi SMS ; le retour est annoncé au plus tôt 300 s après la perte. Au redémarrage du boîtier, une trame initiale (`"boot": true`) part après le premier cycle.

Contrôle en base (lecture seule) :

```bash
sqlite3 -readonly data/djua_sms_gateway.db \
  "SELECT id, status, protocol_version, message_id, security_status FROM inbound_sms WHERE protocol_version='D2C' ORDER BY id DESC LIMIT 5;"
```

## 6. Retour arrière

D2C n'a modifié ni le schéma ni les lignes existantes : revenir au code précédent suffit.

```bash
sudo systemctl stop djua-sms-gateway
cd ~/DJUA_SMS
git switch --detach "$(cat ~/djua_avant_d2c.txt)"
cp -a ~/djua_backups/<STAMP>/gateway.env config/gateway.env
sudo systemctl start djua-sms-gateway
```

Après un retour arrière, un D2C reçu par la passerelle sera marqué `INVALID` avec `UNSUPPORTED_PROTOCOL` : il est conservé en SQLite mais n'est pas transmis. Ne restaurez la base sauvegardée (`~/djua_backups/<STAMP>/data`) qu'en cas de corruption avérée : vous perdriez les messages reçus depuis la sauvegarde.

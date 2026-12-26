# Runbook d'exploitation privé QServe

- Version : 0.6
- Date : 26 décembre 2026
- Statut : à qualifier et approuver par la DSI/AQ avant production

## 1. Limites de sécurité

Le Compose fourni ne publie que `127.0.0.1:8443`. PostgreSQL est sur le réseau interne `core` ; API et frontend sont sur `edge` sans route sortante. Seul le proxy rejoint `access` pour permettre la publication loopback. Ne pas exposer ce port sur Internet, ne pas créer de tunnel et ne pas élargir le bind sans changement approuvé et revue de sécurité.

L'accès utilisateurs doit passer par le reverse proxy interne de l'entreprise vers `127.0.0.1:8443`, avec DNS interne `qserve.internal`, TLS et restriction réseau. Les présents fichiers ne créent ni ce reverse proxy d'entreprise, ni la supervision, ni la PKI.

## 2. Prérequis et secrets

- Docker avec Compose v2, PostgreSQL 16, reverse proxy et autorité de certificats internes approuvés.
- Fichiers hors Git pour la clé Ed25519, la clé de chiffrement MFA, le bootstrap initial et le couple TLS.
- Mots de passe fournis par le gestionnaire de secrets ; ne jamais les mettre dans l'historique shell, les images, les journaux ou ce dépôt.
- Valeurs de disponibilité, RPO, RTO, rétention et support approuvées séparément. Aucune valeur n'est inventée dans `.env.example`.

Depuis `deploy/`, copier `.env.example` vers `.env`, remplacer les valeurs par les références approuvées et restreindre les permissions. Vérifier que `QSERVE_PUBLIC_BASE_URL` et les origins CORS correspondent au DNS interne réel.

## 3. Build, migration et premier administrateur

```bash
cd deploy
docker compose --env-file .env build
docker compose --env-file .env up -d db
docker compose --env-file .env up --build migrate
docker compose --env-file .env --profile setup up --build bootstrap
docker compose --env-file .env up -d --build api frontend proxy
```

Le bootstrap est idempotent et utilise `QSERVE_BOOTSTRAP_ADMIN_USERNAME`. Il ne crée plus le schéma : les migrations Alembic `0001` à `0012_alert_thresholds` doivent avoir réussi. `auto_create_tables` vaut `false` par défaut et Compose le force à `false` ; ne pas contourner les migrations. La migration `0009` refuse les tâches dupliquées et impose leur remédiation contrôlée avant de poser la contrainte d'unicité. Les migrations `0011_asset_policy` et `0012_alert_thresholds` ajoutent respectivement périodicité/risque puis les seuils JSON 90/30/7. Les identifiants Alembic doivent rester ≤32 caractères, limite de `alembic_version.version_num`. Changer ensuite le mot de passe initial selon la procédure DSI et révoquer les accès de bootstrap inutiles. Le secret bootstrap ne doit pas rester actif sur les workers.

Contrôle loopback avec le certificat interne :

```bash
curl --cacert /chemin/interne/ca.crt \
  --resolve qserve.internal:8443:127.0.0.1 \
  https://qserve.internal:8443/healthz
```

## 4. Dimensionnement PostgreSQL

Chaque worker exige au moins 40 connexions par défaut, car AnyIO possède 40 threads. La formule à faire valider est :

```text
UVICORN_WORKERS × (QSERVE_DATABASE_POOL_SIZE + QSERVE_DATABASE_MAX_OVERFLOW)
  + connexions migration/maintenance/administration <= max_connections PostgreSQL
```

La valeur Compose par défaut est `2 × (20 + 20) = 80`, à comparer au `max_connections=100` de PostgreSQL en réservant 20 connexions. Le démarrage refuse un pool par worker inférieur aux threads. Ne pas augmenter ces valeurs sans test de charge et revue DSI. Le test H-MAX documenté utilise un worker ; le multi-worker reste à qualifier.

## 5. Fenêtre de maintenance et backup cohérent

Le mode maintenance bloque les écritures, sauf login/refresh, backup/archive et restauration. **Tout backup l'exige.** Ne pas utiliser d'ancienne commande planifiée copiant les fichiers à chaud.

1. Approuver la fenêtre, les utilisateurs impactés et le responsable.
2. Dans `deploy/.env`, poser `QSERVE_MAINTENANCE_MODE=true`, puis recréer l'API : `docker compose --env-file .env up -d api`.
3. Vérifier qu'une écriture métier retourne 503 et qu'une lecture reste disponible.
4. Créer le backup depuis Operations ou l'API d'administration. Vérifier son UUID et son SHA-256.
5. Vérifier l'archive avec `python -m app.cli verify --id <UUID>` dans un conteneur jetable correctement configuré.
6. Copier l'archive vers le stockage interne séparé/immuable approuvé et enregistrer l'empreinte. Une copie sur le même volume n'est pas une protection contre la perte du volume.
7. Remettre `QSERVE_MAINTENANCE_MODE=false`, recréer l'API et vérifier les écritures.

**Les archives ZIP sont signées, mais ne sont pas chiffrées.** Leur confidentialité dépend du stockage privé/immuable, du TLS, du RBAC, de la gestion des clés et des procédures d'accès. Les entrées ZIP chiffrées sont refusées ; si un chiffrement supplémentaire est exigé, il doit être fourni et qualifié par la plateforme de stockage approuvée, pas supposé à partir de la signature.

Limites par défaut, à faire approuver avec l'analyse de menace et l'espace disque :

| Contrôle | Valeur par défaut |
|---|---|
| Corps JSON API | 1 Mio (`QSERVE_MAX_JSON_BYTES=1048576`), compté sur les octets ASGI y compris chunked |
| Upload multipart | 25 Mio (`QSERVE_MAX_UPLOAD_BYTES=26214400`) ; proxy global `25m` |
| Archive compressée | 5 Gio (`QSERVE_MAX_BACKUP_BYTES=5368709120`) ; location proxy de restauration `5g`, timeout 300 s |
| Expansion ZIP | `min(10 Gio, max(256 Mio, taille_archive × 4))` avec `QSERVE_MAX_BACKUP_EXPANDED_BYTES=10737418240` et `QSERVE_MAX_BACKUP_EXPANSION_RATIO=4.0` |
| Entrées et métadonnées | 100 000 entrées maximum, manifeste 50 Mio, signature 64 Kio |
| Lecture décompressée | Fragments de 1 Mio maximum ; octets réels comptés pendant lecture du manifeste, hash et extraction |
| Actions sensibles authentifiées | 60/fenêtre par défaut (`QSERVE_RATE_LIMIT_SENSITIVE=60`) |

Sont également refusés : chemins absolus ou traversants, liens/fichiers spéciaux, entrées dupliquées, manifeste non signé, hash ou ensemble de fichiers divergent. Augmenter ces limites sans revue du proxy, les timeouts, l'espace disque, la mémoire et le RTO est interdit. Les valeurs ne sont pas des objectifs de capacité H-MAX.

Pour un backup CLI entièrement hors ligne, laisser `db` disponible puis exécuter :

```bash
docker compose --env-file .env stop api frontend proxy
docker compose --env-file .env run --rm --no-deps \
  -e QSERVE_MAINTENANCE_MODE=true \
  api python -m app.cli backup --kind backup
```

Le Makefile local `backup-offline` exige aussi `QSERVE_BACKUP_CONFIRM=OFFLINE`.

La rétention `python -m app.cli prune --days <N>` exige un N positif approuvé. Elle vérifie le SHA-256 avant suppression, conserve les métadonnées d'audit et marque les enregistrements `pruned`. Ne jamais supprimer manuellement les fichiers ou lignes GxP.

## 6. Restauration

La restauration est une opération à risque, à répéter sur la cible avant production :

1. Geler les écritures et empêcher tout backup concurrent ; activer la maintenance.
2. Identifier l'archive, son UUID, son SHA-256 et sa chaîne de conservation.
3. Contrôler l'archive avec `verify`, puis utiliser la restauration d'administration avec la confirmation `RESTORE` et un motif d'au moins 10 caractères.
4. En cas d'échec, conserver le journal et vérifier que le rollback base/stockage a restauré l'état précédent.
5. Contrôler chaîne d'audit, comptes, protocoles, résultats, signatures, pièces jointes, données brutes et rapports ; faire approuver le résultat AQ/DSI.
6. Sortir de maintenance seulement après ces contrôles.

Les tests automatisés couvrent SQLite et les rollbacks. Un scénario PostgreSQL 17 jetable a aussi restauré avec succès un asset et validé la chaîne d'audit. **La restauration sur l'infrastructure cible et les RPO/RTO restent à exécuter et chronométrer.**

## 7. Rotation de clés et incident

- Signing : ajouter l'ancienne clé dans `QSERVE_SIGNING_PREVIOUS_KEY_FILES`, déployer la nouvelle clé, vérifier les anciens paquets/backups puis retirer l'ancienne clé selon une durée approuvée. `test_key_rotation.py` couvre la vérification précédente.
- MFA : aucune rotation à chaud de l'ancienne clé n'est implémentée. Prévoir ré-enrôlement/récupération et une fenêtre validée avant tout changement de `QSERVE_MFA_ENCRYPTION_KEY_FILE`.
- Compte compromis : utiliser `/api/admin/users/{user_id}/revoke?reason=...` avec un compte habilité. Cela désactive le compte et révoque sessions/grants. La synchronisation exige le dernier grant et le dernier package, sans repli sur une version antérieure révoquée.
- Limite : la révocation ne peut pas effacer les données déjà téléchargées sur un appareil hors ligne. Le client bloque les nouvelles mutations après expiration, mais le stockage local doit être traité par MDM. Déclarer l'incident, récupérer l'appareil et appliquer la procédure de perte de device.
- Conserver les `X-Request-ID`, horodatages UTC et empreintes dans le dossier d'incident sans journaliser tokens ni secrets.

## 8. Supervision et arrêt

Surveiller health live/ready, connexions PostgreSQL, locks, espace volumes, échecs de backup, latence, erreurs 5xx, certificats et file de notifications. Les seuils et l'astreinte restent à approuver. Pour un arrêt, bloquer les écritures, attendre la fin des synchronisations, arrêter proxy/frontend/API dans cet ordre, puis préserver DB et volumes. Tout redémarrage est suivi d'un contrôle d'intégrité et de reprise hors ligne.

## 9. Listes volumineuses et appareils partagés

- `GET /api/assets`, `/api/protocols`, `/api/templates` et `/api/workflows` acceptent `offset >= 0` et `limit` entre 1 et 500, avec 500 par défaut et une réponse tableau inchangée. Le scope RBAC est appliqué en SQL avant la pagination et l'ordre est stable. Le client charge 100 éléments à la fois et déduplique par identifiant.
- Les pages par offset ne constituent pas un snapshot : en cas d'écritures concurrentes, actualiser la liste ou utiliser l'export contrôlé pour une extraction figée. Surveiller les temps de réponse des offsets profonds et la volumétrie réelle.
- Le grant et le package hors ligne ont une durée configurable, 168 heures par défaut. À expiration ou révocation, le serveur refuse la synchronisation et le client refuse les nouvelles mutations locales. Ne pas réduire cette durée sans analyser l'usage terrain et les fuseaux.
- Les receipts idempotents sont limités au couple utilisateur/appareil ayant créé le batch. Une autre identité recevant la même clé et le même payload obtient 403, sans receipt ni identifiant de ressource.
- `GET /api/search` pagine huit familles par curseur `after` avec `limit` de 1 à 200, `has_more` et `next_after`. Les scopes site/domaine sont appliqués dans SQL avant la limite ; `%` et `_` sont littéraux. Les métadonnées des données brutes sont recherchables, pas le contenu interne des fichiers de loggers. Le listing des imports accessibles peut devoir parcourir plusieurs pages de 200 batchs.
- Les exports assets/protocoles/échéances et l'évaluation des alertes parcourent des pages keyset de 500. Les seuils sont configurables par actif dans Operations (90/30/7 par défaut, 1 à 8 valeurs de 1 à 3650 jours) ; le stade en retard est implicite et chaque stade possède sa propre déduplication. `POST /api/requalification/evaluate` reste manuel/API : configurer un planificateur interne approuvé et surveiller ses exécutions, sans copier un backup à chaud.
- Les pages keyset ne constituent pas davantage un snapshot transactionnel si des écritures concurrentes modifient les clés ou les scopes pendant le parcours. Pour une preuve figée, utiliser une extraction contrôlée dans une fenêtre approuvée.
- Les données brutes sont affichées par pages de 100, avec un maximum de 100 000 enregistrements et un upload de 25 Mio. Chaque page revérifie le SHA-256 et rescanne le fichier depuis le début : c'est volontairement conservateur pour l'intégrité, mais potentiellement coûteux. Toute optimisation par index/curseur doit conserver les mêmes preuves de hash, de scope et de pagination.
- Les exports CSV/XLSX neutralisent les formules, y compris espaces initiaux, tabulation/CR/LF, NUL et variantes full-width, avec un préfixe apostrophe sur la valeur originale. Suivre les familles de risques [OWASP CSV Injection](https://owasp.org/www-community/attacks/CSV_Injection) : aucune sanitisation n'est universelle. Qualifier l'ouverture et le réenregistrement dans les tableurs cibles en vérifiant que le préfixe ne supprime pas les données métier.
- Sur un appareil partagé, imposer la déconnexion entre opérateurs. Elle efface le coffre et les données locales de l'utilisateur sortant ainsi que son espace React, tout en préservant les coffres des autres utilisateurs. Cela ne remplace ni le chiffrement MDM ni l'effacement à distance en cas de perte.

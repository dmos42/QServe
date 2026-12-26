# QServe

QServe est une application interne FOSS de gestion des protocoles et rapports de qualification/validation pour les environnements réglementés : référentiels, modèles, workflows, exécution hors ligne, résultats, écarts, signatures, rapports PDF/A-3B, requalifications, audit trail et dossiers d'inspection.

## Statut

**Socle de développement avancé, validation GxP de production non approuvée.** Les tests automatisés ne constituent pas une validation de production. Les écarts ouverts, les limites et les approbations sponsor/AQ/Affaires réglementaires/CSV/DSI restantes sont listés dans le [plan et rapport de validation](docs/06-validation.md).

Ancien test de charge jetable, antérieur à la présente revue : PostgreSQL, 4 sites, 120 utilisateurs simultanés, 2 000 assets et 2 000 protocoles ; 2 802 requêtes, 0 échec, p95 agrégée environ 3,0 s sur 4 CPU avec un worker. Ce résultat historique n'est pas une preuve de performance de la version actuelle et ne qualifie ni le multi-worker ni l'infrastructure cible.

## Documents de référence

- [Cahier des charges consolidé](docs/01-cdc-consolide.md)
- [Hypothèses maximales H-MAX](docs/02-hypotheses-hmax.md)
- [Périmètre et critères des POC](docs/03-perimetre-poc.md)
- [URS et spécifications fonctionnelles/techniques](docs/04-urs-specifications.md)
- [Analyse de risques et traçabilité](docs/05-risques-tracabilite.md)
- [Plan et rapport de validation GAMP 5/CSA](docs/06-validation.md)
- [Formation, changements, revalidation et limites](docs/07-lifecycle-limites.md)
- [Revue UX et benchmark concurrent heuristique](docs/08-revue-ux-concurrence.md)
- [Runbook d'exploitation privé](docs/operations/runbook.md)
- [Décisions d'architecture](docs/adr/)

## Contraintes structurantes

- Logiciels libres uniquement, sous réserve de la revue des licences.
- Hébergement on-premise et aucun appel à un service externe pendant l'exécution en production.
- Mistral 5 Flash utilisé uniquement comme aide au développement avec revue humaine, jamais dans le runtime.
- Interface et contenus FR/EN ; authentification initiale identifiant/mot de passe, MFA TOTP disponible.
- PC Windows/navigateur et Android, avec exécution hors ligne plusieurs jours.
- Cible H-MAX : plus de 100 utilisateurs simultanés, plus de 25 par site, des milliers d'objets et de protocoles.

## Démarrage développement local

Prérequis : Python 3.12, `uv`, Node.js 22 et npm. Les serveurs de développement ci-dessous restent en loopback.

```bash
make setup-backend setup-frontend
read -rsp "Mot de passe bootstrap: " QSERVE_BOOTSTRAP_ADMIN_PASSWORD; echo
export QSERVE_BOOTSTRAP_ADMIN_PASSWORD
make migrate bootstrap
unset QSERVE_BOOTSTRAP_ADMIN_PASSWORD
uv run --project backend --frozen uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

Dans un second terminal :

```bash
npm --prefix frontend run dev
```

Ouvrir `http://127.0.0.1:5173`. Ne pas utiliser ce bootstrap de développement pour des données réelles.

## Vérifications

```bash
make test          # pytest, Ruff, mypy, audits, TypeScript, Vitest, build et différentiel acceptance
make test-e2e      # Chromium, Firefox, WebKit et mobile Chromium avec vrai backend
make test-android  # nécessite JDK et SDK Android ; produit un APK release non signé
```

La CI GitHub exécute la suite backend avec un vrai service PostgreSQL, le différentiel acceptance et le build Android `assembleRelease`, avec un timeout borné par job. Un artefact non signé n'est pas un artefact de production à distribuer.

Dernières preuves locales du 26/12/2026 : **150 tests backend passés sans skip, dont 14 sur PostgreSQL 17 jetable**, Ruff et mypy passent ; **37 tests Vitest dans 9 fichiers**, typecheck, build PWA et `npm audit` à 0 vulnérabilité ; **59 tests Playwright passés** sur Chromium, Firefox, WebKit et mobile Chromium. `pip-audit` ne signale aucune vulnérabilité connue hors exception documentée. Les 56 expressions et 33 schémas/évaluations acceptance partagés passent dans les deux moteurs, et le différentiel déterministe rejouable `make test-acceptance-differential` compare **1001 cas avec 0 divergence de JSON canonique**.

Les listings assets/protocoles/modèles/workflows acceptent `offset`/`limit` (500 par défaut, 500 maximum), filtrent le RBAC avant pagination et sont chargés par pages de 100 dans le client. La recherche globale couvre huit familles avec pagination keyset ; audits, imports et exports appliquent aussi leurs scopes en SQL avant limite. Les imports sont réconciliés par empreintes et identifiants d'audit, avec rollback sur divergence et preuve CSV. Les nouveaux backups `.qserve` sont signés et chiffrés AES-256-GCM ; les ZIP legacy sont refusés sauf exception explicite. Les alertes sont configurables par actif (90/30/7 jours par défaut), dédupliquées par stade et évaluables par API/CLI avec exemples de scheduler externe désactivés. Le hors ligne est testé à temps contrôlé jusqu'à 168 h, avec révocation sans repli et isolation des coffres sur appareil partagé. Deux runs H-MAX sur PostgreSQL 17 jetable ont exécuté 4 748 requêtes pour 120 utilisateurs avec 0 échec et un p95 agrégé de 3,1 s chacun sur un worker loopback ; le multi-worker, le soak et les seuils cible restent à qualifier. Les limites des loggers, des données brutes et de la validation cible restent explicites dans le [rapport de validation](docs/06-validation.md) et le [runbook](docs/operations/runbook.md).

Pour PostgreSQL local, définir `QSERVE_TEST_POSTGRESQL_URL` avant `pytest backend/tests/test_postgresql.py`. Pour le test H-MAX, utiliser uniquement une base jetable avec `backend/loadtest/seed.py` et les confirmations documentées dans ce script.

## Déploiement interne

Les fichiers `deploy/` fournissent des images applicatives non root, PostgreSQL sur réseau privé, migrations, TLS et une publication limitée à `127.0.0.1:8443`. Ils n'ont pas pu être exécutés dans le sandbox faute de daemon Docker. Suivre le [runbook](docs/operations/runbook.md), faire approuver les secrets, la topologie réseau, les RPO/RTO, la rétention et la supervision, puis qualifier l'installation cible avant tout usage GxP.

La conformité réglementaire dépend du code, de l'infrastructure, des procédures, de la formation, de la migration et de la validation de l'usage prévu.

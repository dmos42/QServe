# Plan et rapport de validation GAMP 5 / CSA

- Version : 0.7
- Date : 26 décembre 2026
- Statut : **développement vérifié partiellement ; validation de production non approuvée**

## 1. Responsabilités requises

Le sponsor approuve l'usage et les moyens. Les métiers approuvent les protocoles et résultats attendus. L'AQ et les Affaires réglementaires approuvent les risques, signatures, conservation et écarts. Le responsable CSV organise les preuves et le rapport. La DSI qualifie l'infrastructure, les sauvegardes, la supervision et la continuity. Aucune de ces approbations n'est déduite des tests automatisés.

## 2. Stratégie IQ/OQ/PQ et CSA

### IQ — installation

Sur l'infrastructure cible, enregistrer les versions OS, Docker/Compose, PostgreSQL, navigateurs, WebView/Android et MDM ; vérifier les images non root, réseaux, TLS, certificats, secrets, migrations `0001` à `0013_import_reconciliation`, volumes, fuseaux/temps, relais SMTP interne et absence d'appels sortants. Exécuter les health checks et consigner les empreintes des images.

### OQ — fonctionnement

Rejouer les tests automatisés avec des données contrôlées puis exécuter les cas manuels cible. Les critères fonctionnels sont ceux des URS et modèles approuvés. Pour la performance, le critère obligatoire est l'absence d'erreur 5xx, de perte, de doublon et de corruption ; le seuil de latence p95/p99 et le débit doivent être approuvés DSI/métiers avant le test d'acceptation. Les mesures informatives ne fixent pas ce seuil.

| ID OQ | Scénario | Preuve automatique associée | Complément cible obligatoire |
|---|---|---|---|
| OQ-AUTH | Login, lockout, refresh, logout, RBAC, MFA | `test_auth.py`, `test_mfa.py`, `test_rate_limit.py`, `test_pagination.py` | Comptes externes, révocation et politique de mot de passe DSI. |
| OQ-DATA | Critères, corrections, instruments, dérive horaire | `test_acceptance.py`, `test_workflow.py` | Protocoles IQ/OQ métiers approuvés. |
| OQ-OFF | Package, offline 168 h, révocation, replay, conflit, appareil partagé, pièce jointe | `test_sync.py`, `session.test.ts`, `protocol.test.ts`, tests Dexie et 59 E2E Playwright | Soak réel multi-jours, appareil partagé cible, WebView Android et interruption OS. |
| OQ-WF | Workflows, tâches, délégation, signatures | `test_workflows.py`, `test_mfa.py` | Circuits de chaque site et séparation des personnes. |
| OQ-IMP | Imports, réconciliation, scopes et données brutes | `test_imports.py`, `test_raw_data.py`, `test_audit_pagination.py` et test PostgreSQL multi-scopes | Fichiers réels anonymisés, loggers propriétaires et réconciliation des volumes cible. |
| OQ-RPT | Écarts, PDF/A, inspection, audit | `test_reports.py`, `test_audit.py`, `test_operations.py` | Lecteur PDF/A archives et dossier d'inspection métier. |
| OQ-BCP | Backup chiffré, restauration, rotation, rétention, maintenance | `test_backup.py`, `test_backup_crypto.py`, `test_cli.py`, scénario PostgreSQL réel | Répétition sur la cible, rotation procédurale, scheduler et exercice RPO/RTO chronométré. |
| OQ-PERF | 120 utilisateurs, volumes H-MAX et pagination au-delà de 500 objets | Locust PostgreSQL, tests de concurrence, `test_pagination.py` et E2E de chargement progressif | Multi-worker, soak, réseau dégradé et supervision DSI. |

### PQ — performance de l'usage prévu

Exécuter le parcours complet IQ/OQ d'un équipement avec utilisateurs métiers sur PC et Android, y compris photo/scan, correction, écart, synchronisation, revue, signature, rapport, requalification et inspection. Couvrir chaque activité/site retenu par l'analyse de risques. Les utilisateurs signent les résultats et écarts ; l'AQ autorise seulement après clôture des actions.

### CSA

Une approche CSA peut réduire la documentation des configurations de modèles/workflow à faible risque si l'analyse démontre l'absence d'impact direct sur signatures, données brutes, audit trail, synchronisation ou clôture. Elle ne s'applique pas aux développements catégorie 5 à haut risque. Toute justification CSA doit être approuvée avant exécution.

## 3. Preuves de développement disponibles au 26/12/2026

- Backend : **150 tests passent sans skip**, dont **14 tests d'intégration sur PostgreSQL 17 jetable en loopback** via `QSERVE_TEST_POSTGRESQL_URL` ; les autres tests fonctionnels utilisent SQLite. Ruff et mypy passent. Chaque module PostgreSQL crée une base unique avec `auto_create_tables=false`, et `test_migrations.py` vérifie sur SQLite neuve le cycle `upgrade head → downgrade 0009 → upgrade head`. Le seul warning est une dépréciation Starlette/httpx du fournisseur de tests.
- Concurrence réelle : **14 tests PostgreSQL**, dont huit scénarios atomiques/concurrents, couvrent rate limit, transitions de protocole, signatures chaînées, création/complétion de tâches, versions et finalisation de rapports, dispatch de notifications, keyset d'audit et visibilité de tous les scopes d'import y compris NULL. Les verrous parent rechargent l'état avec `populate_existing`, la finalisation exige un rapport `draft`, et les contraintes d'unicité/`FOR UPDATE SKIP LOCKED` sont exercés avec des threads concurrents, pas simulés sur SQLite. Les courses ajoutées ont d'abord produit deux gagnants avant correction.
- Frontend : **37 tests Vitest passent** dans 9 fichiers, ainsi que le typecheck TypeScript, le build PWA et `npm audit` à 0 vulnérabilité.
- E2E réel : **59 tests Playwright passent** — 57 sur Chromium/Firefox/WebKit et 2 sur mobile Chromium. Ils couvrent offline, conflit/correction, reprise de pièce jointe, recherche keyset, inbox, pagination des données brutes, édition des seuils d'alerte, filtres dashboard, pages/filtres/exports du panneau d'audit, rapports, scanner, traceability, accessibilité, pagination et poste partagé.
- Acceptance online/offline : 56 expressions et 33 schémas/évaluations sont partagés entre Python et TypeScript. Les opérateurs inconnus, clés supplémentaires, bornes invalides et types incorrects sont refusés avec HTTP 422. La grammaire commune borne les nombres à 2^53−1, accepte seulement des digits de `round` à valeur entière et rejette les formes Python non supportées hors ligne, les échappements dépréciés et les surrogates Unicode isolés.
- Différentiel rejouable : `make test-acceptance-differential` génère 1001 cas déterministes et compare les résultats **canoniques** Python/TypeScript ; résultat final : **0 divergence**. Le même script est appelé par le job E2E de la CI.
- Hors ligne : expiration contrôlée à 167 h puis à 168 h, expiration distincte du package, refus de repli sur un ancien grant/package révoqué et de replay idempotent inter-utilisateurs, blocage des nouvelles mutations expirées, isolation de deux coffres sur un appareil et effacement de l'espace React à la déconnexion.
- RBAC et HTTP : scopes globaux partagés en lecture seule, révocation des imports, hiérarchie sans cycle, limite JSON de 1 Mio appliquée aux octets ASGI y compris chunked, upload multipart 25 Mio, `no-store` par défaut et `X-Request-ID` borné. L'enrôlement/activation MFA exige le mot de passe courant et les routes sensibles ont un rate limit authentifié.
- Recherche, exports, audit, imports et alertes : huit familles de recherche paginées par curseur, scopes RBAC appliqués dans SQL avant les limites, exports assets/protocoles de 501 lignes, keyset PostgreSQL de 505 échéances, 205 audits et 205 imports sans doublon. Les lots legacy multi-scopes exigent tous les scopes et les nouveaux imports exactement un site/domaine. Les actifs portent périodicité, risque et seuils ; les protocoles héritent de la périodicité. Les alertes acceptent 1 à 8 seuils uniques de 1 à 3650 jours et progressent J90 → J30 → J7 → retard avec déduplication par stade ; l'édition UI est versionnée, motivée et vérifiée par API dans le parcours E2E.
- Signatures et inspection : vérification de l'enregistrement courant pour résultats/déviations sans `FOR UPDATE` en lecture, autorisation du scope avant toute liste même vide, filtrage par `(entity_type, entity_id)`, snapshots template/workflow/tasks et contrôle du scope global. Les cellules CSV neutralisent les préfixes de formule, espaces initiaux, contrôles et variantes full-width selon les familles de risques [OWASP CSV Injection](https://owasp.org/www-community/attacks/CSV_Injection) ; le JSON d'audit conserve la valeur originale et le tableur cible reste à qualifier.
- UI/UX : recherche serveur avec debounce et rejet des réponses obsolètes, inbox assignée avec retards, pagination des bruts avec boutons explicitement hors submit et compteur POST à zéro, téléchargement de rapport conditionné à l'approbation, focus du scanner et matrice de traceability lazy. La course de navigation pendant `busy` a été reproduite puis corrigée ; le scénario passe 8/8 sur WebKit et 4/4 sur Firefox avant la matrice 59/59.
- Accessibilité mesurée : cible `summary` de 23,1875 px à 44 px, outline de 1 px à 3 px, placeholder de 3,707:1 à 6,662:1. Les tests vérifient aussi noms accessibles, cibles ≥24 px, focus non obscured et absence de débordement à 320 px. Cela ne constitue pas un audit WCAG complet.
- Sauvegarde : `test_backup.py`, `test_backup_crypto.py` et `test_cli.py` couvrent maintenance, manifeste signé, conteneur `.qserve` AES-256-GCM multi-fragments, en-tête/AAD, rejet d'un plaintext vide et du ZIP legacy par défaut, rotation current/previous, altération, restauration SQLite, rollback, entrées manquantes et expansion. Toutes les lectures de flux ZIP sont bornées à 1 Mio et les octets réels sont comptabilisés, y compris manifeste/signature. Un scénario PostgreSQL 17 jetable antérieur a aussi restauré un asset et validé la chaîne d'audit ; la restauration chiffrée sur la cible reste à exécuter.
- Charge H-MAX courante : base PostgreSQL 17 jetable migrée à `0013`, 4 sites, 120 utilisateurs, 2 000 assets et 2 000 protocoles ; deux runs de 60 s avec montée à 120 utilisateurs et un worker UVICORN loopback. Run initial : **2 385 requêtes, 0 échec, p95 3,1 s, max 4,172 s**. Run répété après les derniers correctifs : **2 363 requêtes, 0 échec, p95 3,1 s, max 4,972 s**. Total : **4 748 requêtes, 0 échec**. Le run historique était de 2 802 requêtes avec 0 échec et p95 environ 3,0 s. Ces mesures ne qualifient ni le multi-worker, ni le soak, ni l'infrastructure cible et ne fixent pas un seuil d'acceptation.
- Audits : `pip-audit` sans vulnérabilité connue avec uniquement `CVE-2026-137940` ignoré ; ce CVE Pillow concerne `ImageMath` sur certains TIFF mode `I`, fonction non utilisée par QServe. `npm audit` : 0 vulnérabilité.
- Android : configuration statique testée et job CI `assembleRelease` configuré pour produire un APK release non signé avec le SDK 36. Aucun JDK/SDK Android n'est disponible dans le sandbox et aucun test WebView/device/MDM n'a été exécuté ; l'APK non signé n'est pas un artefact de production.
- Benchmark UX : [revue heuristique sourcée](08-revue-ux-concurrence.md), sans test hands-on des produits concurrents et sans note de conformité vendor.

## 4. Écarts ouverts empêchant une déclaration « prêt pour production »

| ID | Écart / limite | Action et responsable |
|---|---|---|
| VAL-001 | Docker/Compose non exécutés dans le sandbox | Builder, scanner, installer et qualifier sur la cible — DSI/CSV. |
| VAL-002 | APK non signé produit par la CI, mais aucun test Android WebView/device/MDM | Signer selon la procédure approuvée puis exécuter OQ/PQ appareils/MDM — DSI/métiers/CSV. |
| VAL-003 | Restauration PostgreSQL historique et restauration chiffrée SQLite réussies, mais restauration `.qserve` PostgreSQL, RPO/RTO et infrastructure cible non chronométrés | Reproduire sur la cible avec stockage séparé et cibles approuvées — DSI/AQ. |
| VAL-004 | Migration réelle et volumétries non fournies | Échantillons, réconciliation et reprise — propriétaires des données. |
| VAL-005 | Deux H-MAX courants réussis sur un worker loopback, mais multi-worker/soak, commit final déployé, cible et seuils de latence non approuvés | Rejouer sur le commit déployé et la cible, puis qualifier multi-worker/soak — DSI/métiers. |
| VAL-006 | SSO/MDM et RLS PostgreSQL non implémentés | Décision d'architecture et contrôles compensatoires — DSI/AQ. |
| VAL-007 | Loggers propriétaires et formats terrain non mappés | Spécifications et validation métrologie — métiers. |
| VAL-008 | Politiques de conservation, PDF/A et signatures par marché non approuvées | Décisions AQ/Affaires réglementaires/archives. |
| VAL-009 | Formation, procédures et approbations non signées | Finaliser le dossier de validation — sponsor/AQ/CSV. |
| VAL-010 | Le contenu interne des fichiers de loggers n'est pas indexé en full-text ; chaque page de données brutes rehash/rescanne le fichier | Préciser le besoin de recherche dans les records, mesurer les volumes puis optimiser avec preuves d'intégrité — DSI/métiers/CSV. |
| VAL-011 | Nouveaux backups `.qserve` signés/chiffrés et legacy refusé par défaut ; proxy 5 Gio/300 s, limites, stockage et rotation procédurale à approuver | Qualifier stockage privé/immuable, TLS, RBAC, gestion/rotation des clés, restauration et RTO sur la cible — DSI/AQ. |
| VAL-012 | Gating par rôle implémenté, mais accessibilité seulement partiellement mesurée | Revue UX par rôle, screen readers, zoom 400 %, clavier et tests utilisateurs — métiers/AQ. |
| VAL-013 | Certaines vérifications Argon2id de signature/MFA ont lieu dans la transaction du service | Mesurer la détention des connexions puis optimiser sans affaiblir l'authentification — DSI/développement. |
| VAL-014 | Évaluation manuelle/API/CLI et exemples de schedulers fournis mais non activés/qualifiés ; source de temps/RFC 3161 externe non fournis | Approuver et qualifier scheduler, fuseaux, supervision, source de temps et politique d'horodatage — DSI/AQ. |

## 5. Conclusion de développement

Le socle est fonctionnellement avancé et les scénarios critiques automatisés passent dans les limites documentées. **Le rapport de validation de production reste à établir et signer après clôture des VAL-001 à VAL-014.** Toute utilisation avec des données GxP réelles avant cette clôture est hors du présent statut de preuve.

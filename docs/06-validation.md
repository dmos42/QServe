# Plan et rapport de validation GAMP 5 / CSA

- Version : 0.4
- Date : 26 décembre 2026
- Statut : **développement vérifié partiellement ; validation de production non approuvée**

## 1. Responsabilités requises

Le sponsor approuve l'usage et les moyens. Les métiers approuvent les protocoles et résultats attendus. L'AQ et les Affaires réglementaires approuvent les risques, signatures, conservation et écarts. Le responsable CSV organise les preuves et le rapport. La DSI qualifie l'infrastructure, les sauvegardes, la supervision et la continuity. Aucune de ces approbations n'est déduite des tests automatisés.

## 2. Stratégie IQ/OQ/PQ et CSA

### IQ — installation

Sur l'infrastructure cible, enregistrer les versions OS, Docker/Compose, PostgreSQL, navigateurs, WebView/Android et MDM ; vérifier les images non root, réseaux, TLS, certificats, secrets, migrations `0001` à `0008_restore_hardening`, volumes, fuseaux/temps, relais SMTP interne et absence d'appels sortants. Exécuter les health checks et consigner les empreintes des images.

### OQ — fonctionnement

Rejouer les tests automatisés avec des données contrôlées puis exécuter les cas manuels cible. Les critères fonctionnels sont ceux des URS et modèles approuvés. Pour la performance, le critère obligatoire est l'absence d'erreur 5xx, de perte, de doublon et de corruption ; le seuil de latence p95/p99 et le débit doivent être approuvés DSI/métiers avant le test d'acceptation. Les mesures informatives ne fixent pas ce seuil.

| ID OQ | Scénario | Preuve automatique associée | Complément cible obligatoire |
|---|---|---|---|
| OQ-AUTH | Login, lockout, refresh, logout, RBAC, MFA | `test_auth.py`, `test_mfa.py`, `test_rate_limit.py`, `test_pagination.py` | Comptes externes, révocation et politique de mot de passe DSI. |
| OQ-DATA | Critères, corrections, instruments, dérive horaire | `test_acceptance.py`, `test_workflow.py` | Protocoles IQ/OQ métiers approuvés. |
| OQ-OFF | Package, offline 168 h, révocation, replay, conflit, appareil partagé, pièce jointe | `test_sync.py`, `session.test.ts`, `protocol.test.ts`, tests Dexie et 13 E2E Playwright | Soak réel multi-jours, appareil partagé cible, WebView Android et interruption OS. |
| OQ-WF | Workflows, tâches, délégation, signatures | `test_workflows.py`, `test_mfa.py` | Circuits de chaque site et séparation des personnes. |
| OQ-IMP | Imports et données brutes | `test_imports.py`, `test_raw_data.py` | Fichiers réels anonymisés et loggers propriétaires. |
| OQ-RPT | Écarts, PDF/A, inspection, audit | `test_reports.py`, `test_audit.py`, `test_operations.py` | Lecteur PDF/A archives et dossier d'inspection métier. |
| OQ-BCP | Backup, restauration, rétention, maintenance | `test_backup.py`, `test_cli.py`, scénario PostgreSQL réel | Répétition sur la cible et exercice RPO/RTO chronométré. |
| OQ-PERF | 120 utilisateurs, volumes H-MAX et pagination au-delà de 500 objets | Locust PostgreSQL, tests de concurrence, `test_pagination.py` et E2E de chargement progressif | Multi-worker, soak, réseau dégradé et supervision DSI. |

### PQ — performance de l'usage prévu

Exécuter le parcours complet IQ/OQ d'un équipement avec utilisateurs métiers sur PC et Android, y compris photo/scan, correction, écart, synchronisation, revue, signature, rapport, requalification et inspection. Couvrir chaque activité/site retenu par l'analyse de risques. Les utilisateurs signent les résultats et écarts ; l'AQ autorise seulement après clôture des actions.

### CSA

Une approche CSA peut réduire la documentation des configurations de modèles/workflow à faible risque si l'analyse démontre l'absence d'impact direct sur signatures, données brutes, audit trail, synchronisation ou clôture. Elle ne s'applique pas aux développements catégorie 5 à haut risque. Toute justification CSA doit être approuvée avant exécution.

## 3. Preuves de développement disponibles

- Backend : 78 tests collectés ; 76 passent et 2 tests PostgreSQL sont ignorés dans le sandbox sans base jetable. La CI exécute l'ensemble avec un vrai service PostgreSQL. Ruff et mypy passent.
- Frontend : 30 tests Vitest passent, ainsi que le typecheck TypeScript, le build PWA et `npm audit` sans vulnérabilité au niveau modéré.
- E2E réel : 13 tests Playwright passent — Chromium, Firefox et WebKit hors ligne, smoke, pagination et poste partagé, plus Chromium mobile responsive.
- Hors ligne : expiration contrôlée à 167 h puis à 168 h, expiration distincte du package, refus de repli sur un ancien grant/package révoqué et de replay idempotent inter-utilisateurs, blocage des nouvelles mutations expirées, isolation de deux coffres sur un appareil et effacement de l'espace React à la déconnexion.
- Hors ligne E2E : rechargement PWA, déverrouillage, exécution, synchronisation, conflit/correction jusqu'à version serveur 3, interruption/réessai de pièce jointe et SHA-256 final.
- RBAC et volumes : les listings de sites et les enfants d'assets respectent les scopes ; les quatre listes applicatives filtrent en SQL avant `offset`/`limit` et permettent d’atteindre les enregistrements au-delà de 500 sans changer le format tableau de l'API.
- Charge jetable PostgreSQL : 4 sites, 120 utilisateurs, 2 000 assets, 2 000 protocoles ; dernier run 2 802 requêtes, 0 échec, p95 agrégée environ 3,0 s, maximum 6,668 s sur 4 CPU, worker unique. Ce run n'est pas une qualification de l'infrastructure de production.
- Sauvegarde : les tests vérifient le refus hors maintenance, le blocage des autres écritures, les manifestes signés, les restaurations SQLite et les rollbacks. Un scénario réel sur base PostgreSQL 17 jetable a également réussi : backup signé, SHA-256, modification d'un asset, restauration API en maintenance, valeur restaurée et audit trail valide.
- Audits : `pip-audit` sans vulnérabilité connue avec uniquement `CVE-2026-137940` ignoré ; ce CVE Pillow concerne `ImageMath` sur certains TIFF mode `I`, fonction non utilisée par QServe. `npm audit` : 0 vulnérabilité.
- Android : configuration statique testée et job CI `assembleRelease` ayant produit un APK release non signé avec le SDK 36. Aucun JDK/SDK Android n'est disponible dans le sandbox et aucun test WebView/device/MDM n'a été exécuté ; l'APK non signé n'est pas un artefact de production.

## 4. Écarts ouverts empêchant une déclaration « prêt pour production »

| ID | Écart / limite | Action et responsable |
|---|---|---|
| VAL-001 | Docker/Compose non exécutés dans le sandbox | Builder, scanner, installer et qualifier sur la cible — DSI/CSV. |
| VAL-002 | APK non signé produit par la CI, mais aucun test Android WebView/device/MDM | Signer selon la procédure approuvée puis exécuter OQ/PQ appareils/MDM — DSI/métiers/CSV. |
| VAL-003 | Restauration PostgreSQL réussie sur base jetable, mais RPO/RTO et infrastructure cible non chronométrés | Reproduire sur la cible avec stockage séparé et cibles approuvées — DSI/AQ. |
| VAL-004 | Migration réelle et volumétries non fournies | Échantillons, réconciliation et reprise — propriétaires des données. |
| VAL-005 | Multi-worker/soak et seuils de latence non approuvés | Test de performance cible — DSI/métiers. |
| VAL-006 | SSO/MDM et RLS PostgreSQL non implémentés | Décision d'architecture et contrôles compensatoires — DSI/AQ. |
| VAL-007 | Loggers propriétaires et formats terrain non mappés | Spécifications et validation métrologie — métiers. |
| VAL-008 | Politiques de conservation, PDF/A et signatures par marché non approuvées | Décisions AQ/Affaires réglementaires/archives. |
| VAL-009 | Formation, procédures et approbations non signées | Finaliser le dossier de validation — sponsor/AQ/CSV. |

## 5. Conclusion de développement

Le socle est fonctionnellement avancé et les scénarios critiques automatisés passent dans les limites documentées. **Le rapport de validation de production reste à établir et signer après clôture des VAL-001 à VAL-009.** Toute utilisation avec des données GxP réelles avant cette clôture est hors du présent statut de preuve.

# URS et spécifications fonctionnelles/techniques

- Version : 0.5
- Date : 26 décembre 2026
- Statut : pour revue sponsor, métiers, AQ, Affaires réglementaires, CSV et DSI

## 1. Usage prévu et classification

QServe gère les référentiels, protocoles, exécutions, résultats, écarts, rapports, signatures, requalifications et dossiers d'inspection des activités pharmaceutiques, cosmétiques et dispositifs médicaux. L'usage prévu couvre les sites et prestataires autorisés, sur PC Windows/navigateur et Android, y compris plusieurs jours hors ligne.

L'application développée spécifiquement est classée **GAMP 5 catégorie 5** par défaut. Les modèles et workflows configurés peuvent faire l'objet d'une approche CSA seulement après analyse de risques approuvée. Les signatures, la synchronisation hors ligne, l'audit trail, les imports et les restaurations restent dans le périmètre de vérification renforcée.

## 2. Exigences utilisateur

| ID | Exigence Must | Spécification fonctionnelle et technique |
|---|---|---|
| URS-01 | Référentiels hiérarchiques, codes uniques, QR, qualification et étalonnage | `assets`, `sites` ; hiérarchie avec prévention des cycles ; statuts et dates de validité ; QR généré côté API. |
| URS-02 | Imports Excel et migration documentée | Dry-run puis import atomique XLSX, inventaire Word/PDF et liaison ; codes normalisés, doublons et cycles rejetés, lot tracé. Réconciliation des snapshots attendus/réels par racines SHA-256, correspondance exacte des identifiants d'audit, preuve JSON/CSV, rollback sur divergence et pagination des lots avec scopes SQL avant curseur. Un nouveau lot accepte exactement un site/domaine ; un lot legacy multi-scopes exige l'autorisation de tous ses scopes. Les audits d'assets sont écrits après résolution des parents. La migration réelle exige encore échantillons, volumétrie et reprise. |
| URS-03 | Modèles versionnés, champs typés, critères, FR/EN | `document_templates` ; cycle draft/review/approved/effective ; contenu canonique et empreinte ; étapes bilingues uniques ; schéma strict des règles et grammaire commune online/offline sans exécution de code ; fixtures partagées et différentiel canonique. |
| URS-04 | Workflows par type/site, tâches, rejets, délégation | `workflow_definitions` et `workflow_tasks` ; version et snapshot dans le protocole ; étapes séquentielles/parallèles, transitions signées et délégation auditée. |
| URS-05 | Signatures avec ré-authentification et liaison à la version | `signatures` ; mot de passe et MFA selon configuration ; séparation des tâches ; ancien/nouveau statut et version signée dans le rapport. |
| URS-06 | Exécution PC/Android hors ligne, scan, photos, pièces jointes | PWA/Capacitor ; paquet signé Ed25519, vault IndexedDB chiffré, outbox, reprise, scan ZXing et appareil photo. Synchronisation par lots bornés de 100 événements. |
| URS-07 | Conformité, instruments, corrections, suspension/reprise | Évaluation des critères, politique instrument bloquante ou dérogation tracée, corrections avec `base_version`, ancienne valeur et motif ; conflits sans écrasement. |
| URS-08 | Écarts liés, impact, AQ et blocage | `deviations` reliées au protocole/étape ; justification et impact ; clôture interdite tant qu'un écart ouvert n'est pas approuvé. |
| URS-09 | Rapports, conclusion, PDF/A et qualification | Génération PDF/A-3B WeasyPrint, rapport et dossier d'inspection, empreintes et détection d'altération. Le choix d'incorporation des données brutes et la durée d'archive restent à approuver. |
| URS-10 | Requalifications, alertes et tableaux de bord | Dates de due/calibration, périodicité et risque, seuils par actif (90/30/7 jours par défaut), stades J90/J30/J7/retard dédupliqués, édition versionnée dans Operations, relais SMTP interne configuré, agrégats SQL et évaluation/exports keyset bornés. |
| URS-11 | Recherche, inspection en lecture seule et export | Recherche scoped par site/domaine avec keyset sur huit familles ; snapshot template/workflow/tasks ; relations typées ; autorisation avant liste même vide ; consultation auditée ; exports CSV/XLSX keyset avec neutralisation des formules et variantes documentées. Le contenu interne des fichiers de loggers n'est pas indexé en full-text et le tableur cible reste à qualifier. |
| URS-12 | Audit trail ALCOA+ immuable | Événements horodatés UTC, ancienne/nouvelle valeur, motif, utilisateur, appareil, requête et domaine dans les métadonnées ; chaîne SHA-256 canonique sans modifier le payload des événements historiques ; immuabilité ORM et triggers PostgreSQL. Consultation à la demande par curseur `id DESC`, scopes site/domaine en SQL avant limite, vérification de chaîne et export CSV critique filtré. |
| URS-13 | RBAC par site, externes limités, revue des droits | Permissions et scopes en SQL, expiration des comptes/rôles, révocation des sessions/grants, export de revue. MFA TOTP et recovery codes à usage unique. |
| URS-14 | Sauvegarde, restauration, archive et fin de vie | pg_dump/SQLite backup, fichiers, manifeste SHA-256 signé, vérification avant restauration, rollback, rétention CLI et export sanitisé. Nouveau conteneur `.qserve` non vide AES-256-GCM par fragments de 1 Mio, en-tête/AAD authentifiés, empreinte plaintext, rotation current/previous et refus sans clé. Backup uniquement en maintenance ; lectures ZIP bornées et octets réels comptés. ZIP legacy refusé sauf exception explicite. Scripts systemd externes désactivés pour backup offline vérifié et évaluation des alertes. |
| URS-15 | API documentée, FR/EN, environnements distincts | API FastAPI `/api`, OpenAPI hors production, présent document comme référence contrôlée, UI FR/EN, configurations `testing`, `load-testing` et `production`. |
| URS-16 | H-MAX concurrence et volumes | Ancien test jetable de 4 sites, 120 utilisateurs, 2 000 assets et 2 000 protocoles, à rejouer sur le commit final ; pool PostgreSQL dimensionné au moins égal aux threads AnyIO. |
| URS-17 | FOSS, on-premise, chiffrement et journalisation | Images applicatives non root, réseaux privés, TLS interne, secrets montés, aucun appel runtime externe, audits pip/npm. Les composantes et licences restent soumises à revue. |
| URS-18 | Validation et cycle de vie GAMP 5 | URS/spécifications, risques, traçabilité, IQ/OQ/PQ ou CSA justifié, formation, changement, incidents et revalidation dans les documents 05 à 07. |

## 3. Référence API contrôlée

Les familles `/api/auth`, `/api/assets`, `/api/templates`, `/api/workflows`, `/api/protocols`, `/api/sync`, `/api/attachments`, `/api/raw-data`, `/api/deviations`, `/api/reports`, `/api/dashboard`, `/api/search`, `/api/notifications`, `/api/admin` et `/health` constituent l'interface serveur. Les charges utilisent JSON canonique lorsque l'intégrité est requise, UUID pour les identifiants, UTC pour les horodatages et `X-Request-ID` pour la corrélation. L'authentification utilise un bearer token ; les secrets ne doivent jamais apparaître dans les URL ou les journaux.

Le schéma OpenAPI est disponible sur `/api/openapi.json` uniquement lorsque `QSERVE_DOCS_ENABLED=true` dans un environnement de test. Il est désactivé en production. Toute modification d'interface impose revue de compatibilité, version et mise à jour de cette référence.

## 4. Contraintes techniques critiques

- PostgreSQL est la cible multi-utilisateur ; SQLite sert aux tests et à des déploiements mono-poste validés séparément.
- Pour chaque worker, `database_pool_size + database_max_overflow` doit être supérieur ou égal au nombre de threads AnyIO, 40 par défaut. Le démarrage refuse une capacité inférieure.
- La capacité totale doit rester inférieure au `max_connections` PostgreSQL en réservant les connexions d'administration et de maintenance.
- Le login appelle `rollback()` avant la vérification Argon2id puis recharge l'utilisateur. Certaines vérifications de signature/MFA restent dans la transaction du service métier : leur durée de détention de connexion doit être mesurée et optimisée sans affaiblir la vérification.
- Les lectures authentifiées ne modifient pas `last_used_at` ; les consultations auditées utilisent une transaction explicite.
- Le mode maintenance bloque les écritures sauf authentification, backup/archive et restauration. Tout backup l'exige.
- Les clés privées, clés de backup, mots de passe, tokens et secrets MFA sont exclus des exports et ne doivent pas être commités. Les identifiants de clé de backup sont des empreintes tronquées, jamais les clés elles-mêmes.

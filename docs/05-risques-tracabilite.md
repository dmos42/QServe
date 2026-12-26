# Analyse de risques et matrice de traçabilité

- Version : 0.4
- Date : 26 décembre 2026
- Statut : risques résiduels et couvertures à approuver par l'AQ/CSV

## 1. Méthode

L'analyse utilise l'usage prévu H-MAX et les dommages possibles sur le patient, le produit, l'intégrité des données, la disponibilité et l'inspection. « Implémenté » signifie que le code et des tests automatisés existent ; cela ne signifie ni validé GxP ni accepté pour des données réelles. Tout statut « partiel » possède une action de validation restante.

| Risque initial | Controles implémentés | Vérification et résidu à accepter |
|---|---|---|
| Résultat hors critère accepté | Critères typés, expressions restreintes, double opérateur | `test_acceptance.py`, `test_workflow.py` ; revue métiers des modèles réels. |
| Instrument expiré utilisé | Politique du modèle et blocage/dérogation tracée | `test_expired_instrument_blocks_execution` ; PQ terrain avec instruments réels. |
| Écrasement lors de synchronisation | Hash, version, idempotence limitée à l'utilisateur/appareil, receipt et conflit | `test_sync.py` dont `test_sync_receipt_replay_is_scoped_to_user_and_device`, E2E offline Chromium/Firefox/WebKit ; soak multi-jours et appareils cible restants. |
| Grant ou package révoqué réutilisé | Dernier grant/package obligatoire, expiration et révocation vérifiées à la synchronisation, mutations locales bloquées | `test_multi_day_offline_access_enforces_grant_and_package_expiry`, tests de révocation sans repli et `protocol.test.ts` ; effacement à distance impossible. |
| Fuite sur appareil partagé | Coffres chiffrés par utilisateur/appareil, effacement à la déconnexion et espace React réinitialisé | `session.test.ts`, `db.test.ts` et E2E poste partagé ; MDM et procédure de perte restent requis. |
| Pagination incomplète ou filtre RBAC appliqué trop tard | Scope SQL avant `offset`/`limit`, ordre stable, pages bornées et chargement progressif dédupliqué | `test_pagination.py`, `pagination.test.ts` et E2E au-delà de 100 éléments ; volumétrie réelle à confirmer. |
| Signature apposée sur une autre version | Version, ré-authentification, MFA et séparation des tâches | `test_mfa.py`, `test_workflow.py`, `test_reports.py` ; approbation AQ du niveau de signature par marché. |
| Altération de l'audit trail | Chaîne canonique, immuabilité ORM/PostgreSQL, exports | `test_audit.py`, `test_postgresql.py` ; surveillance et revue périodique procédurale. |
| Fuite entre sites ou prestataires | Scopes appliqués en SQL, expiration et révocation | `test_site_listing_is_limited_to_active_user_scopes`, `test_asset_children_respect_domain_scope`, `test_operations.py`, `test_pagination.py` ; revue des rôles réels et test d'infiltration externe. |
| Perte de données/pièces jointes | Backup signé, manifeste, restauration avec rollback | `test_backup.py`, `test_cli.py` et scénario PostgreSQL réel ; exercice RPO/RTO et stockage cible restants. |
| Import partiel ou duplicate | Dry-run, atomicité, normalisation, graphe parent | `test_imports.py` ; réconciliation sur les fichiers réels restants. |
| Indisponibilité sous charge | Pool borné et validé, requêtes agrégées/limitées | Test Locust 120 utilisateurs sans erreur ; multi-worker, soak et degradation DSI restants. |
| Exécution Android non conforme | Capacitor, backup système et cleartext désactivés | Tests statiques et build CI ; tests WebView, MDM, gants, caméra et appareils réels restants. |

## 2. Traçabilité URS → spécifications → preuves

| Exigence | Spécification / risque | Preuves automatisées principales | Statut au 26/12/2026 | Action restante |
|---|---|---|---|---|
| URS-01 | `assets.py`, modèles, hiérarchie, pagination scopes | `test_imports.py`, `test_workflow.py`, `test_pagination.py`, exports | Implémenté | PQ des référentiels métiers, volumes réels et QR/DataMatrix fournisseurs. |
| URS-02 | Imports atomiques et inventaire | `test_excel_dry_run_then_atomic_import`, doublons/cycles/Word | Partiel | Migrer un échantillon anonymisé complet et réconcilier volumes/empreintes. |
| URS-03 | Modèles et critères | `test_acceptance.py`, `test_canonical.py`, séparation rédacteur/approbateur | Implémenté | Approuver les bibliothèques de modèles FR/EN. |
| URS-04 | Workflows versionnés et tâches | `test_workflows.py`, délégation et transitions signées | Implémenté | Paramétrer et valider les circuits de chaque site/type. |
| URS-05 | Signatures et MFA | `test_mfa.py`, `test_key_rotation.py`, rapports | Partiel | Faire approuver la politique de signature par pays/marché. |
| URS-06 | Offline PWA/Android | `test_sync.py`, 30 tests Vitest dont `session.test.ts`/`protocol.test.ts`, 13 E2E Playwright, APK CI non signé | Partiel | OQ/PQ WebView/appareils/MDM, signature de l'artefact et soak offline réel multi-jours. |
| URS-07 | Résultats et corrections | `test_workflow.py`, conflits et dérive d'horloge | Implémenté | Exécuter les cas limites propres aux protocoles approuvés. |
| URS-08 | Écarts et blocage | `test_open_deviation_prevents_closure` | Implémenté | PQ des impacts et approbations AQ réels. |
| URS-09 | PDF/A-3B et dossiers | `test_reports.py`, altération et inspection | Partiel | Vérifier PDF/A avec l'outil archives cible, signature et politique des données brutes. |
| URS-10 | Alertes et dashboard | `test_operations.py`, SMTP interne et gros volume | Partiel | Valider destinataires, fuseaux, seuils et charge SMTP cible. |
| URS-11 | Recherche/inspection | `test_search_and_dashboard_respect_site_scope`, snapshot audité | Implémenté | PQ avec un inspecteur et les exports archives. |
| URS-12 | Audit trail | `test_audit.py`, triggers et rate-limit PostgreSQL | Implémenté | Réviser la procédure de revue de l'audit trail et synchronisation du temps. |
| URS-13 | RBAC/comptes externes | `test_auth.py`, `test_mfa.py`, `test_pagination.py`, revue CSV | Partiel | SSO/MDM, provisionnement et revue périodique DSI/AQ avant généralisation. |
| URS-14 | Backup/restauration/archive | `test_backup.py`, `test_cli.py`, maintenance | Partiel | Rejouer la restauration PostgreSQL sur la cible, copie hors volume, immuabilité du stockage et exercice RPO/RTO. |
| URS-15 | API/FR/EN/environnements | OpenAPI de test, tests canoniques et E2E FR/EN | Implémenté | Geler la référence API et séparer les accès aux environnements. |
| URS-16 | H-MAX | 120 utilisateurs, 4 sites, 2 000+2 000 objets, 0 échec ; pagination de 505 objets par liste et chargement progressif E2E | Partiel | Confirmer seuils de latence, multi-worker, soak et volumétrie annuelle réelle. |
| URS-17 | FOSS/on-premise/sécurité | `npm audit` 0, `pip-audit` hors CVE documenté, configurations non root | Partiel | Builder/scaner les images, revue licences et test réseau sur l'infrastructure DSI. |
| URS-18 | Cycle de vie GAMP 5 | Présents documents et CI | Partiel | Approbations, formation, IQ/OQ/PQ cibles, rapport signé et procédure de revalidation. |

## 3. Règles de couverture

1. Chaque exigence Must conserve un identifiant dans tout changement ultérieur.
2. Un test automatisé ne remplace pas le résultat attendu approuvé, la donnée de test contrôlée ou la signature du valideur.
3. Tout écart de test est enregistré avec impact, correction, retest et approbation AQ.
4. Les fonctions non implémentées ne sont pas cochées par analogie avec un autre produit.

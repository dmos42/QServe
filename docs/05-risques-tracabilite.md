# Analyse de risques et matrice de traçabilité

- Version : 0.7
- Date : 26 décembre 2026
- Statut : risques résiduels et couvertures à approuver par l'AQ/CSV

## 1. Méthode

L'analyse utilise l'usage prévu H-MAX et les dommages possibles sur le patient, le produit, l'intégrité des données, la disponibilité et l'inspection. « Implémenté » signifie que le code et des tests automatisés existent ; cela ne signifie ni validé GxP ni accepté pour des données réelles. Tout statut « partiel » possède une action de validation restante.

| Risque initial | Controles implémentés | Vérification et résidu à accepter |
|---|---|---|
| Résultat hors critère accepté | Critères typés, schéma strict, grammaire commune online/offline, égalité JSON profonde et double opérateur | 56 expressions + 33 règles partagées, 1001 cas différentiels canoniques, `test_acceptance.py`, `test_workflow.py` ; revue métiers des modèles réels. |
| Règle invalide acceptée en ligne puis échouant hors ligne | Validation à la création, clés exactes, bornes ordonnées, types numériques/texte et refus HTTP 422 des deux côtés | Fixtures `acceptance-cases.json` et `acceptance-rules.json` exécutées par pytest et Vitest ; bibliothèque de modèles à approuver. |
| Instrument expiré utilisé | Politique du modèle et blocage/dérogation tracée | `test_expired_instrument_blocks_execution` ; PQ terrain avec instruments réels. |
| Écrasement lors de synchronisation | Hash, version, idempotence limitée à l'utilisateur/appareil, receipt et conflit | `test_sync.py` dont `test_sync_receipt_replay_is_scoped_to_user_and_device`, E2E offline Chromium/Firefox/WebKit ; soak multi-jours et appareils cible restants. |
| Grant ou package révoqué réutilisé | Dernier grant/package obligatoire, expiration et révocation vérifiées à la synchronisation, mutations locales bloquées | `test_multi_day_offline_access_enforces_grant_and_package_expiry`, tests de révocation sans repli et `protocol.test.ts` ; effacement à distance impossible. |
| Fuite sur appareil partagé | Coffres chiffrés par utilisateur/appareil, effacement à la déconnexion et espace React réinitialisé | `session.test.ts`, `db.test.ts` et E2E poste partagé ; MDM et procédure de perte restent requis. |
| Pagination incomplète ou filtre RBAC appliqué trop tard | Scope SQL avant `offset`/`limit` et avant les pages keyset, ordre stable, pages bornées et chargement progressif dédupliqué | `test_pagination.py`, `test_search.py`, `test_audit_pagination.py`, `test_imports.py`, `test_execution_policy.py`, tests PostgreSQL de 505 échéances et 205 audits, `pagination.test.ts` et E2E ; volumétrie réelle à confirmer. |
| Signature apposée sur une autre version | Version, ré-authentification, MFA et séparation des tâches | `test_mfa.py`, `test_workflow.py`, `test_reports.py` ; approbation AQ du niveau de signature par marché. |
| Altération ou divergence de l'audit trail | Chaîne canonique, immuabilité ORM/PostgreSQL, domaine dans les détails hashés, pages keyset scopées en SQL et export critique | `test_audit.py`, `test_audit_pagination.py`, `test_postgresql.py`, `test_reports.py` et panneau Audit à la demande ; surveillance et revue périodique procédurale. |
| Doublon ou double effet sous concurrence | Verrous parent avec rechargement `populate_existing`, migration `0009`, unicité des tâches, garde `draft` des rapports et dispatch `SKIP LOCKED` | 9 tests threads sur PostgreSQL réel pour transitions, signatures, tâches, création/finalisation de rapports et notifications. |
| Navigation ou preuve présentée dans un mauvais état | Onglets désactivés pendant `busy`, téléchargements de brouillon bloqués et explications UI | Scénario de course répété 8/8 WebKit et 4/4 Firefox, matrice 59/59 ; revue des formulaires par rôle restante. |
| Fuite entre sites ou prestataires | Scopes appliqués en SQL, expiration, révocation et autorisation avant toute liste de signatures, même vide | `test_site_listing_is_limited_to_active_user_scopes`, `test_asset_children_respect_domain_scope`, `test_signature_list_authorizes_scope_even_when_empty`, `test_operations.py`, `test_pagination.py` ; revue des rôles réels et test d'infiltration externe. |
| Perte de données/pièces jointes ou archive malveillante | Backup signé et chiffré AES-256-GCM par fragments, manifeste/hash, rotation de clés, rollback, chemins sûrs et lectures bornées avec comptage des octets réels | `test_backup.py`, `test_backup_crypto.py`, `test_cli.py` et scénario PostgreSQL réel ; exercice RPO/RTO, rotation procédurale et stockage privé/immuable cible restants. |
| Import partiel, divergent, duplicate ou multi-site mal scopé | Dry-run, atomicité, normalisation, graphe parent, audits après parents, snapshots attendus/réels, correspondance exacte des audits, racines SHA-256, rollback, lot nouveau mono-scope et autorisation de tous les scopes legacy | `test_imports.py` dont parent audité, audit manquant, altération/rollback, rejet multi-site et 205 lots visibles ; test PostgreSQL multi-scopes/NULL ; preuves JSON/CSV. Réconciliation sur les fichiers réels restants. |
| Indisponibilité sous charge | Pool borné et validé, requêtes agrégées/limitées | Test Locust 120 utilisateurs sans erreur ; multi-worker, soak et degradation DSI restants. |
| Exécution Android non conforme | Capacitor, backup système et cleartext désactivés | Tests statiques et build CI ; tests WebView, MDM, gants, caméra et appareils réels restants. |

## 2. Traçabilité URS → spécifications → preuves

| Exigence | Spécification / risque | Preuves automatisées principales | Statut au 26/12/2026 | Action restante |
|---|---|---|---|---|
| URS-01 | `assets.py`, modèles, hiérarchie, pagination scopes | `test_imports.py`, `test_workflow.py`, `test_pagination.py`, exports | Implémenté | PQ des référentiels métiers, volumes réels et QR/DataMatrix fournisseurs. |
| URS-02 | Imports atomiques, inventaire et réconciliation | `test_excel_dry_run_then_atomic_import`, parent final audité, audit manquant et divergence avec rollback, rejet multi-site, preuves JSON/CSV, doublons/cycles/Word et pagination scopée de 205 lots | Partiel | Migrer un échantillon anonymisé complet et réconcilier volumes/empreintes réelles. |
| URS-03 | Modèles et critères | `test_acceptance.py`, `test_fields.py`, `test_execution_policy.py`, fixtures partagées, différentiel 1001 cas, `test_canonical.py`, exécution séquentielle et séparation rédacteur/approbateur | Implémenté | Approuver les bibliothèques de modèles FR/EN et les cas métier limites. |
| URS-04 | Workflows versionnés et tâches | `test_workflows.py`, délégation et transitions signées | Implémenté | Paramétrer et valider les circuits de chaque site/type. |
| URS-05 | Signatures et MFA | `test_mfa.py`, `test_key_rotation.py`, rapports | Partiel | Faire approuver la politique de signature par pays/marché. |
| URS-06 | Offline PWA/Android | `test_sync.py`, 37 tests Vitest dont `session.test.ts`/`protocol.test.ts`, 59 E2E Playwright, APK CI non signé | Partiel | OQ/PQ WebView/appareils/MDM, signature de l'artefact et soak offline réel multi-jours. |
| URS-07 | Résultats et corrections | `test_workflow.py`, conflits et dérive d'horloge | Implémenté | Exécuter les cas limites propres aux protocoles approuvés. |
| URS-08 | Écarts et blocage | `test_open_deviation_prevents_closure` | Implémenté | PQ des impacts et approbations AQ réels. |
| URS-09 | PDF/A-3B et dossiers | `test_reports.py`, altération et inspection | Partiel | Vérifier PDF/A avec l'outil archives cible, signature et politique des données brutes. |
| URS-10 | Alertes et dashboard | `test_requalification_policy.py`, `test_execution_policy.py`, `test_operations.py`, `test_dashboard.py`, `test_cli.py`, keyset PostgreSQL de 505 échéances et E2E d'édition des seuils | Partiel | Valider destinataires, fuseaux, activation/supervision du scheduler externe et charge SMTP cible. |
| URS-11 | Recherche/inspection | `test_search.py` sur huit familles et curseurs, exports scopés de 501 lignes, snapshot template/workflow/tasks, filtre typé et panneau de traceability | Partiel | PQ avec un inspecteur, qualification du tableur/archive ; le contenu interne des loggers n'est pas indexé en full-text. |
| URS-12 | Audit trail | `test_audit.py`, `test_audit_pagination.py` (505 événements visibles et exports critiques), pages PostgreSQL de 205 événements, triggers et rate-limit | Implémenté | Réviser la procédure de revue de l'audit trail et synchronisation du temps. |
| URS-13 | RBAC/comptes externes | `test_auth.py`, `test_mfa.py`, `test_pagination.py`, revue CSV | Partiel | SSO/MDM, provisionnement et revue périodique DSI/AQ avant généralisation. |
| URS-14 | Backup/restauration/archive | `test_backup.py`, `test_backup_crypto.py`, `test_cli.py` : maintenance, AES-GCM multi-fragments, rotation, altération, rollback, legacy opt-in et flux ZIP bornés | Partiel | Qualifier stockage privé/immuable, copie hors volume, gestion/rotation des clés, restauration PostgreSQL cible, scheduler et exercice RPO/RTO. |
| URS-15 | API/FR/EN/environnements | OpenAPI de test, tests canoniques et E2E FR/EN | Implémenté | Geler la référence API et séparer les accès aux environnements. |
| URS-16 | H-MAX | Ancien run de 120 utilisateurs, 4 sites, 2 000+2 000 objets, 0 échec ; paginations keyset de 205 recherches, 205 audits, 205 imports, 501 exports et 505 échéances, chargement progressif E2E | Partiel | Rejouer la charge sur le commit final, confirmer seuils de latence, multi-worker, soak et volumétrie annuelle réelle. |
| URS-17 | FOSS/on-premise/sécurité | `npm audit` 0, `pip-audit` hors CVE documenté, configurations non root | Partiel | Builder/scaner les images, revue licences et test réseau sur l'infrastructure DSI. |
| URS-18 | Cycle de vie GAMP 5 | Présents documents et CI | Partiel | Approbations, formation, IQ/OQ/PQ cibles, rapport signé et procédure de revalidation. |

## 3. Règles de couverture

1. Chaque exigence Must conserve un identifiant dans tout changement ultérieur.
2. Un test automatisé ne remplace pas le résultat attendu approuvé, la donnée de test contrôlée ou la signature du valideur.
3. Tout écart de test est enregistré avec impact, correction, retest et approbation AQ.
4. Les fonctions non implémentées ne sont pas cochées par analogie avec un autre produit.

# Formation, changements, revalidation et limites

- Version : 0.7
- Date : 26 décembre 2026
- Statut : procédures à approuver et à rendre applicables dans le QMS

## 1. Formation et habilitation

Avant l'accès, chaque utilisateur suit une formation selon son rôle : exécution et hors ligne, revue, approbation AQ, administration, inspection ou exploitation. La formation utilise des données non GxP et couvre ALCOA+, mots de passe/MFA, corrections, écarts, conflits, perte d'appareil et interdiction du partage de compte. Le formateur et l'utilisateur enregistrent date, version, résultat et habilitation. Une ré-habilitation est requise après changement significatif, écart ou période d'inactivité définie par l'AQ.

## 2. Gestion des changements

Tout changement de code, modèle, workflow, rôle, interface, infrastructure, clé, dépendance ou procédure suit : demande et motif, analyse d'impact réglementaire/risques, approbation, développement et revue, tests de non-régression, migration/rollback, formation, déploiement et clôture. La matrice `05-risques-tracabilite.md` est mise à jour avec les nouvelles preuves. Les urgences suivent le même enregistrement a posteriori dans le délai QMS approuvé.

Les versions sont immuables après approbation. Une correction de modèle ou workflow crée une nouvelle version ; elle ne modifie pas les protocoles déjà signés. Les dépendances sont verrouillées et auditées. Les images et artefacts sont identifiés par empreinte.

## 3. Revue périodique et revalidation

Revalider tout ou partie du système après changement majeur, défaut de données, incident de sécurité, migration, changement d'usage ou de marché. La revue périodique, à une fréquence définie par l'AQ, couvre audit trail, droits et comptes externes, erreurs, conflits hors ligne, capacité, backup/restauration, certificats/clés, dépendances et écarts ouverts. La portée de revalidation est documentée selon l'impact ; elle n'est pas automatiquement limitée à un smoke test.

## 4. Limites connues et contrôles compensatoires

| Limite | Impact | Contrôle requis |
|---|---|---|
| Révocation hors ligne | Une révocation est appliquée à la prochaine synchronisation, mais les données déjà téléchargées ne sont pas effacées à distance ; le client bloque les nouvelles mutations après expiration | Durée de grant minimale acceptable, MDM, récupération d'appareil et gestion d'incident. |
| Appareil partagé | Les coffres sont isolés par utilisateur/appareil et la déconnexion efface les données de l'utilisateur ainsi que son espace React, sans effacer les autres coffres | Déconnexion complète entre opérateurs, contrôle MDM et procédure de perte de device. |
| Pagination par offset | Les listings métier par offset ne forment pas un snapshot transactionnel ; des écritures concurrentes peuvent déplacer les éléments entre deux chargements. Recherche, audits, imports et exports utilisent désormais des curseurs keyset | Ordre stable et déduplication côté client, refresh explicite, export contrôlé ; documenter toute extraction qui doit être un snapshot figé. |
| Enrôlement MFA hors ligne | Non implémenté | Enrôlement en ligne uniquement et nouvelle authentification avant nouveau package selon politique. |
| SSO OIDC/SAML/LDAP | Non implémenté ; login/mot de passe local et MFA TOTP disponibles | Décision DSI/AQ, provisionnement/révocation et contrôles compensatoires avant généralisation. |
| Row-level security PostgreSQL | Non implémentée ; scopes applicatifs appliqués en SQL | Tests d'isolation, revue des rôles DB et moins de privilèges ; décision sur une défense en profondeur supplémentaire. |
| Loggers propriétaires | Seuls les mappings CSV/JSON/XML documentés et testés sont couverts | Spécification par modèle, unités, fuseau, intégrité et validation métrologie. |
| PDF/A et archives | PDF/A-3B généré, mais politique de conservation et incorporation des bruts non décidée ; nouveaux backups `.qserve` signés et chiffrés, ZIP legacy refusé par défaut | Validation archives/AQ par marché, stockage privé/immuable, TLS/RBAC/gestion/rotation des clés et durée applicable. |
| Recherche et données brutes | Recherche keyset sur huit familles et métadonnées des bruts ; le contenu interne des fichiers de loggers n'est pas indexé en full-text. Chaque page de brut rehash/rescanne le fichier | Supervision des volumes et optimisation par index/curseur seulement avec preuves d'intégrité équivalentes ; spécifier tout besoin de recherche dans les records. |
| UX et accessibilité | Le gating par rôle et l'autorisation serveur sont implémentés ; audit WCAG complet non réalisé | Revue UX par rôle, clavier/screen reader/zoom 400 % et tests utilisateurs. |
| Planification des alertes | Seuils configurables, évaluation manuelle/API/CLI et exemples systemd externes désactivés, sans scheduler interne activé | Approuver et qualifier le planificateur, fuseaux, déduplication, exclusion pendant maintenance/backup et supervision des exécutions. |
| Source de temps fiable | Horodatage UTC de l'application ; autorité de temps/PKI RFC 3161 externe non fournie | Source de temps DSI approuvée, surveillance de dérive et décision sur l'horodatage qualifié par marché. |
| Backup planifié | Aucun timer activé ; script externe qui arrête les écrivains, crée/vérifie le backup chiffré et redémarre par trap | Fenêtre de maintenance contrôlée, activation et supervision du scheduler par changement validé, copie immuable séparée et exercice de restauration. |
| Docker et Android | Compose non exécuté dans le sandbox ; APK release non signé produit par la CI, sans test device | Qualification infrastructure/appareils cibles et signature contrôlée de l'artefact. |
| Performance | Ancien run sur 4 CPU et worker unique, antérieur à la revue finale | Rejouer sur le commit candidat, seuils approuvés, multi-worker, soak, réseau dégradé et supervision. |
| IA | Mistral 5 Flash utilisé seulement comme aide au développement | Revue humaine ; aucun appel IA dans le runtime de production. |

## 5. Fin de vie

Après approbation, exporter la base, les fichiers, les manifestes, les signatures, l'audit trail et les listes de workflows/tâches avec la fonction archive. Le conteneur `.qserve` est chiffré avec la clé courante et le ZIP interne reste signé. Vérifier les empreintes, déchiffrer seulement dans la zone de contrôle autorisée et contrôler l'absence de secrets MFA/token dans l'export. Conserver dans un format lisible pendant la durée réglementaire approuvée, puis désactiver les accès et préserver les preuves de destruction/archivage selon le QMS.

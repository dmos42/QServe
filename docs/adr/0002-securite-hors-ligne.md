# ADR-0002 — Sécurité et intégrité du hors ligne

- Statut : accepté pour le POC
- Date : 26 décembre 2026

## Décision

Le client chiffre son coffre local avec AES-GCM. La clé est dérivée du mot de passe avec PBKDF2 et un sel aléatoire ; elle n’est ni stockée ni transmise. Une autorisation hors ligne signée par le serveur lie utilisateur, appareil, rôles, périmètre et expiration.

Chaque opération locale possède un identifiant UUID, une version de base, un horodatage appareil et un hash chaîné. Le serveur vérifie le hash, l’autorisation, la version et l’idempotence dans une transaction. Tout conflit conserve le paquet local et exige une résolution explicite.

Les pièces jointes sont chiffrées localement. Leur empreinte SHA-256 du contenu original est vérifiée par le serveur avant stockage immuable. Les horodatages appareil sont conservés mais ne remplacent pas l’horodatage serveur ; une dérive impose une revue avant clôture.

## Limites à traiter avant production

- Le MDM doit imposer chiffrement de l’appareil, verrouillage, détection des appareils racine et synchronisation de l’horloge.
- Les appareils partagés exigent une déconnexion complète et l’effacement vérifiable du coffre entre opérateurs.
- La clé privée de signature serveur doit être portée par un secret orchestrateur ou un HSM interne, jamais dans le code ou les logs.
- La validation PDF/A doit être exécutée avec un validateur indépendant avant approbation du dossier de validation.
- Les tests sur appareils Android réels et navigateurs supportés restent à exécuter ; le conteneur Capacitor ne remplace pas cette qualification.

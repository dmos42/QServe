# Hypothèses maximales H-MAX

Ces hypothèses servent à éviter un sous-dimensionnement. Elles ne valent pas validation métier, réglementaire ou budgétaire.

| Sujet | Hypothèse de travail | Validation requise |
|---|---|---|
| Hors ligne | Plusieurs jours, reprise après interruption et appareil potentiellement partagé | Métiers, DSI et AQ |
| Concurrence | Édition et synchronisation simultanées sur plusieurs appareils | Tests de charge et AQ |
| Workflows | Étapes parallèles et séquentielles, rejet, délégation et double vérification | Métiers et AQ |
| Signatures | Niveau de ré-authentification le plus élevé applicable à chaque action | AQ / Affaires réglementaires / DSI |
| Conservation | Durée la plus longue applicable aux trois activités | AQ / Affaires réglementaires |
| Archivage | Capacité PDF/A-3, originaux séparés, empreintes et manifeste | AQ et archives |
| Migration | Tous les formats et le volume maximal estimé | Propriétaires des données |
| Disponibilité | Scénario de service le plus exigeant entre les sites | DSI et métiers |
| RPO / RTO | Aucune valeur contractuelle inventée ; architecture devant permettre les cibles les plus strictes | DSI et AQ |
| Support | Scénario d'astreinte le plus exigeant pour chiffrer le coût complet | DSI et sponsor |
| Formats terrain | QR, DataMatrix, Code 128, codes fournisseurs et formats de loggers variés | Métiers et métrologie |
| Environnements | Gants, salle propre, tactile, stylet et luminosité variable | Utilisateurs terrain |

## Règles d'utilisation

1. Les tests doivent inclure les cas limites et les scénarios dégradés, pas uniquement le chemin nominal.
2. Une hypothèse H-MAX ne doit pas devenir une exigence contractuelle sans validation.
3. Les valeurs réglementaires, durées de conservation, RPO et RTO ne sont jamais déduites automatiquement du scénario maximal.
4. Tout écart entre le POC et la cible de production doit être consigné dans la matrice de traçabilité.

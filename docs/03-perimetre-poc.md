# Périmètre et critères des POC

## Objectif

Comparer deux architectures FOSS sur un parcours vertical IQ/OQ représentatif, puis mesurer les développements restants pour atteindre tous les « Must » en production.

## Parcours commun

1. Connexion avec identifiant et mot de passe.
2. Consultation d'un équipement, de sa hiérarchie et de ses instruments.
3. Vérification de la validité d'étalonnage et du statut de qualification.
4. Téléchargement d'un protocole IQ/OQ approuvé et de son manifeste d'intégrité.
5. Exécution hors ligne sur Android et sur un navigateur Windows/PC.
6. Saisie de résultats, calcul des critères, photo, QR code et pièce jointe.
7. Correction motivée sans effacement de la valeur initiale.
8. Création d'un écart et blocage de la clôture avant approbation AQ.
9. Synchronisation avec détection des doublons et des conflits, sans écrasement silencieux.
10. Revue, signatures et génération du rapport et du dossier d'inspection.
11. Export de l'audit trail et vérification des empreintes.

## Filières à comparer

- **Filière A** : ERPNext/Frappe pour les référentiels et workflows, ODK pour l'exécution hors ligne.
- **Filière B** : eLabFTW pour les enregistrements et signatures, ODK pour l'exécution hors ligne.
- **Challenger** : CommCare à la place d'ODK si la gestion de cas apporte un gain démontré malgré la complexité d'exploitation.

Un socle applicatif commun pourra être développé pour rendre les mesures comparables. Le choix final devra privilégier le nombre minimal de systèmes validés et une chaîne d'audit trail cohérente.

## Tests critiques minimaux

- Authentification, expiration de session, contrôle de rôle et séparation rédacteur/approbateur.
- Intégrité du manifeste de protocole et des fichiers importés.
- Correction, ancienne valeur, motif et immuabilité de l'audit trail.
- Double envoi du même paquet hors ligne et reprise après interruption.
- Conflit de version, horloge appareil déréglée et rejet de synchronisation.
- Perte de connexion pendant l'envoi d'une pièce jointe.
- Instrument expiré et blocage ou dérogation tracée selon la règle du modèle.
- Écart non approuvé empêchant la clôture.
- Modification après signature rendant la version courante non signée.
- Restauration de sauvegarde et export complet d'un dossier.
- Tests de charge représentatifs du nombre d'utilisateurs et de dossiers ciblés.

## Definition of done du POC

Le POC est terminé uniquement si les tests automatisés passent, les scénarios dégradés sont démontrés, les journaux et empreintes sont vérifiables, les limites de sécurité sont documentées et une estimation des développements restants est produite. Il ne sera pas présenté comme validé GxP ou prêt pour des données réelles de production sur cette seule base.

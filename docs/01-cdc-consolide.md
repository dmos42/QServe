# Cahier des charges consolidé — base de travail

- Version : 0.2
- Date : 26 décembre 2026
- Statut : base de développement, à faire valider par le sponsor, l'AQ, les Affaires réglementaires et la DSI.

## 1. Objectif

Dématérialiser le cycle protocole → exécution → résultats → écarts → rapport → approbation → clôture, tout en assurant la traçabilité ALCOA+, les exigences FDA 21 CFR Part 11 et EU Annexe 11, la préparation des inspections et le pilotage des requalifications.

## 2. Décisions arrêtées

- Solution interne Pierre Fabre, sans commercialisation.
- Logiciels FOSS uniquement ; licences copyleft acceptées sous réserve de la revue juridique.
- Hébergement on-premise ; aucun appel à un service externe pendant l'exécution en production.
- Mistral 5 Flash employé uniquement comme aide au développement, avec revue humaine ; aucun appel IA dans le runtime.
- Services d'entreprise existants utilisables pour l'annuaire, le SSO, la MFA et le MDM.
- Authentification initiale du POC simplifiée : identifiant et mot de passe.
- Cible de production : tous les « Must », sans se limiter à un pilote fonctionnel restreint.
- Premier parcours de preuve : IQ/OQ d'un équipement sur Android et navigateurs Windows/PC.
- Deux architectures FOSS à comparer : ERPNext/Frappe + ODK et eLabFTW + ODK, avec CommCare en challenger ciblé.

## 3. Organisation et volumétrie

- Tous les sites et toutes les activités : pharmaceutique, dermo-cosmétique/cosmétique et dispositifs médicaux.
- Plus de 100 utilisateurs simultanés, plus de 25 par site, et des prestataires externes.
- Centaines à milliers d'équipements, locaux, utilités, instruments, procédés, produits et systèmes informatisés.
- Milliers de protocoles et rapports par an.
- Migration potentielle de classeurs Excel, documents Word, rapports PDF, pièces jointes et données brutes.

Ces valeurs remplacent les estimations initiales du brouillon lorsqu'elles sont plus élevées. Les valeurs exactes restent nécessaires pour le dimensionnement définitif de l'infrastructure et de la migration.

## 4. Périmètre fonctionnel cible

### Domaines

Équipements DQ/IQ/OQ/PQ, locaux et utilités, procédés/PPQ/CPV, nettoyage, transport/conditionnement, systèmes informatisés GAMP 5/CSA et méthodes analytiques.

### Fonctions « Must »

- Référentiels hiérarchiques, identifiants uniques, QR codes, statuts de qualification et validité d'étalonnage.
- Imports Excel initiaux et migration documentée des documents existants.
- Modèles versionnés et approuvés, champs typés, critères d'acceptation, pré-remplissage et documents FR/EN.
- Circuits paramétrables par type et par site, tâches, notifications, rejets motivés et verrouillage des versions approuvées.
- Signatures avec ré-authentification, manifestation, liaison à la version signée et visibilité dans le PDF.
- Exécution guidée sur tablette et PC, hors ligne avec synchronisation contrôlée, scan, photos, pièces jointes et imports de données brutes.
- Calcul des conformités, contrôle des instruments, corrections avec ancien état et motif, suspension et reprise.
- Écarts reliés aux étapes, impact, approbation AQ et blocage de clôture tant qu'ils ne sont pas approuvés.
- Rapports automatiques, conclusion validée, PDF/A signé et mise à jour du statut de qualification.
- Planification des requalifications, alertes paramétrables et tableaux de bord.
- Recherche, mode inspection en lecture seule, journal des consultations et export du dossier avec audit trail.
- Audit trail horodaté, non modifiable, avec ancienne/nouvelle valeur et motif ; aucune suppression physique des enregistrements GxP.
- Contrôle d'accès par rôle et site, comptes externes limités, revue des droits, chiffrement et journalisation de sécurité.
- Sauvegarde, restauration testée, continuité, archivage long terme et export de fin de vie.
- API documentée, interface FR/EN et environnements de test distincts.

### Hors périmètre initial

Workflow complet CAPA/contrôle des changements, intégrations QMS/GMAO/ERP/LIMS/MES, signature qualifiée eIDAS, commercialisation et fonctions IA en production.

## 5. Exigences de validation de l'application

Classification GAMP 5 à confirmer par analyse de risques. Les composants configurés et les développements spécifiques devront être distingués. Les livrables comprennent URS, spécifications, analyse de risques, tests IQ/OQ/PQ ou approche CSA, matrice de traçabilité, rapport de validation, gestion des changements, formation et procédure de revalidation.

Un POC ou une suite de tests automatisés ne constitue pas, à lui seul, une validation de production.

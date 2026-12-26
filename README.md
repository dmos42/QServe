# QServe

QServe est une application interne FOSS destinée à la gestion des protocoles et rapports de qualification / validation dans les environnements réglementés de Pierre Fabre.

## État du dépôt

Le commit initial pose le cadre fonctionnel, les hypothèses de dimensionnement et le périmètre des preuves de concept. L'application n'est pas encore déclarée utilisable en production à ce stade.

## Documents de référence

- [Cahier des charges consolidé](docs/01-cdc-consolide.md)
- [Hypothèses maximales H-MAX](docs/02-hypotheses-hmax.md)
- [Périmètre et critères des POC](docs/03-perimetre-poc.md)
- [Décisions d'architecture](docs/adr/)

## Contraintes structurantes

- Logiciels libres uniquement pour la solution développée.
- Hébergement on-premise et aucun appel à un service externe pendant l'exécution en production.
- Mistral 5 Flash utilisé uniquement comme aide au développement, jamais comme composant runtime.
- Services d'entreprise existants utilisables pour le SSO, la MFA et le MDM.
- Interface et documents en français et en anglais.
- Cible finale : toutes les exigences « Must » du cahier des charges, avec validation GAMP 5 documentée.

La conformité réglementaire ne résulte pas du seul code : elle dépend aussi de la configuration, de l'infrastructure, des procédures, de la formation, de la migration et de la validation de l'usage prévu.

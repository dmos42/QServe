# ADR-0001 — Socle GxP commun avec adaptateurs FOSS

- Statut : accepté pour le développement initial
- Date : 26 décembre 2026

## Contexte

Les filières ERPNext + ODK et eLabFTW + ODK couvrent des parties différentes du besoin. Les assembler directement multiplierait les modèles de données, les identités, les journaux et les périmètres à valider. Le hors ligne et les signatures exigent une chaîne de responsabilité unique.

## Décision

Développer un monolithe modulaire FastAPI et PostgreSQL comme système de référence GxP. Exposer une API OpenAPI unique et des interfaces d’adaptation pour ERPNext, eLabFTW et ODK. Utiliser React, IndexedDB chiffré et Capacitor pour partager le client hors ligne entre Android et les navigateurs Windows/PC.

Le socle local reste utilisable sans adaptation externe. Les adaptateurs doivent utiliser exclusivement des URL internes approuvées et ne peuvent pas devenir des services runtime obligatoires sans nouvelle décision.

## Conséquences

- Un seul audit trail et une seule matrice de permissions font autorité.
- Les conflits hors ligne sont résolu sans écrasement silencieux.
- Les développements spécifiques devront être classés et validés selon GAMP 5.
- Les adaptateurs font l’objet de tests de contrat et de tests d’intégration avant activation.
- Le coût initial est plus élevé qu’une simple configuration, mais le risque d’éclatement des enregistrements GxP est réduit.

# Revue UX et benchmark concurrent heuristique

- Version : 0.2
- Date : 26 décembre 2026
- Statut : analyse documentaire et mesures QServe ; aucune évaluation hands-on des produits concurrents

## 1. Méthode et limites

La revue compare le code et les parcours QServe à des capabilities décrites dans des pages produits publiques de Veeva, MasterControl, Qualio et Greenlight Guru. Les pages ont été consultées le 26 décembre 2026. Aucune démo, aucun tenant et aucune version vendor n'ont été testés. « Non démontré dans les sources » ne signifie donc pas « absent du produit ».

Les mesures QServe proviennent des 59 tests Playwright et de calculs de contraste sur les couleurs rendues. Ils ne constituent ni un audit WCAG complet ni une certification d'accessibilité. Les affirmations marketing des vendors ne sont pas traitées comme des preuves de conformité ou d'utilisabilité.

## 2. Ce que les suites concurrentes rendent visible publiquement

| Produit | Capabilities publiques pertinentes | Conséquence pour QServe |
|---|---|---|
| Veeva Vault | UI par rôle et par tâche, workflows avec assignment automatique, audit trail et e-signatures, accès mobile iOS/Android aux contenus, tâches et dashboards ([source](https://www.veeva.com/products/vault-platform/)) | Conserver une inbox actionable et des actions guidées par rôle ; ne pas se limiter à une liste technique des enregistrements. |
| MasterControl | Documents centralisés et recherchables, historique, audit trail horodaté, e-signatures, accès mobile aux documents, tâches et processus ([documents](https://www.mastercontrol.com/quality/document-control-software/), [mobile](https://www.mastercontrol.com/quality/qms/online/)) | La recherche globale et l'accès terrain sont des attendu de base ; mesurer les parcours, pas seulement la présence des écrans. |
| Qualio | Commentaires dans le document, workflows configurables, chaînes d'approbation, signatures, impact analysis et suivi des retards ([source](https://www.qualio.com/compliance-platform/quality)) | Ajouter à terme revue inline, vues d'impact et escalade des retards ; QServe ne prétend pas couvrir tout l'eQMS. |
| Greenlight Guru | Attributs, recherche et vues partagées/privées, enregistrements liés, reviews parallèles ou séquentielles, co-édition Office/Google et traceability CAPA/document/audit ([documents](https://www.greenlight.guru/document-management-software/), [QMS](https://www.greenlight.guru/quality-management-software)) | Les vues sauvegardées, actions groupées et relations métier sont des pistes prioritaires après les Must de qualification. |

Ces sources démontrent des capabilities générales de QMS. Elles ne démontrent pas, à elles seules, une exécution IQ/OQ hors ligne pendant plusieurs jours, la parité des critères online/offline ou les mesures d'accessibilité de QServe.

## 3. Améliorations QServe apportées pendant cette revue

| Parcours | Avant / risque | Amélioration vérifiée | Limite restante |
|---|---|---|---|
| Recherche | Recherche limitée aux protocoles déjà chargés | Appel à `/api/search`, debounce 300 ms, ignorance des réponses obsolètes, keyset sur huit familles et déduplication `type:id` ; recherche hors ligne locale conservée | Pas de vues sauvegardées ni de full-text dans le contenu interne des loggers. |
| Tâches | Mélange possible des tâches et absence de priorisation | Inbox « My tasks » filtrée par assigné/scope, paginée, pending par défaut, état due/overdue | Les formulaires inutiles à certains rôles peuvent rester visibles ; le serveur refuse correctement l'action. |
| Alertes | Échéances techniques sans politique visible dans le parcours Operations | Seuils par actif éditables avec validation 1–8 valeurs, version optimiste, motif d'audit, rechargement serveur et stades J90/J30/J7/retard dédupliqués | Planificateur et destinataires SMTP cible à qualifier ; pas d'escalade CAPA hors périmètre initial. |
| Données brutes | Lecture difficile au-delà des premiers enregistrements et boutons sans type dans le formulaire d'upload | Pages de 100 avec Previous/Next et position `1–100 of 250` ; boutons `type="button"` et compteur POST à zéro avec fichier sélectionné | Chaque page rehash et rescanne le fichier depuis le début ; optimisation à faire sans affaiblir le contrôle d'intégrité. |
| Rapports | Téléchargement possible d'un brouillon dans l'UI | Boutons PDF/dossier désactivés avant approbation, explication explicite | Le contrôle serveur reste obligatoire et déjà testé. |
| Scanner | Focus pouvant quitter la modale | Piège de focus, Escape, arrière-plan inerte et restauration du focus à l'élément ouvreur | Caméra, gants, luminosité et WebView Android à tester sur appareils réels. |
| Navigation asynchrone | Onglets cliquables pendant `download/openPackage`, avec détachement du panneau lazy | Onglets désactivés pendant `busy`, cohérent avec le contenu déjà inerte | Répétition du scénario : 8/8 WebKit et 4/4 Firefox après correction, puis 59/59 matrice complète. |
| Inspection | Preuves dispersées et risque de collision d'identifiants | Panneau lazy de relations ; signatures/audits filtrés par `(entity_type, entity_id)` ; snapshots template/workflow/tasks | PQ avec inspecteurs et exports archives restant. |
| Accessibilité | Cible summary 23,1875 px, outline 1 px, placeholder 3,707:1 | Cibles 44 px, outline 3 px, placeholder 6,662:1, scroll margins et reflow 320 px | Screen readers, zoom 400 %, contrast forcé, navigation clavier exhaustive et utilisateurs handicapés restent à évaluer. |

Contrastes calculés après correction : bouton primaire 5,473:1, bouton secondaire 14,629:1, badge OK 9,737:1, texte muted sur panel 6,966:1. Les références utilisées sont WCAG 2.2 : cible minimale 24×24 CSS px ([SC 2.5.8](https://www.w3.org/WAI/WCAG22/Understanding/target-size-minimum.html)), contraste texte 4,5:1 ([SC 1.4.3](https://www.w3.org/WAI/WCAG22/Understanding/contrast-minimum)), reflow à 320 CSS px et focus non obscured ([WCAG 2.2](https://www.w3.org/TR/WCAG22/)). QServe vise 44 px sur les contrôles principaux, sans déclarer la conformité à tous les critères.

## 4. Différenciation à prouver, pas à revendiquer

1. **Offline réglementé** : packages signés, grant de 168 h, chiffrement local, replay idempotent scopé utilisateur/appareil, conflits et corrections. C'est un différentiateur potentiel face à des pages vendors qui décrivent surtout un accès mobile en ligne. Un soak réel multi-jours et des tests Android/MDM restent obligatoires.
2. **Parité des critères** : 56 expressions et 33 schémas/évaluations partagés, plus 1001 cas différentiels déterministes avec 0 divergence de JSON canonique. Les règles malformées sont refusées à la création avec HTTP 422.
3. **FOSS/on-premise** : aucun appel runtime à une IA ou à un service externe. Cela peut réduire la dépendance vendor, mais pas les coûts de développement, validation, exploitation et support.
4. **Traceability d'exécution** : relation protocole → résultat → déviation → signature/audit → rapport, avec filtre de scope global. Elle doit être comparée en démo à la navigation par enregistrements liés des suites établies.

## 5. Plan de comparaison hands-on à exécuter avec les finalistes

Utiliser le même jeu anonymisé et le même script de démonstration pour chaque produit. Ne pas attribuer de note avant cette exécution.

1. Créer un modèle avec bornes, `contains` et expression ; tenter une règle invalide puis exécuter le même protocole online et offline.
2. Exécuter deux heures en mode avion, avec photo/QR, correction, conflit de version et reprise de pièce jointe.
3. Traiter une inbox de 100 tâches avec retards, délégation et séparation rédacteur/approbateur.
4. Retrouver un enregistrement au-delà de la première page, puis naviguer de l'asset au résultat brut, à sa signature et à l'audit correspondant.
5. Terminer un rapport, vérifier le blocage d'un brouillon et exporter le dossier d'inspection.
6. Réaliser tout le parcours au clavier, avec screen reader, à 320 px et à 400 % de zoom ; mesurer focus, contraste, noms accessibles et erreurs compréhensibles.
7. Chronométrer backup, vérification et restauration, puis évaluer la charge d'administration et les compétences requises.

Pondération proposée pour l'atelier : couverture des Must 25 %, offline 20 %, intégrité/traçabilité 20 %, accessibilité 15 %, efficacité utilisateur 10 %, effort d'exploitation/validation 10 %. Les coûts sur cinq ans doivent être ajoutés après chiffrage DSI/AQ, sans note implicite dans ce document.

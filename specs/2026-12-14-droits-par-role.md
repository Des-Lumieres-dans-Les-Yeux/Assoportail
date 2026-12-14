# Spec : droits par rôle et contrôle des pages sans droit

Date : 2026-12-14 — Statut : exécutée

## Contexte

Une cinquantaine de pages réservées aux comptes connectés ne vérifiaient que
la connexion : le menu masquait les modules sans droit, mais l'URL restait
ouverte. Les droits étaient portés par chaque compte (cases de la fiche
membre), ce qui rendait la vue d'ensemble impossible. Demande utilisateur :
corriger ces pages et ajouter une page de gestion des droits par le bureau,
par profil (bureau, membre actif, membre soutien) et par catégorie.

Arbitrages utilisateur du 2026-12-14 :

1. **Rôle seul** : la matrice décide pour tous ; les cases de la fiche membre
   disparaissent, les réglages individuels sont abandonnés.
2. **Bureau non modifiable** : colonne affichée cochée et grisée.

## Périmètre

- §1 matrice rôle × catégorie et lecture des droits ;
- §2 page « Droits par rôle » ;
- §3 contrôle de toutes les pages connectées ;
- §4 documents ;
- §5 fiche membre et synchro HelloAsso ;
- §6 migration.

Hors périmètre : niveaux de droit par catégorie (lecture / écriture) — une
catégorie ouvre ses pages et les actions que le module protège par
`permission_required` ; les actions `bureau_required` le restent.

## §1 Matrice

- Table `role_permissions` : une ligne par rôle réglable (`member`,
  `soutien`), liste JSON des catégories.
- `User.has_permission` lit les droits du rôle (cache par requête) ; le
  bureau a tout. Sans ligne enregistrée, un rôle a ses droits par défaut
  (membre actif : tout sauf membres / trésorerie / mailing ; soutien : rien).
- Membres, trésorerie et mailing ne sont jamais accordés hors bureau : toutes
  leurs pages sont `bureau_required`, une case n'y ouvrirait rien.

## §2 Page « Droits par rôle »

- `/members/droits`, `bureau_required`, lien depuis la liste des membres et
  depuis le formulaire membre.
- Tableau catégories × rôles ; colonne bureau cochée et grisée ; catégories
  réservées au bureau affichées « Réservé au bureau ». Nombre de comptes
  actifs par rôle, date et auteur de la dernière modification.
- L'enregistrement prend effet à la requête suivante, pour tous les comptes
  du rôle. Modèle audité (`__auditable__`).

## §3 Contrôle des pages

- Les pages auparavant protégées par la seule connexion exigent la
  catégorie de leur module (centres, événements, machines, réunions,
  sondages, tâches, galerie ; dépôt de média d'événement : événements).
- Pages communes à tout compte : tableau de bord, profil, gestion du compte
  (mot de passe, 2FA, déconnexion), notifications, téléchargement d'un
  document (contrôlé par type, §4).
- Filet de sécurité : hors bureau, une page connectée qui ne déclare aucun
  droit et n'est pas commune est refusée (403, journalisée). Un test vérifie
  qu'aucune page n'est dans ce cas.
- Remplace la garde « soutien » du lot de durcissement : le soutien suit la
  matrice comme les autres rôles.

## §4 Documents

- Factures, justificatifs, reçus fiscaux : trésorerie (donc bureau) ;
  conventions : centres ; documents de machine : machines ; autres types :
  au moins une catégorie accordée. Le déposant ouvre toujours ses fichiers.

## §5 Fiche membre, synchro

- Plus de cases de permissions ; une note renvoie à la page « Droits par
  rôle ». Une liste soumise est ignorée.
- Synchro HelloAsso et qualification : seul le rôle est posé.

## §6 Migration 0057

- Upgrade : création de `role_permissions` avec les droits par défaut, puis
  suppression de `users.permissions`.
- Downgrade : colonne recréée, chaque compte reçoit les droits de son rôle
  (bureau : tout), table supprimée.

## Tests

- `tests/unit/test_droits_par_role.py` : matrice, page, contrôle de chaque
  ancienne page « connexion seule », invariant « aucune page sans droit »,
  documents.
- `tests/unit/test_schema_migrations_alignes.py` : migrations = modèles.
- Tests existants adaptés : les droits d'un test se règlent par rôle
  (`tests.conftest.set_role_permissions`).

# Spec : Lien du post LinkedIn dans le journal de publication

Date : 2026-12-18 — Statut : validée (demande user 2026-12-18)

## Contexte

Le journal de publication (détail d'un post social) affiche un lien « Voir » vers
le post publié à côté du badge OK pour WordPress, Facebook et Instagram
(`remote_url` renseigné par chaque publisher), mais pas pour LinkedIn :
`_publish_linkedin` laisse `remote_url` vide avec le commentaire « LinkedIn
doesn't return a direct URL ». L'API Posts de LinkedIn renvoie pourtant l'URN du
post dans l'en-tête `x-restli-id` (déjà stocké dans `remote_id`) : l'URL publique
se construit depuis — `https://www.linkedin.com/feed/update/<urn>`, motif résolveur
qui fonctionne pour `urn:li:ugcPost:` comme pour `urn:li:share:` (référence URN
LinkedIn + retours d'expérience publics). Demande user 2026-12-18 : « le lien vers
le post est ajouté à côté, mais pas pour linkedin. C'est possible d'ajouter cela ? »

## Périmètre

- §1 : le publisher LinkedIn renseigne `remote_url` pour les nouvelles publications.
- §2 : propriété `post_url` sur `SocialPublishLog` — couvre l'historique (lignes
  déjà publiées avec `remote_id` URN mais `remote_url` vide).
- §3 : le template du journal utilise `post_url` au lieu de `remote_url` brut.
- NE couvre PAS : migration de backfill des lignes existantes (la propriété §2 les
  couvre à l'affichage ; les données en base restent telles quelles) ; les autres
  plateformes (leur `remote_url` est déjà renseigné) ; aucun appel API
  supplémentaire (la Posts API ne fournit pas de champ permalink).

## §1 Publisher LinkedIn : remote_url construit depuis l'URN

- `_publish_linkedin` retourne
  `remote_url = f"https://www.linkedin.com/feed/update/{post_urn}"` quand
  l'en-tête `x-restli-id` de la réponse POST `/rest/posts` est présent.
- En-tête absent ou vide → `remote_url` reste `""` (aucune URL fantaisiste ;
  `remote_id` inchangé).
- Les deux chemins de publication (tâche globale `publish_post` et retry par
  plateforme `publish_to_platform`) passent par `_dispatch_publish` → couverts
  sans modification additionnelle.

## §2 Propriété post_url sur SocialPublishLog

- `post_url` (propriété lecture seule, type `str | None`) :
  1. `remote_url` s'il est renseigné (non vide) ;
  2. sinon si `platform == "linkedin"` et `remote_id` commence par `urn:li:` →
     URL construite depuis `remote_id` ;
  3. sinon `None`.
- Lecture seule : aucune écriture en base (l'historique n'est pas migré).

## §3 Template du journal

- `app/blueprints/social/templates/social/detail.html` : le lien « Voir » des
  logs au statut success est conditionné à `log.post_url` et pointe dessus
  (remplace `log.remote_url`).
- Effet : un log LinkedIn historique (remote_url vide, remote_id URN) affiche
  le lien ; un log sans URL dérivable n'affiche toujours rien.

## Tests

- §1 : dans `tests/unit/test_social_linkedin.py` — le stub `linkedin_publish_api`
  renvoie déjà `x-restli-id: urn:li:ugcPost:TEST` ; nouveau test :
  `_publish_linkedin` retourne
  `remote_url == "https://www.linkedin.com/feed/update/urn:li:ugcPost:TEST"` ;
  second test : en-tête absent (stub en erreur ou header retiré) →
  `remote_url == ""`. TDD rouge d'abord.
- §2 : tests unitaires de la propriété — 4 cas : `remote_url` prioritaire ;
  linkedin + remote_id `urn:li:` → URL construite ; linkedin + remote_id sans
  préfixe `urn:li:` → None ; autre plateforme sans remote_url → None.
- §3 : étendre le test de rendu du journal s'il existe déjà
  (`tests/unit/test_social_publish.py`) ; sinon test de rendu minimal de
  detail.html avec un log LinkedIn historique (remote_url vide, remote_id URN)
  → le href du lien « Voir » est l'URL construite.
- Anti-vacuité : le test §1 doit échouer sur le code d'origine (`remote_url == ""`).
- En fin de run : suite complète du projet (recette
  `references/assoportail-local-tests.md`) + `ruff check` + `ruff format`.

## Hors périmètre (noté, non tranché)

- Backfill SQL des `remote_url` historiques — inutile pour l'affichage (§2) ;
  à ne faire que si un export ou l'API a besoin des URLs en base.
- Vérification empirique qu'un URN réel redirige bien vers le post — nécessite
  un post réel sur le compte LinkedIn de l'asso ; à confirmer à la première
  publication après déploiement.
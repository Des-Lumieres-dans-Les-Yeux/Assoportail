# Spec — HelloAsso P5 : lien de renouvellement d'adhésion (pointage)

Date : 2026-12-11. Statut : **approuvée** — maquettes validées par l'utilisateur
le 2026-12-11 (« ok, ça me va »). Spec maîtresse :
`specs/2026-12-09-helloasso-integration.md` §5 P5 (« pointage » : le bureau
enregistre l'URL de la campagne d'adhésion ; elle est affichée au membre et
ajoutée aux emails de rappel J-30/J-7 — aucune création de compte, aucune
synchro côté renouvellement).

## Contexte vérifié (fichier:ligne)

- `HelloAssoSettings` — singleton id=1, table `helloasso_settings`,
  `get()` auto-crée la ligne : `app/models/helloasso.py:174-214`.
- Formulaire réglages : `HelloAssoSettingsForm` —
  `app/blueprints/members/forms.py:198-207` ; écran et sauvegarde :
  `app/blueprints/members/routes.py:1113-1136` ; gabarit :
  `app/blueprints/members/templates/members/helloasso_settings.html`.
- Profil membre, section « Mes cotisations » :
  `app/blueprints/members/templates/members/profile.html:124-150`
  (`list-group list-group-flush border rounded`, max-width 30rem).
- Email de rappel : `send_membership_expiry_email` —
  `app/services/mailer.py:57-75` (corps texte brut, paramètre `portal_url`).
- Tâche quotidienne : `check_membership_expiry` —
  `app/tasks/reminders.py:13-63` (seuils `[30, 7]`, appelle le mailer).
- Garde anti-XSS http(s) sur URL stockée : déjà écrite pour l'URL tombola P4
  (commit 86d165e) — **réutiliser le même motif**, ne pas inventer un validateur.

## Micro-décisions

- **MD-1** — Colonne `helloasso_settings.renewal_url` `String(500)`, nullable.
  Migration **0056**, `down_revision = "0055"` (vérifier la tête réelle avant
  d'écrire). Downgrade : suppression de la colonne.
- **MD-2** — Validation formulaire : champ **optionnel** ; si non vide, doit
  commencer par `http://` ou `https://` (garde anti-XSS, même motif que P4) ;
  sinon erreur de formulaire. Vide = masqué partout.
- **MD-3** — Profil : bouton « Renouveler mon adhésion »
  (`btn btn-outline-primary btn-sm` + icône `bi-arrow-repeat`), aligné à droite
  du titre « Mes cotisations », affiché **uniquement si** `renewal_url` non
  vide ; `target="_blank" rel="noopener"` ; `href` = l'URL stockée. Affiché
  même sans cotisation au portail (cas « adhérer »). Maquette 01, états A/B.
- **MD-4** — Email : paramètre optionnel `renewal_url: str | None = None` sur
  `send_membership_expiry_email` ; si renseigné, ajouter après le paragraphe
  portail : « Renouveler directement sur HelloAsso :\n{url}\n\n ». Le corps
  existant et l'objet sont inchangés. `check_membership_expiry` lit
  `HelloAssoSettings.get().renewal_url` **une fois par run** et le transmet.
  Maquette 03, états A/B.
- **MD-5** — Écran réglages : champ « Lien de renouvellement (campagne
  HelloAsso) » (`input type="url"`, placeholder `https://www.helloasso.com/...`)
  entre « Première date à importer » et l'alerte watermark ; texte d'aide
  selon maquette 02.
- **MD-6** — Pas de backfill, aucun appel API HelloAsso, aucune tâche beat
  nouvelle. Le code P3 (dons) et P4 (tombola) n'est pas touché.

## Exigences

- **R1** — Migration 0056 conforme MD-1 ; chaîne de révisions intacte.
- **R2** — Formulaire + route : le champ est persisté à l'enregistrement ;
  un envoi vide efface la valeur ; une URL à schéma non-http(s) est refusée
  (flash d'erreur, rien n'est persisté).
- **R3** — Bouton profil conforme MD-3 (maquette 01).
- **R4** — Ligne d'email conforme MD-4 (maquette 03) ; sans `renewal_url`,
  le corps est strictement identique à aujourd'hui.
- **R5** — Champ réglages conforme MD-5 (maquette 02).
- **R6** — Tests ci-dessous, httpx/SMTP mockés, zéro réseau sortant.

## Tests — `tests/unit/test_helloasso_p5_renewal.py`

1. Chaîne de migration 0055 → 0056 + roundtrip colonne sur base scratch.
2. Formulaire : `https://…` accepté ; vide accepté ; `javascript:alert(1)`
   refusé ; `ftp://…` refusé.
3. Route réglages : sauvegarde persiste l'URL ; sauvegarde vide efface ;
   schéma invalide → erreur, non persisté.
4. Profil : bouton présent avec href/target/rel quand l'URL est renseignée ;
   absent (DOM inchangé) sinon.
5. Mailer : ligne HelloAsso ajoutée iff `renewal_url` renseigné ; sinon corps
   identique à l'existant (pas de mention HelloAsso) ; objet inchangé.
6. Tâche : `check_membership_expiry` transmet l'URL des réglages au mailer
   (capture du corps envoyé) ; sans réglage, aucune ligne ajoutée.

## Hors périmètre

Code P3 (`get_donation_items`, `sync_helloasso_donations`) et P4 (tombola),
synchro adhésions, `_CERFA_SOURCES`, formulaire de don manuel ; pas de
backfill ; pas d'appel API ; P6 (webhooks, cash-out, checkout).
# Rapport — spec `2026-12-05-auth-lot1.md`

Date : 2026-12-05 — Statut : implémentée, gates verts.
Mise à jour : 2026-12-06 — revue indépendante échouée ; défauts 1-2 et points
de logique 1-6 corrigés (voir la section « Revue indépendante (2026-12-06) »
en bas de ce fichier).
Mise à jour 2 : 2026-12-06 — second passage de la revue ; corrections 1-6
appliquées (voir « Second passage (2026-12-06) — corrections 1-6 » en fin de
fichier). Les défauts confirmés corrigés du premier passage n'ont pas été
re-touchés.
Mise à jour 3 : 2026-12-06 — troisième passage de la revue ; corrections 1-7
appliquées sur le lien de RÉINITIALISATION de mot de passe (mot de passe
oublié) — mécanisme distinct du lien d'activation, non traité jusqu'ici —, sur
la traçabilité d'audit de l'activation et sur la configuration de développement
(voir « Troisième passage (2026-12-06) — corrections 1-7 » en fin de fichier).
Les corrections confirmées des deux premiers passages n'ont pas été re-touchées
(cookie « Se souvenir de moi », consommation atomique du LIEN D'ACTIVATION,
blocage d'adresse réseau non effaçable, activation qui ferme les sessions,
cookie remember sécurisé, panne du courtier sans erreur 500).
Mise à jour 4 : 2026-12-06 — quatrième passage de la revue ; corrections 1-4
appliquées (session en attente de 2FA qui survit à un changement de mot de
passe, démarrage de production sans TASK_BASE_URL, contenu non entier du jeton
de réinitialisation, adresses e-mail mal formées à l'import CSV) et deux points
de documentation énoncés (blocage d'adresse partagée, codes 2FA hors verrouillage)
— voir « Quatrième passage (2026-12-06) — corrections 1-4 et documentation » en
fin de fichier. Les corrections confirmées des trois premiers passages n'ont pas
été re-touchées.
Mise à jour 5 : 2026-12-06 — correction ciblée du contrôle de TASK_BASE_URL :
la règle « nom lisible comme un nombre hexadécimal » porte sur le nom ENTIER
(fini de refuser à tort portail.example.de, monasso.be, www.163.com,
cafe.example.org, dead.example.org…), le point final d'un nom qualifié est
accepté (la valeur enregistrée le conserve), et neuf contrôles jusqu'ici sans
test sont couverts — voir « Septième passage (2026-12-06) — correction ciblée
du contrôle de TASK_BASE_URL » en fin de fichier. Le reste du lot est accepté
tel quel et n'a pas été re-touché.
Mise à jour 6 : 2026-12-06 — relecture du contrôle de TASK_BASE_URL : trois
règles que ne protège aucun test reçoivent chacune une valeur (règle « au moins
une lettre » → http://1.2 et http://12.34 ; préfiltre « au moins un chiffre » →
https://dead.be ; ramenage ::ffff → https://[::ffff:93.184.216.34]) ; le
commentaire du ramenage dans app/config.py est corrigé (son rôle réel :
accepter une IPv4 publique écrite en IPv6). L'attente de rouge demandée par la
consigne ne se vérifie pas pour la règle « au moins une lettre » — signalée,
non tranchée silencieusement (voir « Huitième passage (2026-12-06) » en fin de
fichier). Aucune règle du contrôle ne change.
Mise à jour 7 : 2026-12-06 — neuvième passage : retrait de la règle « au moins
une lettre » du contrôle de TASK_BASE_URL (redondante : la règle du nom lisible
comme un nombre hexadécimal refuse déjà les noms purement numériques ; son
commentaire, qui prétendait bloquer `127.1`, était inexact), commentaires
adjacents dans `app/config.py` et le test remplacés, descriptions du rapport
corrigées — voir « Neuvième passage (2026-12-06) — retrait de la règle
redondante » en fin de fichier. Aucune autre règle du contrôle ne change.

## Gates finaux

- Suite complète : `./.venv/bin/python -m pytest tests -q -m "not accessibility"` →
  **461 passed, 0 failed, 12 deselected** (baseline 430 + 31 nouveaux tests).
- `./.venv/bin/ruff check .` → All checks passed.
- `./.venv/bin/ruff format --check .` → 191 files already formatted.

## Tests ajoutés — `tests/unit/test_auth_lot1.py` (31)

### §1 — Activation par lien (MD-1) — `TestActivationLink` (10)

- `test_create_user_emails_a_link_and_no_password`
- `test_activation_token_hash_stored_not_plaintext`
- `test_login_refused_until_password_chosen`
- `test_activation_link_sets_password_and_logs_in`
- `test_activation_token_is_single_use`
- `test_expired_activation_token_refused`
- `test_unknown_activation_token_refused_same_message`
- `test_email_contains_token_only_inside_link`
- `test_admin_reset_emails_a_link_and_kills_old_password`
- `test_members_new_creates_account_without_password`

### §2 — Verrouillage (MD-2) — `TestLockout` (5)

- `test_five_failures_from_one_ip_do_not_lock`
- `test_five_failures_from_two_ips_lock` (vérifie aussi « après verrouillage, le
  bon mot de passe est refusé pendant la fenêtre » et l'absence du message
  « Trop de tentatives »)
- `test_ip_blocked_at_twenty_failures`
- `test_success_resets_counters`
- `test_success_resets_the_ip_counter`

Implémentation : compteurs Redis `login_fail:{email}` (+ ensemble
`login_fail_ips:{email}`) et `login_fail_ip:{ip}`, fenêtre 15 min (EXPIRE nx).
E-mail verrouillé à ≥5 échecs venus de ≥2 adresses distinctes ; IP bloquée à
≥20 échecs. Tous les refus affichent le message générique identique. Un succès
efface les compteurs e-mail et l'IP utilisée (`app/blueprints/auth/routes.py`).

### §3 — Invalidation des sessions et jetons (MD-3) — `TestSessionInvalidation` (3)

- `test_password_change_closes_other_sessions` (l'appareil ayant changé le
  mot de passe reste connecté)
- `test_password_change_revokes_api_tokens`
- `test_admin_reset_revokes_tokens_and_sessions`

Implémentation : colonne `users.session_version` (défaut 1), migration
`migrations/versions/0045_session_version.py` (revision `0045`, down_revision
`0044`). Tampon `session["session_version"]` après chaque `login_user()`
(connexion, vérification 2FA, activation). Hook `before_request`
`_enforce_session_version` (`app/__init__.py`) : version absente → tampon
(repli remember-me/sessions antérieures à la migration) ; version divergente →
`logout_user()` + redirection connexion. Les trois chemins de changement
(changement personnel, réinitialisation par lien, réinitialisation par le
bureau) incrémente la version et révoquent les jetons ApiToken du compte
(`_invalidate_sessions_and_tokens`, `app/blueprints/auth/routes.py`).

### §4 — Adresse configurée (MD-4) — `TestConfiguredBaseURL` (3)

- `test_reset_link_ignores_forged_host` (Host + X-Forwarded-Host forgés)
- `test_activation_link_ignores_forged_host`
- `test_missing_task_base_url_refuses_and_logs`

`portal_url()` (`app/tasks/utils.py`, déjà en place) est la seule source du
préfixe ; sans `TASK_BASE_URL`, aucun lien n'est construit et l'échec est
journalisé. Ces tests étaient verts dès l'écriture (implémentation existante) :
propriété de la spec vérifiée, rouge non observé sur cette section.

### §5 — Durée de session (MD-5) — `TestSessionLifetime` (3)

- `test_session_older_than_24h_is_refused` (cookie de session re-signé avec un
  timestamp vieilli de 25 h → refusé, redirection connexion)
- `test_remember_me_cookie_lasts_30_days` (Set-Cookie `remember_token` :
  échéance à 30 jours ± 5 min)
- `test_remember_me_revives_an_expired_session` (cookie remember seul → session
  de 24 h expirée revalide)

Implémentation : `REMEMBER_COOKIE_DURATION = timedelta(days=30)` dans `Config`
(défaut flask_login : 365 jours). L'expiration serveur à 24 h est déjà assurée
par Flask 3.1 (`SecureCookieSessionInterface` applique
`PERMANENT_SESSION_LIFETIME = 86400` aux cookies de session) — aucune change
supplémentaire n'était nécessaire.

### §6 — Changement de mot de passe imposé — `TestForcedPasswordChange` (6)

- `test_member_is_redirected_on_protected_pages` (`/documents/`, `/events/`,
  `/members/profile`)
- `test_bureau_account_with_must_change_is_redirected` (voir écart ci-dessous)
- `test_api_refuses_with_403`
- `test_change_page_and_logout_respond_normally`
- `test_check_is_per_request_not_only_at_login` (drapeau basculé après
  connexion → la requête suivante est redirigée)
- `test_access_resumes_after_change`

Implémentation : hook `before_request` `_enforce_must_change_password`
(`app/__init__.py`) avec exclusions `_MUST_CHANGE_EXEMPT_ENDPOINTS` /
`_MUST_CHANGE_EXEMPT_PREFIXES` (flux d'auth, statiques, `vitrine.`, `api.`,
health/robots/offline/sw). API : `api_token_required`
(`app/blueprints/api/auth.py`) renvoie 403 JSON « Changement de mot de passe
requis… » quand le compte est à changer (403 et non 401 : le jeton est valide,
c'est le compte qui est en attente).

### §7 — Redis indisponible — `TestLimiterResilience` (1)

- `test_login_page_200_when_rate_limit_storage_is_down` (stockage vers un port
  mort → la page de connexion répond 200, avertissement « falling back to
  in-memory storage » dans les journaux `flask-limiter`).

Implémentation : `RATELIMIT_SWALLOW_ERRORS = True` et
`RATELIMIT_IN_MEMORY_FALLBACK_ENABLED = True` dans `Config`
(`app/config.py`).

## Écarts avec la spec

1. **§5 — « Se souvenir de moi » de 31 jours refusé non testable côté serveur.**
   Le cookie remember de flask_login 0.6.3 est stateless (`uid|hmac`, signé) et
   ne porte aucune date d'expiration vérifiable côté serveur : sa caducité à 31
   jours est appliquée par le navigateur (attribut `Expires`), pas par
   l'application. Le test vérifie donc l'équivalent vérifiable : échéance du
   cookie à 30 jours sur le Set-Cookie, et revalidation d'une session expirée à
   24 h par le cookie remember (« 29 jours accepté » ≈ revalidation ; « 31 jours
   refusé » ≈ hors périmètre serveur, documenté ici).
2. **§6 — bullet ambigu « un compte du bureau dans cet état obtient la
   redirection sur /auth/register ».** Aucun code existant ne redirige vers
   `/auth/register`. Interprétation retenue : `/auth/register` n'est pas une
   page exclue, donc un compte du bureau à changer y est redirigé vers la page
   de changement de mot de passe comme partout ailleurs. Test écrit dans ce
   sens (`test_bureau_account_with_must_change_is_redirected`), docstring le
   signalant.
3. **§7 — test sur le singleton du limiteur.** flask_limiter ne peut pas être
   ré-activé proprement sur l'app de test déjà utilisée (Flask refuse
   d'enregistrer des hooks après la première requête ; un second `create_app`
   dupliquerait les écouteurs d'audit globaux). Le test ré-active le limiteur,
   fait la requête, puis restaure manuellement l'état du singleton et retire les
   hooks enregistrés (finally). Confins internes utilisés, commentés dans le
   test.
4. **§3 — sessions sans tampon acceptées une fois.** Une session authentifiée
   sans clé `session_version` (remember-me, session antérieure à la migration)
   est tamponnée au lieu d'être refusée — le cookie remember est lui-même signé
   par le serveur, la forgery n'est donc pas facilitée.

## Modifications de tests existants

- `tests/unit/test_import_perf.py` : les tests dépendant de l'envoi d'un mot de
  passe temporaire par e-mail (`send_welcome_email_task`, mot de passe en file)
  sont réécrits pour la nouvelle propriété MD-1 (lien d'activation, jeton dans
  le lien uniquement) —explicitément prévu par la section « Tests » de la
  spec. Aucun test de la baseline n'a d'autre assertion modifiée.
- Au sein du lot non commité (`tests/unit/test_auth_lot1.py`, écrit lors du run
  précédent), `test_success_resets_the_ip_counter` a été ajusté : 20 échecs
  (et non 1) avant le blocage final, car le succès intermédiaire remet le
  compteur IP à zéro — c'est précisément la propriété testée ; et clients de
  test frais pour les rounds d'échecs, `/auth/login` ignorant une session déjà
  connectée.

## Fichiers touchés (implémentation)

- `app/blueprints/auth/routes.py` — verrouillage e-mail+IP (§2), tampons de
  version et révocation (§3).
- `app/__init__.py` — hooks `_enforce_session_version` (§3) et
  `_enforce_must_change_password` (§6), constantes d'exclusion.
- `app/models/user.py` — colonne `session_version`.
- `app/blueprints/api/auth.py` — refus 403 si `must_change_password` (§6).
- `app/config.py` — `REMEMBER_COOKIE_DURATION` (§5), drapeaux de résilience du
  limiteur (§7).
- `migrations/versions/0045_session_version.py` — nouvelle migration (aucune
  migration existante modifiée).

Aucun commit ni push (mechanically bloqué par le harness) ; tout reste en
modifications de working tree.

---

# Revue indépendante (2026-12-06) — corrections

Date : 2026-12-06 — Statut : défauts de sécurité 1-2 et points de logique 1-6
corrigés, TDD (rouge observé avant correction), gates verts.

## Gates de ce run

- Suite complète : `./.venv/bin/python -m pytest tests -q -m "not accessibility"` →
  **471 passed, 0 failed, 12 deselected** (461 + 10 nouveaux tests).
- `./.venv/bin/ruff check .` → All checks passed.
- `./.venv/bin/ruff format --check .` → 191 files already formatted.
- Aucune migration ajoutée (aucun changement de schéma) ; aucune migration
  existante modifiée. Aucun commit ni push.

## Défaut 1 — cookie « Se souvenir de moi » vs invalidation des sessions

**Correction** : le cookie remember porte désormais la version de session du
compte, signée côté serveur. `app/extensions.py` :

- `VersionedLoginManager(LoginManager)` remplace `LoginManager()` :
  - `_set_cookie` (copie de la méthode privée flask_login 0.6.3, commentée) :
    la valeur du cookie est `<uid|digest>.<session_version>.<issued_at>.<hmac>`
    — le HMAC-SHA256 (SECRET_KEY) couvre l'ensemble : le client ne peut ni le
    forger ni le modifier. La version lue est le tampon `session_version` posé
    par la connexion ; sans tampon, le cookie n'est pas posé (échec fermé).
  - `_load_user_from_remember_cookie` (copie amont + contrôles) : refuse le
    cookie si (a) la signature ne vérifie pas, (b) il est plus vieux que
    `REMEMBER_COOKIE_DURATION` (30 jours — vérifié **côté serveur**, plus
    seulement par le navigateur), (c) sa version diffère de la
    `session_version` courante du compte — c'est-à-dire s'il a été émis avant
    le dernier changement de mot de passe. Les trois chemins de changement
    (personne, lien, bureau) incrémente la version via
    `_invalidate_sessions_and_tokens` : le cookie meurt dans les trois cas.
- `build_remember_cookie_value` / `_verify_remember_cookie_value` exposées
  (construction/vérification) — la première sert aussi aux tests.
- `_enforce_session_version` (`app/__init__.py`) : logique inchangée (une
  session sans tampon est tamponnée), docstring mise à jour — la revalidation
  par cookie remember n'est plus contournée, car le cookie ne rouvre une
  session que s'il porte la version courante.

Conséquence assumée : les cookies remember au format antérieur (sans version)
sont refusés à la revalidation — les appareils « Se souvenir de moi » au moment
du déploiement devront se reconnecter une fois (échec fermé).

## Défaut 2 — consommation atomique du jeton d'activation

**Correction** : `activate` (`app/blueprints/auth/routes.py`) n'écrit plus via
l'objet ORM. Après validation du formulaire :

- `User.hash_password(...)` (nouvelle méthode statique de `app/models/user.py`,
  `set_password` la délègue) calcule le hash bcrypt sans effet de bord ORM ;
- `UPDATE users ... WHERE id = :id AND activation_token_hash = :hash` pose
  `password_hash`, `must_change_password = False`, efface
  `activation_token_hash`/`activation_token_expires_at`/`reset_token_hash` ;
- `rowcount == 0` → le jeton a déjà été consommé : rollback + page
  « lien plus valable », sans connexion.

Deux POST simultanés : une seule UPDATE trouve la ligne (l'autre attend le
verrou de ligne PostgreSQL, puis voit l'empreinte effacée). Test rouge avant
correction (`[302, 302]`), vert après (`[200, 302]`, un seul mot de passe
fonctionne).

## Point de logique 1 — échec de mise en file de l'e-mail d'activation

Les quatre appelants testent la valeur de retour de `queue_activation_email` :

- `auth.create_user` (/auth/register) : si `False` → le compte n'est pas créé
  (pas d'`add`/`commit`), flash « danger » « … le compte n'a pas été créé. »,
  formulaire re-rendu.
- `members.create` (/members/new) : idem — « le membre n'a pas été créé. ».
- `auth.admin_reset_password` : si `False` → `db.session.rollback()` (la
  réinitialisation est annulée : ancien mot de passe, session_version et
  drapeaux restaurés), flash « … le compte n'a pas été réinitialisé. ».
- `members.import_csv` : mise en file après le commit réussi (ordre déjà en
  place) ; les comptes dont l'e-mail n'a pas pu partir sont **annulés**
  (supprimés — inutilisables : mot de passe aléatoire inconnu, aucun lien),
  flash « … les comptes concernés n'ont pas été créés. ».

## Point de logique 2 — le succès ne remet pas à zéro le compteur réseau

`_clear_lockout` n'est plus appelé avec l'adresse réseau par les succès de
connexion : `login` et `verify_2fa` ne passent plus l'IP ; `activate` non plus.
Le compteur `login_fail_ip:{ip}` n'est remis à zéro par aucun succès de
connexion — il expire avec sa fenêtre de 15 minutes. Test d) ci-dessous.

## Point de logique 3 — l'adresse réseau dans `reset_password`

`reset_password` passe désormais l'adresse réseau à `_clear_lockout`
(`effective_client_ip()`), comme le demandait la revue. **Tension signalée,
non tranchée** : le point 2 exige qu'un succès ne remette pas à zéro le
compteur réseau, et le point 3 exige que `reset_password` passe l'adresse
réseau — les deux littéraux ne cohabitent que si « passer l'adresse » a un
effet. Implémentation retenue au littéral : `_clear_lockout(email, ip=None)`
garde sa signature ; seule une réinitialisation par lien aboutie efface le
compteur réseau (les connexions réussies, elles, ne l'effacent plus). Si
l'intention était « jamais effacer le compteur réseau », il suffirait de
retirer l'argument `ip` et l'appel de `reset_password` — à trancher par la
revue.

## Point de logique 4 — visiteur déjà connecté à l'activation

`activate` : si un utilisateur est déjà connecté sur **autre** compte,
`logout_user()` est appelé explicitement avant `login_user(user)` (le cookie
remember de l'ancien compte est effacé par la déconnexion) ; la valeur de
retour de `login_user` est vérifiée — si `False` (compte inactif entre-temps),
pas de connexion annoncée : flash + redirection connexion.

## Point de logique 5 — textes trompeurs

- `auth/register.html` : « Un mot de passe temporaire sera généré… » remplacé
  par « Un lien d'activation à usage unique sera envoyé par email : la
  personne choisira elle-même son mot de passe via ce lien (valable 24
  heures). ».
- `members/detail.html` (confirmation de réinitialisation bureau) : « Un
  nouveau mot de passe temporaire lui sera envoyé » remplacé par « Un lien
  d'activation à usage unique lui sera envoyé par email pour choisir son
  nouveau mot de passe. ».
- Docstring de `CreateUserForm` (`app/blueprints/auth/forms.py`) : plus de
  « temporary password generated and sent » — « No password is generated or
  sent (spec MD-1) : the person chooses one via a single-use activation link ».

## Point de logique 6 — page d'activation

`auth/reset_password.html` paramétré : `page_title` (balise title) et
`button_label` (bouton), avec les valeurs « réinitialisation » par défaut. La
route `activate` passe `page_title="Activer mon compte"` et
`button_label="Activer le compte"`. La page reste un modèle unique, pas de
duplication.

## Tests ajoutés — `tests/unit/test_auth_lot1.py` (10)

Rouge observé avant correction pour chacun (exécutés sur le code non corrigé ;
le test de concurrence reproduit `[302, 302]`, le défaut reproduit).

- **a)** `TestRememberCookieDiesOnPasswordChange` (3) — cookie pris avant un
  changement de mot de passe, puis seul le cookie présent : refusé après, dans
  les trois chemins :
  - `test_change_by_the_person_kills_the_cookie`
  - `test_reset_by_link_kills_the_cookie`
  - `test_bureau_reset_kills_the_cookie`
- **b)** `TestActivationTokenAtomic` (1) :
  - `test_concurrent_submissions_only_one_succeeds` — deux POST simultanés
    (threads + barrière de synchronisation) du même jeton : un seul 302,
    l'autre reçoit la page « lien plus valable » (200) ; seul le mot de passe
    du gagnant fonctionne.
- **c)** `TestActivationEmailFailure` (3) — TASK_BASE_URL absente :
  - `test_register_without_task_base_url_creates_no_account` — compte NON
    créé, message d'erreur affiché ;
  - `test_admin_reset_without_task_base_url_rolls_back` — réinitialisation
    annulée, l'ancien mot de passe fonctionne toujours ;
  - `test_import_without_task_base_url_creates_no_members` — import CSV :
    comptes annulés, message d'erreur affiché.
  (Assertions de flash via `html.unescape` : les messages passent par
  `{{ message }}`, apostrophes échappées en `&#39;`.)
- **d)** `TestLockout::test_success_does_not_reset_the_ip_counter` (voir
  « Tests modifiés ») — connexion légitime depuis la même adresse réseau que
  les échecs : compteur d'adresse réseau non remis à zéro (19 échecs + succès
  + 1 échec → blocage à 20).
- **e)** `TestRememberCookieLifetime` (2) :
  - `test_remember_cookie_31_days_old_refused`
  - `test_remember_cookie_29_days_old_accepted`
  (cookie construit avec `build_remember_cookie_value` et une date d'émission
  vieilie — la durée est vérifiée côté serveur via le champ signé.)
- **LP4)** `TestActivationReplacesSession` (1) :
  - `test_activation_logs_out_the_previous_account` — le cookie remember du
    compte précédent est effacé à l'activation, la session devient celle du
    compte activé.

## Tests modifiés (1)

- `TestLockout::test_success_resets_the_ip_counter` →
  `test_success_does_not_reset_the_ip_counter` : le test vérifiait
  « un succès efface le compteur de l'adresse réseau » — comportement corrigé
  ici (point de logique 2, test d) de la revue). La nouvelle propriété : un
  succès ne remet PAS à zéro le compteur réseau. Aucune autre assertion de la
  baseline n'a été modifiée.

## Écarts restants / points signalés

1. **Cookies remember antérieurs au correctif refusés** (échec fermé) : un
   appareil avec « Se souvenir de moi » au moment du déploiement devra se
   reconnecter une fois. Assumé — l'alternative (accepter l'ancien format)
   rouvrirait le défaut 1.
2. **Tension points 2/3** : voir « Point de logique 3 » ci-dessus — implémenté
   au littéral, à confirmer par la revue.
3. **Audit de l'activation** : l'UPDATE conditionnel (défaut 2) passe par
   l'API Core de SQLAlchemy, qui ne déclenche pas les événements mapper —
   l'activation par lien n'écrit plus de ligne `audit_logs` (l'ancien chemin
   ORM écrivait un diff). Le correctif prescrit par la revue (UPDATE
   conditionnel + `rowcount`) impose ce contournement ; ajouter une écriture
   d'audit explicite était hors périmètre. Signalé, non tranché.
4. **Écart n°1 du rapport initial (§5, « 31 jours non testable côté serveur »)
   supplanté** : le cookie porte désormais une date d'émission signée, vérifiée
   serveur contre `REMEMBER_COOKIE_DURATION` — les tests e) le prouvent.
5. **Écart n°4 du rapport initial (sessions sans tampon tamponnées) conservé**
   mais sans contournement possible : la revalidation par cookie remember
   exige la version courante ; la branche « tampon » ne concerne plus que les
   sessions antérieures à la migration `0045`.

## Fichiers touchés (ce run)

- `app/extensions.py` — `VersionedLoginManager`, `build_remember_cookie_value`,
  `_verify_remember_cookie_value` (défaut 1).
- `app/__init__.py` — docstring `_enforce_session_version` (défaut 1).
- `app/models/user.py` — `User.hash_password` (défaut 2).
- `app/blueprints/auth/routes.py` — `activate` atomique + déconnexion explicite
  + valeur de retour (défaut 2, LP4, LP6), `_clear_lockout` et appelants
  (LP2/LP3), `create_user`/`admin_reset_password` (LP1).
- `app/blueprints/members/routes.py` — `create`, `import_csv` (LP1).
- `app/blueprints/auth/forms.py` — docstring `CreateUserForm` (LP5).
- `app/blueprints/auth/templates/auth/register.html` (LP5),
  `.../auth/reset_password.html` (LP6),
  `app/blueprints/members/templates/members/detail.html` (LP5).
- `tests/unit/test_auth_lot1.py` — +10 tests, 1 test réécrit.

---

# Second passage (2026-12-06) — corrections 1-6

Date : 2026-12-06 — Statut : corrections 1-6 appliquées telles qu'écrites,
TDD (rouge observé pour a, b, c), gates verts.

Périmètre respecté : les deux défauts confirmés corrigés du premier passage
(cookie « Se souvenir de moi » refusé après changement de mot de passe ;
consommation atomique du lien d'activation) n'ont pas été re-touchés. Le
« point de logique 3 » précédent (réinitialisation passant l'adresse réseau à
`_clear_lockout`) est remplacé par la correction 1 ci-dessous : le compteur
d'adresse réseau n'est effacé par aucun chemin.

## Gates de ce run

- Suite complète : `./.venv/bin/python -m pytest tests -q -m "not accessibility"` →
  **478 passed, 0 failed, 12 deselected** (471 + 7 nouveaux tests).
- `./.venv/bin/ruff check .` → All checks passed.
- `./.venv/bin/ruff format --check .` → 191 files already formatted.
- Fichier du lot : `tests/unit/test_auth_lot1.py` → 48 passed (41 + 7).
- Aucune migration ajoutée ni modifiée. Aucun commit ni push. Aucune tâche
  réseau sortante.

## Correction 1 (sécurité) — le blocage d'une adresse réseau n'est jamais effacé

`app/blueprints/auth/routes.py` :

- `_clear_lockout(email)` ne prend plus de paramètre d'adresse réseau : elle
  n'efface que `login_fail:{email}` et `login_fail_ips:{email}`. Le compteur
  `login_fail_ip:{ip}` n'est effacé par AUCUN chemin — il expire avec sa
  fenêtre de 15 minutes (docstring mise à jour).
- `reset_password` : l'appel devient `_clear_lockout(user.email)` (l'ancien
  passage de l'adresse réseau est supprimé).
- `reset_password` vérifie AVANT de changer le mot de passe (branche POST,
  avant `set_password`) que l'adresse réseau n'est pas bloquée — même règle
  qu'à la connexion (`_is_ip_blocked`, seuil 20 échecs) — et refuse avec le
  même message générique (« Adresse email ou mot de passe incorrect. »),
  redirection connexion.

Test a) : adresse à 20 échecs → lien de réinitialisation demandé puis ouvert
depuis cette adresse → compteur `login_fail_ip:{ip}` toujours présent en
Redis, refus avec le message générique, mot de passe inchangé (l'ancien
fonctionne depuis une autre adresse, le nouveau non).

## Correction 2 (sécurité) — l'activation par lien ferme sessions et jetons

`app/blueprints/auth/routes.py`, `activate` : quand l'UPDATE conditionnel a
modifié une ligne (jeton consommé), `_invalidate_sessions_and_tokens(user)`
est appelé avant le commit — même logique que les autres changements de mot
de passe : version de session incrémentée (sessions ouvertes avant
l'activation fermées par `_enforce_session_version`) et jetons d'API du
compte révoqués, dans la même transaction. La session de l'activateur est
tamponnée avec la version RELUE après commit (objet ORM expiré par le
commit — la valeur relue est bien celle incrémentée).

Test b) : session ouverte avant l'activation (tampon = version d'alors) →
fermée après activation (redirection `/auth/login`) ; jeton d'API créé avant
l'activation → 401 « Token révoqué » après (avant activation : 403 compte en
attente, jeton non révoqué).

## Correction 3 (robustesse) — panne du courtier de tâches : plus de 500

`app/services/activation.py`, `queue_activation_email` : l'appel à
`send_email_task.delay` est encadré par un try/except qui journalise
(`logger.exception`) et renvoie False — le False est traité par les appelants
comme l'absence de TASK_BASE_URL.

Les quatre appelants traitent déjà ce False (aucun compte créé ou
réinitialisé, message d'erreur affiché au bureau) ; leurs messages nomment
désormais les deux causes (« adresse du portail non configurée ou file de
tâches indisponible » — le texte trompeur était le point de logique 5 du
premier passage) : `auth.create_user`, `auth.admin_reset_password`
(rollback conservé), `members.create`.

Import CSV (`members.import_csv`) : la mise en file n'a lieu qu'APRÈS le
commit réussi de tous les comptes (ordre déjà en place, conservé) ; si la
mise en file échoue, les comptes inutilisables sont annulés et le message
**nomme les membres concernés** (`", ".join(u.full_name ...)`).

Tests c) : `send_email_task.delay` qui lève → POST /auth/register répond 200
(pas 500), aucun compte créé, message d'erreur affiché ; import CSV → message
nommant les deux membres, aucun compte créé.

## Correction 4 (sécurité) — cookie « Se souvenir de moi » aligné sur le cookie de session

`app/config.py` : `Config.REMEMBER_COOKIE_SECURE = True` et
`Config.REMEMBER_COOKIE_SAMESITE = "Lax"` (même valeur que
SESSION_COOKIE_SAMESITE). `TestingConfig.REMEMBER_COOKIE_SECURE = False`
(client de test en HTTP brut, comme SESSION_COOKIE_SECURE déjà posé). La
méthode `_set_cookie` (VersionedLoginManager) lit déjà ces clés de config.

Test d) : deux volets — (1) attributs de `Config`/`ProductionConfig`/
`TestingConfig` (rouge avant correction : attribut absent) ; (2) volet
mécanisme : config monkeypatchée en production, le Set-Cookie `remember_token`
porte `Secure` et `SameSite=Lax`.

## Correction 5 (robustesse) — repli de la version de session journalisé

`app/__init__.py`, `_enforce_session_version` : la branche « session sans
tampon → tamponner avec la version courante » journalise son usage au niveau
warning, une ligne avec l'identifiant de l'utilisateur, pour détecter toute
voie de connexion omettant le tampon.

Test : session authentifiée sans tampon → warning contenant l'identifiant
dans les journaux, page servie normalement.

## Correction 6 (documentation du code) — avertissement sur la copie flask_login

`app/extensions.py` : commentaire d'avertissement au-dessus de `_set_cookie`
(couvre aussi `_load_user_from_remember_cookie`) indiquant que ces méthodes
sont une copie fidèle des méthodes privées de flask_login 0.6.3 — version
épinglée dans requirements.txt (`Flask-Login==0.6.3`) — et que toute mise à
jour de Flask-Login doit les comparer à la nouvelle version amont.

## Tests ajoutés — `tests/unit/test_auth_lot1.py` (7)

- **a)** `TestResetLinkCannotClearIpBlock::test_reset_link_from_blocked_ip_is_refused`
- **b)** `TestActivationClosesSessionsAndTokens::test_activation_closes_old_session_and_revokes_token`
- **c)** `TestBrokerOutage::test_register_with_broker_down_creates_no_account`
  et `TestBrokerOutage::test_import_with_broker_down_names_affected_members`
- **d)** `TestRememberCookieFlags::test_production_config_aligns_remember_cookie_with_session_cookie`
  et `TestRememberCookieFlags::test_remember_cookie_carries_secure_and_samesite`
- (correction 5) `TestUnstampedSessionLogged::test_unstamped_session_fallback_is_logged`

Rouge TDD : les tests a), b), c) ont été observés rouges sur le code non
corrigé (4 échecs d'affirmation, puis blocage du teardown — voir « Observation »).
Pour d)-volet attributs et correction 5, le rouge est logique (attribut de
config absent, journal absent avant correction) ; le run rouge ne les avait
pas atteints (arrêt au blocage du test c2). Le volet mécanisme de d) était
vert avant correction (`_set_cookie` lit déjà la clé de config) : c'est un
garde-fou anti-régression, pas un rouge observé.

## Tests existants réécrits

**Aucun.** Aucun test existant ne vérifiait l'ancien effacement du compteur
réseau par une réinitialisation (recherche : aucune occurrence de
`login_fail_ip` ni d'appel `_clear_lockout` à deux arguments dans `tests/` ;
`test_reset_by_link_kills_the_cookie` ne contrôle pas Redis). La propriété
« le succès ne remet pas le compteur IP à zéro » reste couverte par
`test_success_does_not_reset_the_ip_counter` (premier passage).

## Observation — blocage du teardown pendant le run rouge

Le run rouge (code non corrigé) s'est bloqué après le test c) import : une
exception non attrapée s'échappant de la route (le défaut même corrigé par
la correction 3 — 500), un transaction PostgreSQL laissée ouverte bloquait le
`DELETE FROM users` du fixture `clean_db` (deadlock inter-connexions du pool).
pytest tué, backends terminés, schéma recréé proprement. Après la correction
3, plus aucune exception ne s'échappe de la route : les mêmes tests passent
et la suite complète tourne sans blocage. Symptôme du défaut corrigé, pas un
problème infrastructure distinct.

## Écarts restants / points signalés

1. **`DevelopmentConfig` hérite de `REMEMBER_COOKIE_SECURE = True`** — la
   consigne ne prescrivait que `Config` + `TestingConfig`. En développement
   local (`http://localhost`), les navigateurs traitent localhost comme
   fiable et acceptent les cookies `Secure` ; en dev distant en HTTP brut, le
   « Se souvenir de moi » ne fonctionnerait pas. Signalé, non tranché (hors
   périmètre de la consigne).
2. **Refus de `reset_password` côté POST uniquement** — la consigne place la
   vérification « avant de changer le mot de passe » : la page GET du lien
   s'affiche encore depuis une adresse bloquée (le formulaire n'est pas
   soumis). Le jeton n'est pas consommé par le refus (la consigne ne le
   demande pas) : le lien reste utilisable depuis une adresse non bloquée.
3. **Le warning de la correction 5 se déclenche aussi à la revalidation par
   cookie « Se souvenir de moi »** — voie de connexion omettant le tampon
   (sûre : le cookie porte la version courante, signée serveur). Affiner
   `_load_user_from_remember_cookie` pour tamponner directement supprimerait
   ce bruit — hors périmètre.
4. **Messages d'erreur généralisés** (« …ou file de tâches indisponible ») —
   léger dépassement de la consigne stricte : laisser « adresse du portail
   non configurée » comme seule cause citée serait un texte trompeur quand le
   courtier est en panne (cf. point de logique 5 du premier passage). Les
   sous-chaînes assertées par les tests existants sont conservées.
5. **Volet production du test d)** — démarrer réellement une app en
   `ProductionConfig` dans les tests est irréaliste (validations lourdes :
   SECRET_KEY, ENCRYPTION_KEYS, DATABASE_URL…). Le test vérifie les attributs
   hérités par `ProductionConfig` + le mécanisme cookie avec config
   monkeypatchée.

---

# Troisième passage (2026-12-06) — corrections 1-7

Date : 2026-12-06 — Statut : corrections 1-7 appliquées, TDD (rouge observé avant
les corrections 1, 2, 4, 5, 6 et pour la discrimination de la correction 3),
gates verts.

Périmètre respecté : les corrections confirmées des deux premiers passages (cookie
« Se souvenir de moi », consommation atomique du **lien d'activation**, blocage
d'adresse réseau non effaçable, activation qui ferme les sessions et révoque les
jetons, cookie remember sécurisé, panne du courtier sans erreur 500) n'ont pas été
re-touchées. Tous les points ci-dessous portent sur le **lien de réinitialisation**
de mot de passe (mot de passe oublié) — un mécanisme distinct du lien d'activation —,
sur la traçabilité d'audit de l'activation et sur la configuration de développement.

## Gates de ce run

- Suite complète : `./.venv/bin/python -m pytest tests -q -m "not accessibility"` →
  **483 passed, 0 failed, 12 deselected** (478 + 5 nouveaux tests).
- `./.venv/bin/ruff check .` → All checks passed.
- `./.venv/bin/ruff format --check .` → 191 files already formatted.
- Fichier du lot : `tests/unit/test_auth_lot1.py` → 53 passed (48 + 5).
- Aucune migration ajoutée ni modifiée (aucun changement de schéma). Aucun commit
  ni push. Aucune tâche réseau sortante. `.env` non lu.
- Redis de test vidé avant la suite complète (les runs d'itération laissaient des
  compteurs de verrouillage résiduels ; la baseline 478 avait été mesurée depuis un
  Redis propre — remise des mêmes conditions).

## Correction 1 (sécurité) — le lien de réinitialisation est consommé de façon atomique

`app/blueprints/auth/routes.py`, `reset_password` : la branche POST n'écrit plus via
l'objet ORM. Après validation du formulaire, **UPDATE conditionnel** sur la ligne de
l'utilisateur, même méthode que `activate` :

```
UPDATE users
   SET password_hash = User.hash_password(...),
       must_change_password = False,
       reset_token_hash = NULL,
       activation_token_hash = NULL,
       activation_token_expires_at = NULL,
       updated_at = now()
 WHERE id = :id AND reset_token_hash = :hash
```

- `rowcount == 0` → le lien a déjà servi : `rollback`, refus « Lien de
  réinitialisation invalide ou expiré. », redirection vers `auth.forgot_password` —
  **sans changer le mot de passe ni fermer de session**.
- La réinitialisation remplace tout lien d'activation en attente : `consume` n'est
  plus appelé, son effet (`activation_token_hash`/`..._expires_at` à NULL) est porté
  par l'UPDATE.
- Seulement si l'UPDATE a modifié une ligne : `_invalidate_sessions_and_tokens(user)`
  (version de session incrémentée, jetons d'API révoqués — MD-3), commit, puis
  `_clear_lockout(user.email)` (le compteur d'adresse réseau n'est jamais effacé —
  correction 1 du second passage, conservée).

Deux POST simultanés portant le même lien : une seule UPDATE trouve la ligne (l'autre
attend le verrou de ligne PostgreSQL, puis voit l'empreinte effacée) ; la perdante est
refusée. Test rouge avant correction (deux succès observés : `assert 2 == 1` sur les
soumissions réussies), vert après (un seul succès, un seul mot de passe fonctionne).

## Correction 2 (sécurité) — le jeton de réinitialisation porte une part aléatoire

`app/blueprints/auth/routes.py`, `_generate_reset_token` / `_verify_reset_token` :

- `_generate_reset_token` signe désormais `[user_id, secrets.token_urlsafe(16)]` au
  lieu de `user_id` seul. La signature (SECRET_KEY via itsdangerous) et la durée de
  validité (30 minutes) sont conservées ; l'empreinte SHA-256 du jeton continue
  d'être enregistrée en base (`reset_token_hash`) et vérifiée comme avant
  (`hmac.compare_digest` dans `reset_password`). Deux demandes dans la même seconde
  donnent désormais deux jetons distincts, et un nouveau lien remplace l'empreinte
  précédente (il invalide le lien précédent).
- `_verify_reset_token` lit le chargeur : `[user_id, part aléatoire]` → renvoie
  `user_id`. Les jetons **antérieurs** à la correction (chargeur = `user_id` seul,
  validité 30 min) sont acceptés pour ne pas casser une réinitialisation en cours au
  déploiement (échec ouvert borné à la fenêtre de 30 minutes ; le jeton reste signé et
  son empreinte doit toujours correspondre en base).

Test rouge avant correction (horodatage figé via `monkeypatch` de `time.time` pour
rendre le rouge déterministe : deux demandes → même lien), vert après (deux liens
différents ; le premier refusé après la deuxième demande, l'ancien mot de passe
fonctionne toujours, le nouveau lien fonctionne).

## Correction 3 (tests) — le test « aucun mot de passe dans l'e-mail » est discriminant

`tests/unit/test_auth_lot1.py`, `test_create_user_emails_a_link_and_no_password` :
l'assertion `"Mot de passe" not in body.replace("mot de passe", "")` (qui ne rejetait
qu'une casse exacte et laissait passer « Votre mot de passe temporaire :
Abc123456789xyz ») est remplacée par une recherche de **toute valeur de type mot de
passe** dans le corps :

```python
re.search(r"(password|mot de passe)\s*(\w+\s+){0,3}[:=]\s*\S+", body, re.IGNORECASE) is None
```

**Écart signalé par rapport à la regex proposée mot près par la revue**
(`(password|mot de passe)\s*[:=]\s*\S+`) : cette regex-là ne captait **pas son propre
exemple** — dans « mot de passe **temporaire :** … », le mot « temporaire » se trouve
entre l'étiquette et les deux-points, que `\s*[:=]` n'autorise pas. Vérifié par
exécution : avec la regex de la revue, le test PASSAIT mot de passe remis dans
l'e-mail. La forme retenue ajoute `(\w+\s+){0,3}` (jusqu'à trois mots modificateurs :
« temporaire », « actuel », « unique »…) entre l'étiquette et le « : »/« = ». Le corps
légitime (« … mot de passe via le lien suivant (valable 24 heures, à usage unique) :
… ») ne matche pas (plus de trois mots avant le deux-points) — vérifié par exécution
sur les deux corps.

**Vérification de discrimination demandée** : mot de passe en clair remis temporairement
dans `compose_activation_email` (« Votre mot de passe temporaire : Abc123456789xyz »)
→ le test **ÉCHOUE** (`assert <re.Match …'mot de passe temporaire :
Abc123456789xyz'> is None`) ; `mailer.py` remis en l'état (diff contrôlé : plus aucune
occurrence de « temporaire »/« Abc123 ») → le test repasse au vert.

## Correction 4 (comportement) — refus depuis une adresse bloquée : message neutre, sans formulaire

`app/blueprints/auth/routes.py`, `reset_password` + nouveau template
`app/blueprints/auth/templates/auth/reset_blocked.html` :

- Le refus depuis une adresse réseau bloquée est **conservé et placé AVANT l'UPDATE**
  (correction 1) : ni mot de passe changé, ni session fermée, ni compteur effacé.
- Le message générique de connexion (« Adresse email ou mot de passe incorrect. ») —
  incohérent ici, l'utilisateur n'ayant fourni ni l'un ni l'autre — est remplacé par un
  message **neutre et exact**, qui ne révèle pas si le compte existe : « Cette demande
  ne peut pas être traitée depuis cette connexion pour le moment. Réessayez plus tard
  ou depuis une autre connexion. »
- Le **formulaire n'est plus affiché** depuis une adresse bloquée : la vérification
  `_is_ip_blocked` est placée avant la construction du formulaire (donc sur le GET comme
  sur le POST) et rend la page neutre (message + lien « Retour à la connexion »). Cela
  résout le « point signalé 2 » du second passage (la page GET s'affichait encore depuis
  une adresse bloquée).

Test rouge avant correction (le formulaire était affiché, message incohérent), vert
après. Le test existant
`TestResetLinkCannotClearIpBlock::test_reset_link_from_blocked_ip_is_refused` est mis à
jour : son assertion de message passe de « Adresse email ou mot de passe incorrect » au
message neutre (le comportement changé par la correction 4) ; il vérifie toujours que le
compteur d'adresse réseau subsiste en Redis et que le mot de passe n'a pas changé.

## Correction 5 (traçabilité) — l'activation laisse une trace d'audit correcte

`app/blueprints/auth/routes.py`, `activate` : l'UPDATE conditionnel (correction
atomique du premier passage) passe par l'API Core de SQLAlchemy, qui ne déclenche pas
les événements mapper — l'activation n'écrivait donc qu'une ligne partielle (version de
session) sans auteur. Une **ligne d'audit explicite** est ajoutée avant le commit, même
format que la ligne écrite pour un changement de mot de passe fait par la personne :

- `AuditLog(user_id=user.id, entity_type="users", entity_id=user.id, action=UPDATE,
  changes=…)` — **l'auteur** est enregistré : la personne qui détient le lien EST le
  titulaire du compte (le visiteur n'est pas encore connecté à ce stade, d'où
  `user_id=user.id` et non `current_user`) ;
- `changes` json : `must_change_password {old: True, new: False}` et `session_version
  {old: N, new: N+1}`. Le mot de passe lui-même n'est **jamais** journalisé (ni en
  clair, ni haché) — cohérent avec l'exclusion `password_hash` du listener d'audit.

Cela résout le « point signalé 3 » du premier passage (audit de l'activation, alors
« signalé, non tranché »). Test rouge avant correction (aucune ligne avec l'auteur),
vert après (ligne présente, `must_change_password` True→False, `session_version`
incrémentée de 1).

## Correction 6 (configuration de développement) — « Se souvenir de moi » en HTTP local

`app/config.py`, `DevelopmentConfig` : `REMEMBER_COOKIE_SECURE` est posé à la même
valeur que `SESSION_COOKIE_SECURE` (référence dans le corps de classe → suit tout
changement ultérieur de `SESSION_COOKIE_SECURE` dans cette classe). Auparavant
`REMEMBER_COOKIE_SECURE` héritait de `Config` (`True`) alors que `SESSION_COOKIE_SECURE`
valait `False` en développement : « Se souvenir de moi » ne fonctionnait pas sur une
instance de développement servie en HTTP. La configuration de production garde `True`
(hérité de `Config`, non touché).

Cela résout le « point signalé 1 » du second passage. Test rouge avant correction
(`True == False`), vert après.

## Correction 7 (documentation du rapport) — blocage d'une adresse partagée

**À lire noir sur blanc (comportement demandé par la spec §2, assumé) :** le blocage
d'une adresse réseau à **20 échecs** de connexion dans la fenêtre de 15 minutes
s'applique à **une adresse partagée** — bureau, établissement, réseau d'entreprise
derrière une même IP publique. **Une seule personne malveillante ou maladroite** peut,
en atteignant 20 échecs depuis cette adresse, **bloquer la connexion pour toutes les
autres personnes** situées derrière la même adresse pendant 15 minutes. C'est le
comportement demandé par la spec §2 (MD-2 : « Une adresse réseau est bloquée à partir
de 20 échecs, quel que soit le compte ») ; il est écrit ici explicitement **pour que
l'utilisateur puisse le remettre en cause s'il le veut** (par exemple en relevant le
seuil, en excluant des plages de confiance, ou en limitant le blocage aux comptes
réellement ciblés). Aucun changement de code n'est associé à cette correction — c'est
une mise au point de documentation.

## Tests ajoutés — `tests/unit/test_auth_lot1.py` (5)

Rouge observé avant correction pour chacun (a, b, d, audit, config).

- **a)** `TestResetLinkAtomic::test_concurrent_reset_submissions_only_one_succeeds` —
  deux POST simultanés (threads + barrière) du même lien de réinitialisation : une
  seule soumission réussit (message « …a été réinitialisé »), l'autre est refusée
  (« …invalide ou expiré ») ; seul le mot de passe du gagnant fonctionne.
- **b)** `TestResetTokenRandomness::test_two_consecutive_requests_give_different_links` —
  deux demandes de réinitialisation successives (horodatage figé) → deux liens
  différents ; le premier est refusé après la deuxième demande ; l'ancien mot de passe
  fonctionne toujours ; le nouveau lien fonctionne.
- **d)** `TestResetBlockedAddressPage::test_reset_link_from_blocked_ip_shows_neutral_page_without_form` —
  ouverture du lien depuis une adresse bloquée (20 échecs) → message neutre affiché,
  **sans formulaire** (pas de `<form>`, pas de champ `new_password`), avec lien vers la
  page de connexion.
- (correction 5) `TestActivationAuditTrail::test_activation_writes_an_explicit_audit_row` —
  activation par lien → ligne d'audit `users` avec l'auteur (`user_id`),
  `must_change_password` True→False, `session_version` incrémentée de 1.
- (correction 6) `TestDevelopmentConfigRememberCookie::test_development_config_remember_cookie_matches_session_cookie` —
  `DevelopmentConfig.REMEMBER_COOKIE_SECURE == DevelopmentConfig.SESSION_COOKIE_SECURE`
  (et `SESSION_COOKIE_SECURE is False`).

La correction 3 (c) n'est pas un test ajouté mais une **assertion remplacée** dans un
test existant + une vérification de discrimination par modification temporaire (voir
« Correction 3 »).

## Tests existants modifiés (3)

1. `TestActivationLink::test_create_user_emails_a_link_and_no_password` — assertion
   remplacée (casse exacte → regex de toute valeur de type mot de passe), **demandé par
   la correction 3**. La propriété vérifiée (aucun mot de passe en clair dans l'e-mail)
   est inchangée ; elle devient seulement discriminante.
2. `TestResetLinkCannotClearIpBlock::test_reset_link_from_blocked_ip_is_refused` —
   assertion de message mise à jour (« Adresse email ou mot de passe incorrect » →
   message neutre), **conséquence demandée de la correction 4** (le comportement affiché
   a changé). Le test vérifie toujours le compteur Redis intact et le mot de passe
   inchangé.
3. `TestActivationTokenAtomic::test_concurrent_submissions_only_one_succeeds` —
   **correctif de harnais de test** (pas une assertion de propriété) : le test
   réutilisait un seul client de test pour les deux tentatives de connexion de
   vérification ; la seconde tentative (« déjà connecté » → 302) comptait donc comme
   réussie et le test échouait ~50 % des runs selon quel mot de passe était vérifié en
   premier. Défaut découvert en écrivant le test de concurrence équivalent pour le lien
   de réinitialisation (a). Corrigé : un client **frais** par tentative. La propriété
   vérifiée (une seule soumission consomme le jeton d'activation) est inchangée — et le
   test, jusque-là instable, devient déterministe.

**Isolation Redis des tests de concurrence (a et le test d'activation ci-dessus)** :
`127.0.0.1` est l'adresse commune des clients de test par défaut ; des runs répétés
dans la fenêtre de 15 minutes pouvaient y faire atteindre 20 échecs (via les tentatives
de connexion de vérification) et faire servir la page « adresse bloquée » à la place du
résultat attendu. Une purge des compteurs (`_purge_lockout`) au départ de ces tests
rétablit l'isolation — sans masquer le comportement produit (blocage d'une adresse
partagée), documenté à la correction 7.

## Écarts restants / points signalés

1. **Jetons de réinitialisation antérieurs acceptés 30 min au déploiement**
   (correction 2) — échec ouvert borné à la fenêtre de validité du jeton, sans risque
   (jeton signé + empreinte devant correspondre en base). L'alternative « échec fermé »
   (rejeter tout jeton sans part aléatoire) casserait une réinitialisation en cours au
   moment du déploiement ; choix assumé.
2. **Regex de la correction 3 élargie par rapport à la proposition de la revue**
   (`(\w+\s+){0,3}` entre l'étiquette et le séparateur) — la proposition mot près ne
   captait pas son propre exemple (« temporaire »). Une valeur de mot de passe sans
   étiquette « mot de passe »/« password » ni séparateur « : »/« = » (par exemple un
   mot de passe nu en toutes lettres) ne serait pas captée par une regex à étiquette ;
   le test dédié « jeton uniquement dans le lien » et l'absence de tout secret hormis le
   jeton couvrent le corps légitime.
3. **Points signalés des second/premier passage désormais résolus** : n°1 du second
   passage (`DevelopmentConfig` → correction 6), n°2 du second passage (page GET du lien
   affichée depuis une adresse bloquée → correction 4), n°3 du premier passage (audit de
   l'activation → correction 5). Les points n°4 (messages d'erreur généralisés) et n°5
   (volet production du test d)) du second passage subsistent, inchangés.
4. **Test de concurrence d'activation instable découvert et corrigé** — voir « Tests
   existants modifiés » n°3. C'était un défaut de harnais de test (client réutilisé),
   pas un défaut du code d'activation ; la consommation atomique du lien d'activation
   (défaut 2 du premier passage, confirmé) est inchangée.

# Quatrième passage (2026-12-06) — corrections 1-4 et documentation

Date : 2026-12-06 — Statut : corrections 1-4 appliquées, TDD (rouge observé avant
corrections : 8 échecs sur les 12 nouveaux tests ; les 4 verts du run rouge sont des
contrôles déjà conformes — voir ci-dessous), gates verts.

Périmètre respecté : les corrections confirmées des trois premiers passages (cookie
« Se souvenir de moi », consommation atomique du lien d'activation et du lien de
réinitialisation, blocage d'adresse réseau non effaçable, invalidation des sessions
et révocation des jetons, jeton avec part aléatoire, textes et pages neutres, audit
d'activation, configuration de développement) n'ont pas été re-touchées. Aucun
changement de schéma : aucune migration ajoutée ni modifiée.

## Gates de ce run

- Suite complète : `./.venv/bin/python -m pytest tests -q -m "not accessibility"` →
  **495 passed, 0 failed, 12 deselected** (483 + 12 nouveaux tests).
- `./.venv/bin/ruff check .` → All checks passed.
- `./.venv/bin/ruff format --check .` → 191 files already formatted.
- Fichier du lot : `tests/unit/test_auth_lot1.py` → 65 passed (53 + 12).
- Run rouge préalable (mêmes tests, avant corrections) : 8 failed / 4 passed —
  les 4 verts sont le contrôle de la correction 1 et trois contenus de jeton déjà
  refusés proprement avant la correction 3 (dictionnaire, entier négatif, zéro).
- Aucun commit ni push. Aucune tâche réseau sortante. `.env` non lu.

## Correction 1 (sécurité) — la session en attente de 2FA ne survit pas à un changement de mot de passe

**Faille** : le mot de passe validé à la connexion place la session en attente
(`pending_2fa_user_id`, `pending_2fa_remember`) sans appeler `login_user`. Un
changement de mot de passe entre-temps — par n'importe laquelle des trois voies
(personne, lien de réinitialisation, bureau) — incrémente bien `session_version`
et ferme les sessions ouvertes, mais l'attente, créée avant le changement, n'était
pas comparée à la version courante : la présentation du code TOTP ouvrait ensuite
une session complète sur la base d'une validation de mot de passe **antérieure** au
changement, contournant l'invalidation MD-3.

**Correction** :

- `app/blueprints/auth/routes.py`, `login` : l'attente porte désormais aussi
  `pending_2fa_version` = `user.session_version`, au moment où le mot de passe a
  été validé.
- `app/blueprints/auth/routes.py`, `verify_2fa` : avant toute vérification de code
  et tout `login_user`, la version tamponée est comparée à `user.session_version`
  actuelle. Différentes — ou tampon absent (attente antérieure à la correction,
  échec fermé) — : les clés d'attente sont effacées, le message neutre
  « Session expirée. Veuillez vous reconnecter. » (avertissement) est posé, et la
  personne est renvoyée à la connexion. Le code TOTP n'est pas vérifié dans ce cas.
- `app/__init__.py`, hook `_enforce_session_version` : à chaque requête, une attente
  dont le compte a disparu, dont la version a changé ou dont le tampon est absent est
  effacée (même message neutre). Le hook tourne avant les routes : l'attente est
  nettoyée même si la personne ne revient jamais sur `/auth/2fa`. Le contrôle de
  `verify_2fa` reste une défense en profondeur (exigée par la revue).
- Les autres branches de sortie de `verify_2fa` (utilisateur introuvable, secret
  indécryptable, secret absent, code accepté) effacent elles aussi
  `pending_2fa_version` — aucune clé d'attente résiduelle.

**Tests** (`TestPendingTwoFADoesNotSurvivePasswordChange`, 4) : compte avec 2FA TOTP
(secret `pyotp.random_base32()`, posé via `user.totp_secret` — chiffré avec la clé de
test statique). Un client ouvre l'attente (POST `/auth/login` → 302 `/auth/2fa`,
tampons vérifiés en session) ; le mot de passe est changé par l'une des trois voies —
(a) la personne, depuis un second client ; (b) un lien de réinitialisation (URL
capturée depuis le mock de `send_password_reset_task.delay`) ; (c) le bureau
(`/auth/reset-password-admin/<id>`) — puis le détenteur de l'attente présente un code
TOTP **valide** : refus, redirection connexion, « Session expirée » sur la page de
connexion, aucune session ouverte (page protégée → connexion), clés d'attente
effacées. Les trois voies sont paramétrées (3 tests). Contrôle
`test_valid_code_still_opens_the_session` : sans changement de mot de passe, le code
ouvre la session — vert avant correction (comportement existant à préserver).

## Correction 2 (sécurité) — le démarrage de production exige TASK_BASE_URL

**Faille** : `Config.TASK_BASE_URL` vaut `http://localhost` par défaut et
`ProductionConfig._validate` ne le vérifiait pas. Une production démarrée sans la
variable dans l'environnement héritait de la valeur par défaut : les liens
d'activation et de réinitialisation (et l'URL du portail dans les e-mails)
pointaient vers `http://localhost` — adresse sans effet pour les destinataires —
pendant que le bureau voyait des messages de succès. Les comptes créés étaient
inutilisables, silencieusement.

**Correction** : `app/config.py`, `ProductionConfig._validate` — la valeur
`TASK_BASE_URL` (nettoyée : espaces et `/` final retirés) est refusée si vide,
`http://localhost` ou `localhost` : `RuntimeError("TASK_BASE_URL must be set to the
public portal URL in production.")`. Le message cite la variable, comme les autres
gates. Le cas **variable absente** retombe sur la valeur par défaut héritée de
`Config` — donc sur le refus : c'est le cas le plus piégeux (le `.env.example` la
documente déjà comme requise), et celui couvert par le test.

**Test** (`TestProductionBootRequiresTaskBaseUrl`, 1) : environnement de production
complet et valide **hors** `TASK_BASE_URL` — retirée de l'environnement, pas mise à
une valeur vide —, puis `importlib.reload(app.config)` ; la classe rechargée hérite
bien de `http://localhost` ; `ProductionConfig._validate()` lève `RuntimeError`
mentionnant `TASK_BASE_URL`. L'environnement réel est restauré et le module
re-rechargé dans le `finally` : l'app de test (fixture session) garde sa propre
référence `config_by_name`, sans effet de bord sur les autres tests.

## Correction 3 (robustesse) — le contenu du jeton de réinitialisation est validé

**Faille** : `_verify_reset_token` renvoyait le chargeur signé tel quel
(`data[0]` pour `[user_id, part aléatoire]`, `data` nu pour les jetons antérieurs).
Un contenu non entier atteignait la base : `operator does not exist: integer =
boolean` pour un booléen, erreur de type pour une chaîne — **500**. Le jeton est
signé (il faut la SECRET_KEY), mais la signature ne garantit pas la **forme** du
chargeur ; un contenu malformé doit être refusé comme un jeton invalide, pas
provoquer une erreur serveur.

**Correction** : `app/blueprints/auth/routes.py`, `_verify_reset_token` — le
candidat identifiant (premier élément si liste/tuple non vide, chargeur nu
sinon) n'est accepté que s'il s'agit d'un **entier strictement positif, booléen
exclu** : `isinstance(candidate, bool)` est testé en premier (`isinstance(True,
int)` est vrai en Python), puis `isinstance(candidate, int)` et `candidate > 0`.
Sinon `None` : le lien est traité comme « invalide ou expiré », exactement comme un
jeton mal signé.

**Tests** (`TestResetTokenTypeChecked`, 6 paramétrés) : jetons forgés avec
`URLSafeTimedSerializer(SECRET_KEY).dumps(payload, salt="password-reset")` pour six
contenus — `["pas-un-id", …]` (chaîne), `{"id": 1}` (dictionnaire),
`"chaine-brute"` (jeton antérieur : chaîne nue), `[-5, …]` (négatif), `[0, …]`
(zéro), `[True, …]` (booléen). Chacun → page du lien en 200 avec le refus
« …invalide ou expiré », jamais 500. Rouge observé : chaîne, chaîne nue et booléen
provoquaient un 500 ; dictionnaire, négatif et zéro étaient déjà refusés
proprement (contrôles verts avant correction — la correction les couvre quand même,
et le booléen passe de 500 à refus).

`PROPAGATE_EXCEPTIONS` est désactivé pour ces tests (`monkeypatch.setitem`) : sans
cela, l'exception remonte hors de la requête avec une transaction PostgreSQL
ouverte — motif du blocage de teardown déjà observé (troisième passage,
« Observation »).

L'assertion porte sur la réponse, pas sur une exception levée dans le test.

## Correction 4 (logique) — l'import CSV valide le format des adresses e-mail

**Faille** : `parse_members_csv` vérifiait que la colonne e-mail est non vide,
jamais son format. `pas-de-arrobas` était importé comme adresse valide : compte
créé, e-mail d'activation envoyé à une adresse injoignable, message de succès au
bureau — le membre concerné ne pouvait jamais activer son compte.

**Correction** : `app/services/csv_io.py` — chaque adresse non vide est validée par
le validateur `Email` de WTForms (couplé à `email-validator`, déjà aux
dépendances) via un formulaire dédié `_MemberRowForm` (un champ `email`). Une
adresse mal formée rejette la ligne avec `Ligne {n} : adresse e-mail invalide
« {adresse} ».` — même format que les erreurs existantes (`Ligne {n} : …`) ; aucun
compte n'est créé pour elle. Les lignes valides du même fichier sont importées
normalement.

La route `members.import_csv` n'avait pas besoin de changement : elle affiche déjà
chaque erreur d'analyse individuellement (`flash(e, "danger")`) et, lorsqu'au moins
un compte a été créé malgré des lignes rejetées, le message de succès indique le
nombre — « 1 membre(s) importé(s). Un email d'activation a été envoyé à chacun. ».
Le message collectif dit donc combien de comptes ont été créés et liste les lignes
en échec, comme exigé.

**Test** (`TestMembersCsvEmailValidation`, 1) : fichier à deux lignes —
`pas-de-arrobas` (malformée, ligne 2) puis `marie-import@test.com` (valide) → la
page cite « Ligne 2 » et « pas-de-arrobas », aucun compte `pas-de-arrobas` en base,
exactement un compte créé, un seul e-mail d'activation capturé
(`marie-import@test.com`), message « 1 membre(s) importé(s) ». Rouge observé avant
correction : la ligne malformée était importée (compte + e-mail d'activation
créés). Le test existant `test_parse_members_csv_invalid_role` (adresse `j@t.fr`)
reste vert : `j@t.fr` passe le validateur Email (vérifié avant correction — c'est
le cas limite qui eût pu régresser).

## Correction 5 (documentation) — deux points énoncés explicitement

Deux points du mécanisme de verrouillage (correction 7 du troisième passage pour
le premier), énoncés ici pour l'exploitation :

1. **Le blocage à 20 échecs s'applique aux adresses partagées.** Le compteur
   `login_fail_ip:{ip}` (20 échecs, fenêtre de 15 minutes, `_IP_BLOCK_ATTEMPTS`)
   compte par adresse réseau, pas par compte ni par personne. Derrière une adresse
   partagée — réseau du bureau, établissement, NAT — **une seule personne peut
   bloquer la connexion de tous les autres pendant 15 minutes** : le blocage
   s'applique à toutes les connexions depuis cette adresse, quel que soit le
   compte visé. Il est neutre (même message que « mot de passe incorrect »),
   non effaçable par l'intéressé (correction 1 du second passage : aucun chemin ne
   remet le compteur à zéro) et la page « adresse bloquée » s'affiche sans
   formulaire. C'est l'arbitrage assumé de MD-2 (protection contre la force brute
   au détriment de la disponibilité sur adresse partagée) ; il doit être connu de
   l'exploitation.

2. **Les codes 2FA erronés ne comptent pas dans le verrouillage.** La vérification
   TOTP (`/auth/2fa`) n'appelle pas `_record_failed_attempt` : un code invalide ne
   nourrit ni le compteur d'adresse réseau ni le verrouillage d'e-mail (5 échecs
   depuis au moins 2 adresses distinctes / 15 minutes). Seule la **limite de débit
   de 10 requêtes par minute** sur `/auth/2fa` borne les tentatives de codes — soit
   14 400 essais par jour au maximum par adresse IP. La portée est déjà réduite par
   la fenêtre TOTP : avec `valid_window=1`, chaque code n'est valable qu'environ
   90 secondes. Les compteurs de verrouillage ne couvrent donc que le mot de
   passe, pas le second facteur.

## Tests ajoutés — `tests/unit/test_auth_lot1.py` (12)

- `TestPendingTwoFADoesNotSurvivePasswordChange` (4) — correction 1 : trois voies
  de changement paramétrées (personne, lien, bureau) + contrôle vert
  (code valide ouvre la session sans changement).
- `TestProductionBootRequiresTaskBaseUrl` (1) — correction 2 : variable absente de
  l'environnement (pas valeur vide).
- `TestResetTokenTypeChecked` (6) — correction 3 : chaîne, dictionnaire, chaîne
  nue, entier négatif, zéro, booléen.
- `TestMembersCsvEmailValidation` (1) — correction 4 : ligne malformée rejetée
  (message citant ligne et adresse, aucun compte), ligne valide importée, message
  de compte.

Aucun test existant modifié. Helpers nouveaux : `_create_totp_user`, `_totp_code`,
`_start_pending_2fa`. Helpers existants réutilisés : `_purge_lockout`,
`_change_password`, `captured_emails`, `_user_snapshot`. Les nouveaux tests de
connexion purgent les compteurs de verrouillage de `127.0.0.1` au départ — même
motif d'isolation que le troisième passage (adresse commune aux clients de test ;
des runs répétés dans la fenêtre de 15 minutes pouvaient y atteindre 20 échecs).

## Points signalés

1. **Attente de 2FA antérieure à la correction 1 : échec fermé.** Une attente sans
   tampon `pending_2fa_version` (session ouverte au moment du déploiement) est
   effacée à la requête suivante : la personne doit saisir de nouveau son mot de
   passe et son code. Fenêtre d'impact : quelques secondes (saisie du code) ;
   choix aligné sur la posture « fail closed » du code (cf. `TotpSecretError` à la
   connexion).
2. **`TASK_BASE_URL` : la forme acceptée est définie, tout le reste est refusé en
   production.** Le contrôle n'énumère plus les cas à refuser (le contrôle énuméré
   précédent laissait passer `http://127.1`, `http://2130706433`,
   `http://%6cocalhost`, les barres obliques inverses et les ports invalides) : il
   définit la forme acceptée et refuse tout ce qui en sort, avec le même
   `RuntimeError`. Forme acceptée : une chaîne non vide après retrait des
   **espaces (code 32) seuls** aux extrémités ; **règle A** — seuls les
   caractères **ASCII imprimables (code 32 à 126)** sont acceptés, tout autre
   caractère est refusé où qu'il se trouve (remplace l'ancien contrôle «
   catégorie `Cc` » / noms Unicode « ZERO WIDTH » / « NO-BREAK SPACE » et couvre
   les mêmes cas : U+202F, U+2060, U+200B, U+FEFF, U+00E9…) ; **règle B** —
   aucun espace (code 32) à l'intérieur de la valeur ; sans barre oblique
   inverse (`\`), sans `%` ; décomposée par
   `urllib.parse.urlsplit` avec schéma `http` ou `https` et aucun identifiant dans
   l'adresse (`username`/`password` vides) ; port, s'il est présent, entier entre 1
   et 65535 ; hôte ni « localhost » (avec ou sans point final), ni se terminant par
   « .localhost », ni adresse boucle / non spécifiée / link-local / multicast /
   réservée (une IPv4 incluse dans une IPv6 — `::ffff:a.b.c.d` — est ramenée à
   l'IPv4 transportée et les mêmes règles s'appliquent ; rôle réel du ramenage :
   ACCEPTER une IPv4 publique écrite en IPv6 — sans lui, `is_reserved` refuse
   `::ffff:x` ; huitième passage, 2026-12-06) ; sinon c'est un nom :
   lettres, chiffres, tiret et point uniquement, au moins un point, aucune
   étiquette vide ni commençant ou finissant par un tiret (la règle « au moins
   une lettre » a été retirée au neuvième passage : redondante avec la règle C),
   et **règle C** — aucune étiquette lisible comme un nombre hexadécimal (`0x7f` →
   127.0.0.1, `1e3`), sinon un nom pourrait être lu comme un nombre par des
   résolveurs que `ipaddress` ne reconnaît pas. La valeur retenue est la valeur
   nettoyée de ses espaces aux extrémités. Liste de contrôle : 40 valeurs
   refusées, 9 acceptées (50 tests dans `TestProductionBootRequiresTaskBaseUrl`,
   dont 19 échouent sur un contrôle précédent : 14 sur le contrôle énuméré
   d'origine, 5 sur le contrôle sans règles A/B/C). Trois ajustements aux règles
   prescrites, signalés et non tranchés silencieusement : (a) la règle C telle
   qu'écrite (« chaque caractère alphabétique est l'un des chiffres hexadécimaux
   a-f ») ne refuse pas ses propres exemples — `0x7f.0.0.1` contient `x` et
   `1e3.example` contient `m`, `p`, `l` (dans « example »), qui ne sont pas
   hexadécimaux ; l'implémentation refuse donc un nom dont **une étiquette au
   moins** est lisible comme un nombre hexadécimal (`int(étiquette, 16)`), ce
   qui couvre les deux exemples et préserve `portail.example.org` ; effet de
   bord assumé (échec fermé) : un domaine légitime dont une étiquette est
   purement hexadécimale (`cafe.fr`, `dead.example.org`) serait refusé. (b) le
   nettoyage aux extrémités retire les espaces (code 32) **seuls**, pas
   `str.strip()` : un U+202F final serait sinon effacé silencieusement et la
   valeur acceptée — à l'opposé de la règle A. (c) le nom doit contenir au
   moins une lettre — ajustement **retiré** au neuvième passage : la règle ne
   refusait aucune valeur à elle seule (la règle C refuse déjà les noms
   purement numériques) et sa justification par `127.1` était inexacte.
   Limite connue : un nom de domaine qui désigne une machine locale n'est pas
   détecté. Hors de ce lot : `public_url` (même fichier) et le contexte de tâche
   (`app/tasks/__init__.py`) lisent encore la valeur brute, sans nettoyage.
3. **Le hook de la correction 1 interroge la base** quand une attente de 2FA est en
   session — uniquement pendant la fenêtre connexion → code (quelques secondes),
   une requête par requête dans cette fenêtre. Coût négligeable.
4. **Une demande de réinitialisation pour un compte en attente d'activation remplace son
   lien d'activation** (constaté par exécution). Le premier lien cesse de fonctionner ; le
   lien de réinitialisation, envoyé à la même adresse, permet de définir le mot de passe et
   termine l'inscription. Conséquence : une personne non identifiée qui connaît l'adresse
   peut invalider le lien d'activation envoyé à un membre. Le membre n'est pas bloqué, mais
   il doit utiliser le second lien. Comportement à assumer ou à corriger dans un lot suivant
   (ne pas émettre de lien de réinitialisation tant que le compte n'est pas activé).
5. **Quand Redis ne répond pas, le verrouillage ne s'applique plus** : les compteurs
   d'échecs ne s'incrémentent plus, ni le verrouillage à 5 échecs ni le blocage d'adresse
   réseau à 20 échecs ne jouent. Seule la limite de débit en mémoire (10 tentatives par
   minute) subsiste. Cohérent avec « Redis indisponible ne bloque pas la connexion ».
6. **Un changement d'adresse e-mail par le bureau laisse valable le lien d'activation
   déjà envoyé à l'ancienne adresse** : son détenteur peut choisir le mot de passe. Parade
   immédiate pour le bureau : « Réinitialiser le mot de passe » émet un nouveau lien et
   invalide le premier. À corriger dans le lot suivant.

## Sixième passage — durcissement du contrôle de `TASK_BASE_URL`

### Origine

La cinquième revue indépendante a accepté le lot. L'assistant a ensuite ajouté un
durcissement du contrôle de `TASK_BASE_URL`, écrit à la main. La relecture de ce delta
l'a rejeté : le découpage manuel laissait passer `https://localhost:443`,
`http://[::1]:8000`, `http://user@127.0.0.1`, `portail.example.org` et `javascript:`.

### Correction

Deux temps. D'abord, le découpage manuel est remplacé par `urllib.parse.urlsplit` et
l'hôte est examiné séparément ; une IPv4 incluse dans une adresse IPv6
(`::ffff:127.0.0.1`) est ramenée à l'IPv4 qu'elle transporte. Cette version énumérait
toujours des cas à refuser : la relecture a montré qu'elle laissait passer des
écritures de la boucle locale (`http://127.1`, `http://2130706433`,
`http://%6cocalhost`), des barres obliques inverses et des ports invalides.

Le contrôle définit maintenant la forme acceptée et refuse tout le reste (description
complète en « Points signalés », point 2) : chaîne non vide après retrait des
**espaces (code 32) seuls** aux extrémités ; **règle A** — seuls les caractères
**ASCII imprimables (code 32 à 126)** sont acceptés, tout autre caractère est
refusé où qu'il se trouve (remplace l'ancien contrôle `Cc` / « ZERO WIDTH » /
« NO-BREAK SPACE » : mêmes cas couverts, plus U+202F, U+2060, U+200B, U+FEFF,
U+00E9…) ; **règle B** — aucun espace à l'intérieur de la valeur ; sans `\`,
sans `%` ; `urlsplit` avec schéma http/https, aucun identifiant dans l'adresse,
port entier entre 1 et 65535 s'il est présent ; hôte ni « localhost » (avec ou sans
point final), ni se terminant par « .localhost », ni adresse boucle / non spécifiée /
link-local / multicast / réservée (l'IPv4 embarquée dans une IPv6 est ramenée à
l'IPv4 transportée et les mêmes règles s'appliquent — rôle réel du ramenage :
accepter une IPv4 publique écrite en IPv6, sans lui `is_reserved` refuse
`::ffff:x` ; huitième passage, 2026-12-06) ; sinon nom à caractères
contraints (lettres, chiffres, tiret et point ; au moins un point ; aucune
étiquette vide ni commençant ou finissant par un tiret — la règle « au moins
une lettre » a été retirée au neuvième passage, redondante avec la règle C) et
**règle C** — aucune étiquette lisible comme un nombre hexadécimal
(`int(étiquette, 16)`), sinon un nom pourrait être lu comme un nombre
(`0x7f.0.0.1` → 127.0.0.1) par des résolveurs que `ipaddress` ne reconnaît pas.
Même `RuntimeError`, et la valeur retenue est la valeur nettoyée.

Trois ajustements aux règles prescrites, signalés et non tranchés silencieusement
(détail en « Points signalés », point 2) : la règle C littérale (« chaque
caractère alphabétique est l'un des chiffres hexadécimaux a-f ») ne refuse pas
ses propres exemples — `0x7f.0.0.1` contient `x`, `1e3.example` contient `m`,
`p`, `l` — l'implémentation refuse donc un nom dont **une étiquette au moins**
est lisible comme un nombre hexadécimal (effet de bord échec fermé : `cafe.fr`
serait refusé) ; le nettoyage aux extrémités retire les espaces (code 32)
seuls, pas `str.strip()` — sinon un U+202F final serait effacé silencieusement
et la valeur acceptée, à l'opposé de la règle A ; le nom doit contenir au moins
une lettre — ajustement retiré au neuvième passage (règle redondante, voir ce
passage).

### Vérification

- Tests : 50 dans `TestProductionBootRequiresTaskBaseUrl` (1 variable absente de
  l'environnement + 40 refus + 9 acceptations). Run rouge avant les règles A/B/C :
  5 des 40 refus échouent sur le contrôle précédent (`http://0x7f.0.0.1`,
  `https://portail.example.org/a b`, U+202F, U+2060 et U+00E9 en fin de valeur) ;
  `1e3.example.org` est déjà refusé par la règle de schéma (contrôle vert), comme
  les 9 acceptations. Incrément précédent (avant A/B/C) : 14 des 34 refus
  échouaient sur le contrôle manuel (`http://app.localhost`, `http://127.1`,
  `http://2130706433`, `http://0x7f000001`, `http://0`, `http://%6cocalhost`,
  `http://localhost%2e`, `https://admin:secret@portail.example.org`, barre
  oblique inverse entre « localhost » et « @ », `:abc`, `:0`, octet nul dans
  l'hôte, U+200B, U+2060) ; les 8 acceptations passaient.
- Suite complète : **546 passed, 0 failed, 12 deselected** (539 + 7 nets : 50
  tests remplacent 43). Fichier du lot : `tests/unit/test_auth_lot1.py` → 116
  passed.
- `ruff check` et `ruff format --check` : propres (191 fichiers formatés).
- Reproductions des défauts des passages 1 à 3 : toujours corrigés.

## Septième passage (2026-12-06) — correction ciblée du contrôle de TASK_BASE_URL

Date : 2026-12-06 — Statut : corrections appliquées, TDD (rouge observé avant
correction : 9 échecs, tous côté acceptation), gates verts.

Périmètre : seul `app/config.py` ont été touchés, avec
`tests/unit/test_auth_lot1.py` et ce rapport. Le reste du lot est accepté tel
quel. Une relecture avait montré que le contrôle de forme en place **refusait à
tort des adresses publiques légitimes** — `https://portail.example.de`,
`https://monasso.be`, `https://monasso.ca`, `https://www.163.com`,
`https://cafe.example.org`, `https://2026.portail.example.org`,
`https://dead.example.org`, `https://portail.example.org.` et
`https://portail.example.org./portail` — blocage du démarrage en production
sans raison.

### Correction 1 — « nom lisible comme un nombre » porte sur le nom ENTIER

Ancienne règle : chaque étiquette du nom était testée séparément
(`int(étiquette, 16)`) — « de », « be », « ca », « 163 », « cafe », « dead »
passaient pour des nombres hexadécimaux et le nom était refusé. Règle corrigée
(`_lisible_comme_nombre_hex`, `app/config.py`) : l'hôte — privé de son éventuel
point final — est refusé seulement si le **nom entier**, privé de ses points,
se lit comme un entier en base 16 **et** contient au moins un chiffre. Un nom
contenant une lettre hors de a-f n'est jamais concerné. Exemple refusé par
cette règle : `0x7f.0.0.1`. Exemples acceptés : `portail.example.de`,
`monasso.be`, `monasso.ca`, `www.163.com`, `cafe.example.org`,
`2026.portail.example.org`, `1e3.example.org`. Les autres règles sur les noms
sont conservées : lettres, chiffres, tiret et point uniquement ; au moins un
point ; étiquettes non vides et sans tiret aux extrémités (la règle « au moins
une lettre » a été retirée au neuvième passage).

**Contradiction entre la lettre de la règle corrigée et son exemple — signalée,
non tranchée silencieusement.** La règle telle qu'écrite (« tous ses caractères
sont des chiffres hexadécimaux (0-9, a-f, A-F) ou des points, ET contient au
moins un chiffre ») ne refuse PAS son propre exemple `0x7f.0.0.1` : `x` n'est
pas un chiffre hexadécimal, et la même consigne ajoute qu'un nom contenant une
lettre hors de a-f « n'est jamais concerné ». Or la liste de refus — inchangée
sauf le retrait de `1e3.example.org` — exige le refus de `http://0x7f.0.0.1`,
et la consigne le cite comme exemple refusé. La règle implémentée est donc
« le nom privé de ses points se lit comme un entier en base 16 (`int(..., 16)`,
qui accepte le préfixe `0x`) et contient au moins un chiffre » : elle conforme
à l'exemple et à toutes les valeurs des listes ; l'écart avec la lettre est
borné aux écritures `0x…`. Vérifié : `dead.be` (hexadécimal, sans chiffre)
reste accepté — la condition « au moins un chiffre » fait son travail.

### Correction 2 — le point final d'un nom est accepté

Le point final d'un nom qualifié (`https://portail.example.org.`) est une
écriture DNS courante ; aujourd'hui la dernière étiquette était vide et le nom
refusé. Le point final est désormais retiré de l'hôte **avant toutes les
vérifications de forme** (étiquettes, présence d'un point, caractère, nom
lisible comme un nombre) — les adresses IP suivent le même traitement
(`127.0.0.1.` est la boucle locale : refusée). La valeur enregistrée
(`cls.TASK_BASE_URL`) est la valeur nettoyée de ses espaces, **sans** retirer
le point final : `"  https://portail.example.org.  "` enregistre
`"https://portail.example.org."` (test dédié).

### Correction 3 — neuf contrôles jusqu'ici sans test sont couverts

Une relecture avait montré que huit contrôles du code (neuf puces dans la
consigne) n'étaient protégés par aucun test : retirer l'un d'eux laissait la
suite verte. Chaque contrôle reçoit une valeur dans la liste « à refuser »,
vérifiée refusée **pour la raison attendue** : contrôle retiré en mémoire
(chirurgie de la source d'une copie en mémoire de `app/config.py`, rien
d'écrit sur le disque), la valeur est alors acceptée. Matrice observée :

- `https://portail.example.org/%2e` — sans le contrôle « pas de `%` » :
  acceptée.
- `https://portail.example.org/` + U+0001 — sans la règle A (ASCII imprimable
  32-126) : acceptée (le NUL, U+0000, était déjà couvert).
- `http://169.254.1.1` et `http://[fe80::1]` — sans `is_link_local` :
  acceptées.
- `http://224.0.0.1` et `http://[ff02::1]` — sans `is_multicast` : acceptées.
- `http://240.0.0.1` — sans `is_reserved` : acceptée.
- `http://por_tail.example.org` et `http://por|tail.example.org` — sans le
  contrôle du jeu de caractères du nom : acceptées.
- `http://portail-.example.org` (étiquette finissant par un tiret) et
  `http://portail.-example.org` (étiquette commençant par un tiret) — sans le
  contrôle des étiquettes : acceptées.
- `https://portail` — sans la règle « au moins un point » : acceptée.
- `http://127.0.0.1.` — sans le contrôle de la boucle locale : acceptée (le
  point final étant retiré avant, l'adresse est bien reconnue comme la boucle
  locale ; c'est le contrôle de la boucle qui la refuse, pas un accident de
  forme).

Aucune de ces valeurs n'est refusée par une autre règle en plus de la sienne :
sous chaque chirurgie, seules les valeurs du contrôle retiré deviennent
acceptées. La règle C du nom entier, nouvelle, est couverte par
`http://0x7f.0.0.1` (déjà en liste de refus) : sans elle, la valeur est
acceptée.

### Écart signalé — `1e3.example.org`

La consigne retire `1e3.example.org` (forme nue) de la liste « à refuser » et
la place dans « à accepter ». La forme nue ne peut pas passer la liste
« à accepter » : toute forme nue sans schéma est refusée par la règle de
schéma — `portail.example.org` (nu) y est déjà, pour cette raison, et le reste
dans la liste de refus. L'entrée « à accepter » est donc la forme acceptable
du nom valide : `https://1e3.example.org` (le nom lui-même est valide : son
étiquette « 1e3 » est hexadécimale, mais le nom ENTIER ne l'est pas — c'est
la correction 1). La forme nue est retirée de la liste « à refuser » comme
demandé ; son refus reste couvert par la règle de schéma via
`portail.example.org` (nu).

### Tests

Dans `TestProductionBootRequiresTaskBaseUrl` :

- Liste « à refuser » : `1e3.example.org` retirée ; les 13 valeurs ci-dessus
  ajoutées (12 de la correction 3 + `http://127.0.0.1.`) — 52 valeurs.
- Liste « à accepter » : 8 valeurs ajoutées — `https://portail.example.de`,
  `https://monasso.be`, `https://monasso.ca`, `https://www.163.com`,
  `https://cafe.example.org`, `https://2026.portail.example.org`,
  `https://portail.example.org.`, `https://1e3.example.org` — 17 valeurs.
- Nouveau test `test_stored_value_keeps_its_trailing_dot` : la valeur
  enregistrée garde son point final.

Décomptes corrigés (les sections précédentes de ce rapport portent les
décomptes de leur run, exacts à la date) : la classe
`TestProductionBootRequiresTaskBaseUrl` compte **71 tests** (1 variable
absente + 52 refus + 17 acceptations + 1 valeur enregistrée), contre 50
auparavant (1 + 40 + 9) : +13 refus, −1 refus, +8 acceptations, +1 test —
net +21. Fichier du lot : **137 passed** (116 + 21). Suite complète :
**567 passed, 0 failed, 12 deselected** (546 + 21).

Rouge observé avant correction : 9 échecs, tous côté acceptation (les 8
nouvelles valeurs acceptées + le test de la valeur enregistrée) ; les 13
nouvelles valeurs de refus étaient déjà refusées par les contrôles existants
(run vert avant correction pour elles — ce sont des garde-fous anti-régression,
pas des rouges).

### Gates de ce run

- Suite complète, commande exacte (depuis la racine du dépôt) :

      export TEST_DATABASE_URL="postgresql://assoportail:devpassword@127.0.0.1:55440/assoportail_test"
      export REDIS_URL="redis://127.0.0.1:56380/0"
      ./.venv/bin/python -m pytest tests -q -m "not accessibility" -p no:cacheprovider

  → **567 passed, 0 failed, 12 deselected** en 284 s.
- Itération sur le fichier du lot :
  `./.venv/bin/python -m pytest tests/unit/test_auth_lot1.py -q -m "not accessibility" -p no:cacheprovider`
  → 137 passed. Un seul pytest à la fois, toujours au premier plan.
- `./.venv/bin/ruff check .` → All checks passed.
- `./.venv/bin/ruff format --check .` → 191 files already formatted.
- Aucune migration, aucun commit, aucun push, aucune tâche réseau sortante,
  `.env` non lu.

### Limite connue

**Les noms qui désignent la boucle locale ne sont pas détectés.** Le contrôle
ne connaît que la forme de l'adresse, pas le DNS : un nom légitime en apparence
qui résout vers 127.0.0.1 — `localtest.me`, `nip.io` (et successeurs), ou
tout domaine pointant vers la boucle — passe le contrôle. Le protéger
exigerait une résolution DNS au démarrage (réseau sortant, latence, disponibilité
du résolveur) — hors périmètre de ce lot.

## Huitième passage (2026-12-06) — relecture du contrôle : trois règles sans test, un commentaire inexact

Date : 2026-12-06 — Statut : quatre valeurs ajoutées aux listes, commentaire du
ramenage corrigé, gates verts. Une attente de la consigne ne se vérifie pas : le
rouge demandé pour la règle « au moins une lettre » n'est pas observé — signalé
au point 1, non tranché silencieusement.

Périmètre : seuls ont été touchés `tests/unit/test_auth_lot1.py` (quatre valeurs
ajoutées aux listes « à refuser » et « à accepter »), `app/config.py` (un
commentaire — le ramenage ::ffff) et ce rapport. **Aucune règle du contrôle ne
change.** La relecture avait trouvé trois règles que ne protège aucun test et un
commentaire inexact.

Les trois mutations ont été vérifiées en mémoire, par la même méthode que le
septième passage : chirurgie de la source d'une copie en mémoire de
`app/config.py`, rien d'écrit sur le disque ; jugement rendu d'abord par
`ProductionConfig._validate`, puis par appel direct des méthodes de test
paramétrées (la classe mutée est injectée dans `app.config` en mémoire et
restaurée ensuite).

### Point 1 — règle « au moins une lettre » : deux valeurs ajoutées, rouge NON observé (contradiction signalée)

Règle visée (ligne de `ProductionConfig._validate`) :

```python
if "." not in host or not any(c.isalpha() for c in host):
```

`http://1.2` et `http://12.34` ajoutées à la liste « à refuser ». Code complet :
les deux sont refusées, test vert (attendu).

**L'attente de la consigne ne se vérifie pas.** Elle demandait de vérifier, en
retirant la condition « au moins une lettre », que ces valeurs redeviennent
acceptées et fassent échouer le test. Matrice observée (mutation M1 : la
condition `not any(c.isalpha() for c in host)` retirée) :

- `http://1.2` : code complet refusée ; sous M1 toujours **refusée** (non
  acceptée).
- `http://12.34` : idem — sous M1 toujours **refusée**.
- Test « à refuser » sous M1 pour ces deux valeurs : **passe** — pas de rouge.

Explication : la règle du nom ENTIER lisible comme un nombre hexadécimal
(règle C) refuse aussi ces valeurs — « 1.2 » privé de ses points donne « 12 »,
« 12.34 » donne « 1234 » ; tous deux se lisent comme des entiers en base 16 et
contiennent au moins un chiffre (le préfiltre les laisse passer). Retirer la
condition « lettre » ne change donc rien pour elles : deux règles indépendantes
les refusent.

Vérification d'ensemble (même script, sur les 54 valeurs de la liste) : sous
M1, **aucune ne devient acceptée** — et le retrait d'une condition de refus ne
peut pas faire échouer une valeur « à accepter » : la suite resterait verte. La
règle « au moins une lettre » n'est donc épinglée par aucune valeur des listes :
elle demeure sans test propre, comme avant ce run.

La valeur qui l'épinglerait (vérifiée : code complet refusée, M1 acceptée — le
test échouerait alors) est un nom sans lettre portant un tiret intérieur : le
tiret rend le nom illisible comme un nombre hexadécimal (`int("1-23", 16)`
échoue, la règle C ne le refuse pas). `http://1-2.3` (ou `http://12-34.56`).
**Non ajoutée** : la consigne listait exactement deux valeurs. Décision
(ajouter une troisième valeur, ou accepter le recouvrement avec la règle C)
laissée à la revue — signalée, non tranchée silencieusement.

Signalé au passage, hors périmètre de correction (le run ne couvre qu'un
commentaire dans `app/config.py`, celui du ramenage au point 3) : le
commentaire de cette ligne justifie la règle par « 127.1 » (« sans cette
dernière exigence, « 127.1 » — boucle locale — passerait pour un nom ») —
inexact aujourd'hui : « 127.1 » est refusé sous M1 par la règle C (« 1271 » se
lit en base 16 ; vérifié par le balayage des 54 valeurs).

### Point 2 — préfiltre « au moins un chiffre » : une valeur ajoutée, rouge observé

Préfiltre de `_lisible_comme_nombre_hex` (règle C) : sans au moins un chiffre,
le nom ne se lit jamais comme un nombre hexadécimal — « dead » est fait de
lettres hexadécimales, mais « dead.be » est un nom légitime.

`https://dead.be` ajoutée à la liste « à accepter ». Matrice observée
(mutation M2 : le préfiltre `if not any(c.isdigit() ...): return False` retiré) :

- Code complet : acceptée — test vert (attendu).
- M2 : `int("deadbe", 16)` réussit → nom « lisible comme un nombre » →
  **refusée** — test « à accepter » **échoue** (RuntimeError). Rouge observé.

Cela met par un test l'affirmation du septième passage (« `dead.be`
(hexadécimal, sans chiffre) reste accepté — la condition « au moins un chiffre »
fait son travail »).

### Point 3 — ramenage ::ffff : une valeur ajoutée, rouge observé, commentaire corrigé

**Rôle réel : accepter une adresse IPv4 publique écrite en IPv6.** En écriture
IPv6, `::ffff:x` porte `is_reserved = True` (vérifié pour `::ffff:93.184.216.34`
et `::ffff:127.0.0.1` ; les autres drapeaux — boucle, non spécifiée, link-local,
multicast — sont faux). Le ramenage (`addr.ipv4_mapped`) réduit l'adresse à
l'IPv4 qu'elle transporte : `93.184.216.34` est publique, aucun drapeau ne tire
→ acceptée. Sans le ramenage, `is_reserved` la refuse.

L'ancien commentaire de `app/config.py` (« …::ffff:127.0.0.1 est la boucle
locale ») laissait croire que le rôle du ramenage était de prendre la boucle
locale à son déguisement — inexact : `::ffff:127.0.0.1` est refusée **sans**
ramenage, via `is_reserved`. Le commentaire décrit désormais le rôle réel
(unique changement de `app/config.py` dans ce run). Les descriptions du
contrôle dans ce rapport (point signalé 2 du quatrième passage, correction du
sixième passage) sont corrigées au même endroit.

`https://[::ffff:93.184.216.34]` ajoutée à la liste « à accepter ». Matrice
observée (mutation M3 : les deux lignes du ramenage retirées) :

- Code complet : acceptée — test vert (attendu).
- M3 : adresse IPv6 non ramenée → `is_reserved` → **refusée** — test
  « à accepter » **échoue** (RuntimeError). Rouge observé.

Note : `http://[::ffff:127.0.0.1]` (liste « à refuser ») reste refusée sous M3
— via `is_reserved`, non via la boucle locale : ce test ne bascule pas, et le
ramenage n'est pas ce qui la refuse.

### Décomptes corrigés

Les sections précédentes portent les décomptes de leur run — exacts à la date
(contrôle : le décompte du septième passage, 137 pour le fichier du lot, a été
reproduit avant l'ajout des valeurs). Après l'ajout de quatre valeurs
(2 refus, 2 acceptations) :

- Classe `TestProductionBootRequiresTaskBaseUrl` : **75 tests** (1 variable
  absente + 54 refus + 19 acceptations + 1 valeur enregistrée), contre 71
  (1 + 52 + 17 + 1) : +2 refus, +2 acceptations.
- Fichier du lot `tests/unit/test_auth_lot1.py` : **141 passed** (137 + 4).
- Suite complète : **571 passed, 0 failed, 12 deselected** (567 + 4).

### Gates de ce run

- Fichier du lot, commande exacte (depuis la racine du dépôt) :

      export TEST_DATABASE_URL="$(sed -n 's/^export TEST_DATABASE_URL=//p' /home/petitdadm/.hermes/cache/scratch/asso-test-db.url)"
      export REDIS_URL="redis://127.0.0.1:56380/0"
      ./.venv/bin/python -m pytest tests/unit/test_auth_lot1.py -q -m "not accessibility" -p no:cacheprovider

  → **141 passed** en 82 s.

- Suite complète (étape 5, exécutée une seule fois), commande exacte (depuis la
  racine du dépôt) :

      export TEST_DATABASE_URL="$(sed -n 's/^export TEST_DATABASE_URL=//p' /home/petitdadm/.hermes/cache/scratch/asso-test-db.url)"
      export REDIS_URL="redis://127.0.0.1:56380/0"
      ./.venv/bin/python -m pytest tests -q -m "not accessibility" -p no:cacheprovider

  → **571 passed, 0 failed, 12 deselected** en 271 s.

- `./.venv/bin/ruff check .` → All checks passed.
- `./.venv/bin/ruff format --check .` → 191 files already formatted.
- Mutations en mémoire uniquement — rien d'écrit sur le disque. Un seul pytest
  à la fois, toujours au premier plan. `.env` non lu. Aucun commit, aucun push,
  aucune tâche réseau sortante, aucune migration.

### Limite connue

Inchangée — les noms qui désignent la boucle locale ne sont pas détectés
(septième passage).

---

# Neuvième passage (2026-12-06) — retrait de la règle redondante « au moins une lettre »

Date : 2026-12-06 — Statut : règle retirée, commentaires corrigés, rapport mis
à jour, gates verts. Aucun changement de comportement du contrôle : la règle
retirée ne refusait aucune valeur à elle seule.

Périmètre : seuls ont été touchés `app/config.py` (une ligne et son
commentaire adjacent), `tests/unit/test_auth_lot1.py` (un commentaire) et ce
rapport. Aucune autre règle du contrôle ne change.

## État mesuré (base du retrait)

Une mesure par mutation (huitième passage, point 1) montre que la règle « un
nom contient au moins une lettre » ne refuse AUCUNE valeur à elle seule : sur
12 noms purement numériques essayés (1.2, 12.34, 0.1, 1.2.3, 123.456,
1.1.1.1.1, 99.1, 8.8.8.8.8, 10.0.0.0.1, 1.2.3.4.5.6, 2026.01, 7.7.7), tous
restent refusés quand cette règle est retirée, parce que la règle « nom
lisible comme un nombre hexadécimal » les refuse déjà (le nom privé de ses
points se lit comme un entier en base 16 et contient au moins un chiffre :
« 12 », « 1234 », « 01 », « 123 »…). La règle est donc redondante, et son
commentaire (qui dit qu'elle bloque `127.1`) est inexact : `127.1` est refusé
par la règle hexadécimale (« 1271 » se lit en base 16).

## Correction 1 — retrait de la règle redondante (`app/config.py`)

Dans `ProductionConfig._validate`, la ligne devient :

```python
if "." not in host:
```

Seule la condition « au moins une lettre » est retirée ; l'exigence « au moins
un point » est CONSERVÉE. Le commentaire adjacent est corrigé : il ne parle
plus de « au moins une lettre » ni de `127.1` pour cette ligne. Le commentaire
de `_lisible_comme_nombre_hex` décrit déjà le blocage de `0x7f.0.0.1` et des
noms hexadécimaux entiers.

**Vérifié par exécution AVANT la modification** (chirurgie de la source d'une
copie en mémoire de `app/config.py`, rien d'écrit sur le disque — même méthode
que les septième et huitième passages) : sous le code muté (condition retirée),
`http://127.1`, `http://1.2` et `http://12.34` restent toutes trois REFUSÉES
(elles l'étaient déjà avant le retrait) : `ProductionConfig._validate` les
refuse avec le message `TASK_BASE_URL`, par la règle du nom ENTIER lisible
comme un nombre hexadécimal — « 1271 », « 12 » et « 1234 » se lisent chacun
comme un entier en base 16 et contiennent au moins un chiffre.

## Correction 2 — tests (`tests/unit/test_auth_lot1.py`)

Les valeurs `http://1.2` et `http://12.34` RESTENT dans la liste « à refuser »
— elles sont toujours refusées, par la règle du nom ENTIER lisible comme un
nombre hexadécimal. Le commentaire d'au-dessus d'elles (cinq lignes, renvoient
à la règle retirée) est remplacé par une ligne disant quelle règle les refuse.
Vérifié : `https://dead.be` et `https://[::ffff:93.184.216.34]` sont bien dans
la liste « à accepter » (non touchées).

## Correction 3 — ce rapport

a. Toute mention de la règle « au moins une lettre » **comme règle active du
   contrôle** est retirée : descriptions du contrôle au quatrième passage
   (point signalé 2 : liste de règles + ajustement (c)), sixième passage
   (description du contrôle + ajustements) et septième passage (correction 1 :
   règles conservées sur les noms) — chaque endroit porte désormais la mention
   du retrait. La section du huitième passage reste l'analyse qui a montré la
   redondance ; elle n'est plus une description active du contrôle.
b. Le ramenage ::ffff est décrit par son rôle réel : **accepter une adresse
   IPv4 publique écrite en IPv6** — `https://[::ffff:93.184.216.34]` est
   ramenée à `93.184.216.34`, publique, aucun drapeau ne tire → acceptée ;
   sans le ramenage, `is_reserved` classe `::ffff:x` en réservée et la refuse.
   C'est déjà le rôle énoncé dans les descriptions du quatrième passage
   (point signalé 2), du sixième passage et du huitième passage (point 3) —
   vérifié, aucune correction supplémentaire n'était nécessaire.
c. Décomptes de tests : **inchangés par ce run** — aucun test ajouté ni
   supprimé (seuls des commentaires ont changé), vérifié par exécution :
   `TestProductionBootRequiresTaskBaseUrl` compte toujours 75 tests (1
   variable absente + 54 refus + 19 acceptations + 1 valeur enregistrée), le
   fichier du lot 141 passed, la suite complète 571 passed.
d. Résultat de la suite complète de l'étape 4, commande exacte incluse (voir
   aussi « Gates de ce run ») :

       export TEST_DATABASE_URL="$(sed -n 's/^export TEST_DATABASE_URL=//p' /home/petitdadm/.hermes/cache/scratch/asso-test-db.url)"
       export REDIS_URL="redis://127.0.0.1:56380/0"
       ./.venv/bin/python -m pytest tests -q -m "not accessibility" -p no:cacheprovider

   → **571 passed, 0 failed, 12 deselected** en 273.62 s.

## Gates de ce run

- Fichier du lot, commande exacte (depuis la racine du dépôt) :

      export TEST_DATABASE_URL="$(sed -n 's/^export TEST_DATABASE_URL=//p' /home/petitdadm/.hermes/cache/scratch/asso-test-db.url)"
      export REDIS_URL="redis://127.0.0.1:56380/0"
      ./.venv/bin/python -m pytest tests/unit/test_auth_lot1.py -q -m "not accessibility" -p no:cacheprovider

  → **141 passed** en 80.26 s.

- Suite complète (étape 4, exécutée une seule fois) : voir correction 3d —
  **571 passed, 0 failed, 12 deselected** en 273.62 s.
- `./.venv/bin/ruff check app/config.py tests/unit/test_auth_lot1.py` → All
  checks passed.
- `./.venv/bin/ruff format --check app/config.py tests/unit/test_auth_lot1.py`
  → 2 files already formatted.
- Vérification préalable au retrait : chirurgie en mémoire uniquement — rien
  d'écrit sur le disque. Un seul pytest à la fois, toujours au premier plan.
  Python du projet uniquement (`./.venv/bin/python`). `.env` non lu. Aucun
  commit, aucun push, aucune tâche réseau sortante, aucune migration.

## Limite connue

Inchangée — les noms qui désignent la boucle locale ne sont pas détectés
(septième passage).

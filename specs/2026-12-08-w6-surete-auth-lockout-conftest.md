# Spec : W6 — sûreté auth (verrouillage par couple compte+IP, fail-open Redis, garde base de test)

Date : 2026-12-08 — Statut : exécutée

## Contexte

Audit K3 (ratés observés en production) + constat W6 :

1. **Lockout = DoS** : le verrouillage actuel (5 échecs ≥ 2 adresses → compte
   verrouillé 15 min) permet à un attaquant connaissant un identifiant de
   verrouiller le compte de la victime en 5 échecs depuis 2 IP. Le compte est
   la clé de verrouillage — il est DoSable par quiconque le connaît.
2. **Redis en panne = portail indisponible** : depuis la spec
   `2026-12-08-fail-closed-lockout-env-lock` (D2), toute panne Redis fait
   refuser les connexions (fail-closed) — indisponibilité totale du portail
   pour un incident infrastructure.
3. **conftest.py peut viser la base DEV** : le verrou D3 existant n'exige que
   la PRÉSENCE de `TEST_DATABASE_URL` ; son message d'aide proposait même
   `assoportail_dev`. Un `drop_all` sur cette URL détruirait la base dev.

## Décisions d'autonomie (documentées, tranchées pour ce lot)

- **D-W6-1 — verrouillage par couple (compte, IP)** : la clé opérationnelle
  du verrouillage est le couple (compte + IP), plus le compte seul. Un compte
  n'est plus verrouillé « transversalement » : 5 échecs depuis IP1 verrouillent
  le couple (compte, IP1) — la victime continue de se connecter depuis son IP
  habituelle. Fenêtre **glissante 10 min** (ZSET Redis, pas de fenêtre fixe
  épinglée au premier échec). Seuil couple : **5 échecs**.
- **D-W6-1b — seau IP global** : second compteur, par adresse IP, tous comptes
  confondus, même fenêtre glissante 10 min. Seuil : **10 échecs**
  (`_IP_BLOCK_ATTEMPTS`, abaissé de 20 à 10). Justification : strictement
  supérieur au seuil couple (5) pour que le verrouillage par couple ait un
  sens propre (marteler UN compte depuis UNE IP le verrouille à 5 sans bloquer
  l'IP pour les autres comptes avant 10) ; assez bas pour rattraper une
  répartition d'échecs sur plusieurs comptes depuis une même IP ; assez haut
  pour une IP partagée (NAT familial) — un membre par erreur 4 fois ne bloque
  pas la maison. Conséquence inhérente : une tentative refusée parce que SON
  couple est déjà verrouillé n'est pas un échec de mot de passe enregistré —
  marteler UN compte depuis UNE IP remplit le seau à 5 (plafond) ; le seau
  ne se remplit qu'en répartissant les échecs sur plusieurs comptes (5+5),
  ce qui est exactement son rôle, un couple verrouillé étant déjà neutralisé.
- **D-W6-1c — succès** : un succès de connexion (ou 2FA, ou réinitialisation,
  ou activation) remet à zéro **LE couple (compte, IP) qui a réussi** — jamais
  les couples des autres comptes, jamais le seau IP (décision revue
  2026-12-06 conservée : quiconque possède un compte ne doit pas pouvoir
  effacer le blocage de son adresse).
- **D-W6-1d — journalisation** : chaque engagement de verrouillage (seuil
  couple atteint, seuil IP atteint) est journalisé en warning serveur avec
  l'identifiant et l'IP — **jamais le mot de passe**.
- **D-W6-2 — fail-open sur panne Redis** : si Redis est injoignable, la
  vérification du verrouillage est **sautée** (la connexion suit son cours
  normal) et un `logger.warning` est émis, **1 fois par heure maximum** (pas à
  chaque requête). Justification : portail associatif — la disponibilité est
  prioritaire ; le risque résiduel (brute force pendant la panne) est atténué
  par Argon2/bcrypt haché, HTTPS et les logs. **Ne touche ni au stockage des
  sessions ni au cache** : uniquement le chemin lockout (`_is_pair_locked_out`,
  `_is_ip_blocked`, enregistrement/effacement des compteurs).
- **D-W6-3 — garde base de test** : conftest refuse le démarrage si le nom de
  la base de `TEST_DATABASE_URL` ne contient pas `test`. `drop_all`/`create_all`
  n'opèrent alors que sur la base de test. Test de régression sur le contrôle
  de chaîne (aucune connexion à la base dev).

## Contradictions signalées (règle harness — non tranchées silencieusement)

- **D2 fail-closed (spec `2026-12-08-fail-closed-lockout-env-lock`, statut
  « exécutée »)** : cette spec avait tranché le refus de login pendant la
  panne Redis. La décision W6 ci-dessus (D-W6-2, instruction mainteneur du
  jour) **la surclasse** : fail-open + warning horodaté. Le fichier de tests
  `tests/unit/test_auth_lockout_fail_closed.py` encode D2 ; il est remplacé
  par `tests/unit/test_auth_lockout_fail_open.py`. La spec D2 reste dans
  l'historique avec son statut ; c'est le code et les tests W6 qui font foi.
- **Message d'aide D3** : il proposait `…/assoportail_dev` comme URL de test —
  désormais refusé par la garde D-W6-3. Le message est corrigé pour proposer
  `…/assoportail_test`.

## Périmètre

- `app/blueprints/auth/routes.py` : compteurs de verrouillage réécrits
  (couples + seau IP, ZSET glissant, fail-open, journalisation) ; appelants
  `_clear_lockout` (login, 2FA, reset, activate).
- `tests/conftest.py` : garde dure sur le nom de la base + purge d'isolation
  des clés de verrouillage entre les tests (les compteurs vivent dans Redis,
  pas en base — `clean_db` ne les voyait pas).
- Tests : nouveau `tests/unit/test_auth_lockout_pair.py` (propriétés a–d),
  nouveau `tests/unit/test_auth_lockout_fail_open.py` (remplace le fichier
  fail_closed, supprimé), nouveau `tests/unit/test_conftest_guard.py` ;
  adaptations documentées de `tests/unit/test_auth_lot1.py` (tests qui
  encodaient la sémantique verrouillée-compte ou le seuil IP 20).
- Nommage des clés Redis : `lockout:pair:{email}:{ip}` et `lockout:ip:{ip}`
  (ZSET). Les anciennes clés `login_fail*` (string/set, TTL ≤ 15 min) sont
  abandonnées : elles expirent seules, aucun risque WRONGTYPE au déploiement.

Ce que la spec ne couvre PAS : le rate-limiter flask-limiter (repli en mémoire
existant — inchangé) ; la vérification 2FA en tant que telle (ne passe pas par
le verrouillage) ; le stockage sessions / cache applicatif ; les autres
findings de l'audit K3 ; aucun commit (règle du lot).

## §1 — Verrouillage par couple compte+IP (D-W6-1)

Propriétés vérifiables :

- a. 5 échecs depuis IP1 sur le compte A → le 6e essai depuis IP1 est refusé
  (message neutre identique) ; MAIS une connexion réussie de A depuis IP2 est
  acceptée immédiatement — pas de verrou transversal.
- b. Un attaquant ne verrouille PAS le compte depuis autant d'IP qu'il veut :
  chaque IP ne verrouille que son propre couple. Après un succès depuis IP2,
  un nouvel essai mauvais depuis IP2 repart de 0 (le couple est remis à
  zéro par le succès).
- c. Des échecs depuis IP1 répartis sur les comptes A et B finissent par
  verrouiller IP1 (seau IP) au-delà du second seuil global IP — le test montre
  la constante (`_IP_BLOCK_ATTEMPTS = 10`) et documente son choix ; un compte
  JAMAIS visé est refusé depuis IP1 verrouillée et accepté depuis IP2.
- d. Un succès depuis IP1 avec le compte A ne débloque pas le compte B : le
  couple (B, IP1) subsiste.
- Fenêtre glissante : des échecs plus vieux que 10 min ne comptent plus.

## §2 — Fail-open sur panne Redis (D-W6-2)

- Faux Redis qui lève `ConnectionError` → une connexion au mot de passe valide
  aboutit (session ouverte).
- Le warning de panne est émis au plus 1 fois par heure (caplog : plusieurs
  tentatives en panne → un seul warning).
- Au retour de Redis, les compteurs repartent proprement : les échecs survenus
  pendant la panne n'ont pas été enregistrés (Redis injoignable à
  l'écriture) ; les échecs postérieurs comptent à partir de zéro et le
  verrouillage reprend son cours (5 échecs → couple verrouillé).
- Le chemin réinitialisation passe aussi en fail-open (le formulaire s'affiche
  au lieu de la page « adresse bloquée » pendant la panne).

## §3 — Garde conftest sur la base de test (D-W6-3)

- Au chargement de `tests/conftest.py` : si `TEST_DATABASE_URL` est défini et
  que le nom de la base (segment path de l'URL) ne contient pas `test`
  (insensible à la casse — couvre `assoportail_test`, suffixe `_test`,
  `test_*`) → `pytest.UsageError`, la suite ne démarre pas. La présence
  obligatoire des variables (D3 existant) est conservée.
- `drop_all`/`create_all` (fixture `app`) n'opèrent que sur cette base de test
  — garantie par la garde au chargement.
- Test de régression `tests/unit/test_conftest_guard.py` : contrôle de chaîne
  pur — refus sur `…/assoportail_dev`, acceptation sur `…/assoportail_test`.
  Aucune connexion réelle à la base dev.

## Tests

TDD strict : chaque propriété a son test rouge AVANT implémentation.

- §1 → `tests/unit/test_auth_lockout_pair.py` :
  `TestLockoutConstants` (5 / 600 s / 10 — constantes montrées et documentées),
  `TestPairLockoutNoCrossLock` (a : pas de verrou transversal ; b1 :
  attaquant multi-IP ne verrouille pas le compte ; b2 :
  `test_success_resets_the_pair_from_zero`),
  `TestIpBucket::test_ip_bucket_locks_after_threshold` (c, montre la
  constante), `TestPairIsolation::test_success_one_account_does_not_unlock_another`
  (d), `TestSlidingWindow::test_old_failures_age_out_of_the_window`
  (fenêtre glissante).
- §2 → `tests/unit/test_auth_lockout_fail_open.py` :
  `test_valid_login_succeeds_when_redis_down`,
  `test_outage_warning_emitted_at_most_once_per_hour`,
  `test_counters_restart_clean_when_redis_returns`,
  `test_reset_password_succeeds_when_redis_down`.
- §3 → `tests/unit/test_conftest_guard.py` :
  `test_guard_refuses_dev_database_url`, `test_guard_accepts_test_database_url`,
  `test_guard_accepts_any_name_containing_test`,
  `test_guard_refuses_nameless_database_url`.
- Adaptations de `tests/unit/test_auth_lot1.py` (chacune documentée au
  rapport) : suppression de `test_five_failures_from_two_ips_lock` (testait
  exactement la propriété DoS K3 — remplacé par §1a) ;
  `test_ip_blocked_at_twenty_failures` renommé
  `test_ip_blocked_at_threshold_failures` (constante) ; les 4 tests qui
  remplissaient le seau IP avec UN seul compte le remplissent par répartition
  sur deux comptes (5+5) — sous W6, cinq échecs sur un couple le verrouillent
  et figent le seau à 5 (conséquence documentée en D-W6-1b) ;
  assertions Redis directes recadaptées aux clés ZSET `lockout:*`.
- Suppression de `tests/unit/test_auth_lockout_fail_closed.py` (remplacé par
  la décision D-W6-2 — voir Contradictions).

## Hors périmètre (noté, non tranché)

- Alerte opérateur active sur panne Redis (au-delà du warning loggé).
- Les autres findings K3 / audit 2026-12-05 (lots suivants).
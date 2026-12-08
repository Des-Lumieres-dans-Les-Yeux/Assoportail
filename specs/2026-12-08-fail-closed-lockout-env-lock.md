# Spec : Verrouillage fail-closed (D2) + verrou environnement des tests (D3)

Date : 2026-12-08 — Statut : exécutée

## Contexte

L'audit approfondi 2026-12-08 (`audit-findings/2026-12-08-deep/02-auth-security.md`,
finding F-AUTH-7) confirme que le verrouillage anti-brute-force est **fail-open** :
si Redis est indisponible, `_is_locked_out` / `_is_ip_blocked` renvoient `False` et la
connexion est laissée passer — pendant toute la panne, une tentative de brute force
devient indistinguable d'une connexion légitime. Deux décisions mainteneur : D2
verrouillage fail-closed, D3 verrou environnement de la suite de tests (ne jamais
frapper par défaut 5432/6379).

## Périmètre

- D2 : le chemin de vérification du verrouillage dans
  `app/blueprints/auth/routes.py` (`_is_locked_out`, `_is_ip_blocked`) passe en
  refus de login quand Redis lève une exception.
- D3 : `tests/conftest.py` refuse le démarrage de la suite si `TEST_DATABASE_URL`
  ou `REDIS_URL` ne sont pas définies dans l'environnement.
- Tests D2 : nouveau fichier `tests/unit/test_auth_lockout_fail_closed.py`.
- Vérification D3 : inline (lancement pytest sans/avec exports).

Ce que la spec ne couvre PAS : `_record_failed_attempt` et `_clear_lockout`
(chemins d'écriture — inchangés, voir §1 dernier point) ; le rate-limiter
flask-limiter (repli en mémoire existant, §7 du lot1 — inchangé) ; la vérification
2FA (ne passe pas par le verrouillage) ; aucun commit (règle du lot).

## §1 — D2 : refus de login quand le verrouillage est vérifiable en panne

Propriété : quand la vérification du verrouillage (compte verrouillé OU adresse
bloquée) ne peut pas aboutir car Redis lève une exception, la tentative est
**refusée** ( échec de disponibilité = refusé), avec :

- le **message neutre exact** du verrouillage réel (« Adresse email ou mot de
  passe incorrect. ») — aucune énumération, aucun signal distinct entre
  « compte verrouillé », « adresse bloquée » et « infrastructure en panne » ;
- la **même forme de réponse** que le refus de verrouillage existant
  (re-rendu du formulaire, HTTP 200 + flash) — décision documentée : pas de
  401/429 dédié, car un code distinct serait précisément le signal
  d'énumération que MD-2 interdit ; le choix 401/429 est écarté au profit de
  l'identularé avec le refus réel ;
- un **warning journalisé** côté serveur (distinction panne/réel réservée
  aux logs, jamais à l'utilisateur) ;
- **aucune écriture** déclenchée par ce refus : pas de compteur incrémenté
  (Redis est down de toute façon), pas de verrou fantôme en base (le
  verrouillage vit uniquement dans Redis ; la ligne utilisateur est intacte) ;
- au **retour de Redis**, les compteurs existants sont intacts (ni effacés ni
  modifiés par la panne) et le verrouillage réel reprend son cours normal ;
- le même fail-closed vaut pour le contrôle d'adresse bloquée du chemin
  réinitialisation de mot de passe (`reset_password` → page neutre
  `reset_blocked.html`, déjà sans énumération).

Chemin d'écriture NON concerné (documenté) : `_record_failed_attempt` garde son
avale-tranquille (warning) — si Redis est down, le refus intervient AVANT
(la vérification échoue d'abord) ; s'il ne lève qu'à l'écriture, la perte d'un
compteur est couverte par la fenêtre de 15 min et le fail-closed des lectures.
`_clear_lockout` inchangé (idem : unreachable en panne complète).

## §2 — D3 : la suite refuse les infrastructures par défaut

Propriété : `tests/conftest.py`, dès les premières lignes (avant tout import
`app`), si `TEST_DATABASE_URL` ou `REDIS_URL` est absente de l'environnement :

- `pytest.UsageError` explicite : refus de frapper 5432/6379 par défaut, avec
  rappel des exports attendus (infra locale du wiki : pg 55440 / redis 56380 /
  base `assoportail_dev`) ;
- mode local-ease : `ALLOW_DEFAULT_TEST_INFRA=1` contourne le refus (cas CI ou
  machine avec infra par défaut assumée) mais affiche un **warning rouge en
  entête** (stderr, ANSI) rappelant le risque ; sans cette variable, pas de
  démarrage. Décision documentée : pas d'auto-complétion magique des URLs du
  wiki — l'export explicite reste la seule voie nomade.

## Tests

- D2 (fichier `tests/unit/test_auth_lockout_fail_closed.py`, TDD rouge d'abord) :
  - §1a : helpers unitaires — `_is_locked_out` / `_is_ip_blocked` renvoient
    `True` sur exception Redis (mock de l'exception).
  - §1b : HTTP — Redis down + **bon mot de passe** → login refusé, message
    identique à celui d'un mot de passe erroné, session non ouverte.
  - §1c : anti-énumération — le refus panne ne contient ni « verrouillé »,
    ni « indisponible », ni signal distinct ; le warning serveur est loggé.
  - §1d : Redis revient → compteurs intacts (ni incrémentés par la
    panne, ni effacés) ; ligne utilisateur intacte (pas de verrou fantôme DB) ;
    connexion légitime possible après retour (pas de lockout fantôme).
  - §1e : `reset_password` avec Redis down → page neutre `reset_blocked.html`.
- D3 (inline-verify, pas de test pytest — le garde-fou vit dans le conftest
  lui-même) :
  - sans exports → `pytest --collect-only` → UsageError immédiat ;
  - `ALLOW_DEFAULT_TEST_INFRA=1` sans exports → collecte possible + warning
    rouge en entête ;
  - avec exports → `tests/unit/test_auth_lot1.py -q` passe.
- Vérification « 16 tests fail-open » de l'audit : les 16 tests qui échouaient
  sans export étaient des tests de verrouillage **réel** exigeant Redis (ils
  attendent le verrouillage, pas le fail-open). Avec les exports + fail-closed,
  la suite lot1 doit rester verte sans adaptation ; tout échec observé sera
  analysé et adapté uniquement si l'attendu explicite était « fail-open par
  design » (chaque adaptation documentée ici).

## Hors périmètre (noté, non tranché)

- Le finding F-AUTH-4 (cookie remember) et les autres findings de l'audit
  restent aux lots suivants.
- Alerte opérateur active sur panne Redis (au-delà du warning loggé).

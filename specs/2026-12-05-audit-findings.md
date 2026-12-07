# Audit 2026-12-05 — qualité, sécurité, mise en production

**Statut** : rapport de constats, non commité (convention : les rapports restent
en local ; les corrections passent par une spec commitée séparément).
**Cible** : HEAD `9599d3f`.
**Méthode** : lecture du code et exécutions locales isolées. Chaque constat dit
s'il a été reproduit ou seulement lu.

## Constats

### MAIL-1 [Moyen, latent] Envoi SMTP d'une pièce jointe non `application/*` : `TypeError`

- **Lieu** : `app/services/mailer.py:450` (`_attach_files`), appelé par
  `_send_via_smtp_with_attachments` (ligne 480).
- **Défaut** : `MIMEBase(main_type, sub_type, {"Name": safe_filename})` passe un
  dictionnaire en troisième argument positionnel. La signature est
  `MIMEBase(_maintype, _subtype, *, policy=None, **_params)` : l'appel lève
  `TypeError: MIMEBase.__init__() takes 3 positional arguments but 4 were given`.
- **Reproduit** (appel direct de `_send_via_smtp_with_attachments`, SMTP simulé) :
  - pièce `image/png` → `TypeError` ;
  - pièce `text/plain` → `TypeError` ;
  - pièce `application/pdf` → envoi réussi (ce type emprunte la branche
    `MIMEApplication`).
- **Portée actuelle** : les trois seules pièces jointes construites par
  l'application sont des PDF (`convention_*.pdf`, `guide-accueil-flipper.pdf`,
  `affiche_*.pdf`, construits dans `app/blueprints/centers/routes.py` lignes
  1213, 1223 et 1231). Elles prennent la branche qui fonctionne. Le défaut n'est
  donc pas déclenchable aujourd'hui par un utilisateur.
- **Conséquence si déclenché** : la fonction retourne `False` (l'exception est
  capturée et journalisée), l'email n'est pas envoyé par SMTP.
- **Pourquoi le test existant ne le voit pas** : `tests/unit/test_centers.py`
  (ligne 404) remplace l'envoi par un mock et vérifie seulement le nombre de
  pièces jointes.
- **Remède** : passer le nom en argument nommé, comme le fait déjà la branche
  `MIMEApplication` deux lignes plus bas :
  `MIMEBase(main_type, sub_type, Name=safe_filename)`. Ajouter un test qui
  construit le message avec une pièce `image/png` et une pièce `text/plain`
  sans passer par un mock de `_attach_files`.
- **Correction triviale et rapide** (une ligne, plus un test).

### Remarque associée

`ty` signale ce site depuis le lot de typage
(`too-many-positional-arguments`, `app/services/mailer.py:450`). Le diagnostic
de typage et ce défaut fonctionnel ont la même cause.

"""Publication sur les réseaux : post supprimé, propriété post_url, lien « Voir ».

- une publication supprimée échoue avec une erreur claire ;
- §2 spec 2026-12-18 : propriété ``SocialPublishLog.post_url`` (remote_url
  prioritaire, sinon URL LinkedIn dérivée de l'URN remote_id, sinon None) ;
- §3 spec 2026-12-18 : le lien « Voir » du journal (detail.html) suit post_url.
"""

import pytest
from flask import Flask
from flask.testing import FlaskClient

import app.tasks.social as social
from app.extensions import db
from app.models.social import (
    PublishLogStatus,
    SocialPost,
    SocialPostStatus,
    SocialPublishLog,
)
from tests.conftest import UserInfo

_CREDS = {
    "site_url": "https://wp.example",
    "username": "u",
    "app_password": "p",
    "page_id": "1",
    "page_access_token": "t",
    "ig_user_id": "1",
    "access_token": "t",
    "organization_id": "1",
}


@pytest.mark.parametrize("platform", ["wordpress", "facebook", "instagram", "linkedin"])
def test_publishing_a_deleted_post_raises_lookup_error(
    app: Flask, monkeypatch, platform: str
) -> None:
    monkeypatch.setattr(social, "_get_account_creds", lambda _platform: _CREDS)
    with app.app_context():
        with pytest.raises(LookupError, match="introuvable"):
            social._dispatch_publish(999_999, platform)


# ---------------------------------------------------------------------------
# §2 — propriété post_url sur SocialPublishLog (spec 2026-12-18)
# ---------------------------------------------------------------------------


class TestPublishLogPostUrl:
    """post_url : remote_url prioritaire, sinon URN LinkedIn, sinon None."""

    def test_remote_url_wins_when_set(self) -> None:
        """remote_url renseigné → renvoyé tel quel, même avec un URN LinkedIn."""
        log = SocialPublishLog(
            platform="linkedin",
            status=PublishLogStatus.SUCCESS,
            remote_id="urn:li:ugcPost:A",
            remote_url="https://exemple.test/post/a",
        )
        assert log.post_url == "https://exemple.test/post/a"

    def test_linkedin_urn_builds_public_url(self) -> None:
        """linkedin + remote_id préfixé urn:li: → URL publique construite."""
        log = SocialPublishLog(
            platform="linkedin",
            status=PublishLogStatus.SUCCESS,
            remote_id="urn:li:share:B",
            remote_url="",
        )
        assert log.post_url == "https://www.linkedin.com/feed/update/urn:li:share:B"

    def test_linkedin_without_urn_prefix_is_none(self) -> None:
        """linkedin + remote_id sans préfixe urn:li: → None (pas d'URL fantaisiste)."""
        log = SocialPublishLog(
            platform="linkedin",
            status=PublishLogStatus.SUCCESS,
            remote_id="64181234567890",
            remote_url=None,
        )
        assert log.post_url is None

    def test_other_platform_without_remote_url_is_none(self) -> None:
        """autre plateforme sans remote_url → None."""
        log = SocialPublishLog(
            platform="facebook",
            status=PublishLogStatus.SUCCESS,
            remote_id="fb-post-1",
            remote_url=None,
        )
        assert log.post_url is None


# ---------------------------------------------------------------------------
# §3 — lien « Voir » du journal conditionné à post_url (spec 2026-12-18)
# ---------------------------------------------------------------------------


class TestDetailPublishLogLink:
    """Le lien « Voir » des logs success suit log.post_url (detail.html)."""

    def test_voir_link_uses_derived_url_for_historic_linkedin_log(
        self, app: Flask, bureau_client: FlaskClient, bureau_user: UserInfo
    ) -> None:
        """Log LinkedIn historique (remote_url vide, remote_id URN) → lien « Voir »
        vers l'URL construite depuis l'URN."""
        with app.app_context():
            post = SocialPost(
                title="Post LinkedIn historique",
                body_html="<p>Bonjour</p>",
                status=SocialPostStatus.PUBLISHED,
                created_by_id=bureau_user.id,
            )
            db.session.add(post)
            db.session.commit()
            db.session.add(
                SocialPublishLog(
                    post_id=post.id,
                    platform="linkedin",
                    status=PublishLogStatus.SUCCESS,
                    remote_id="urn:li:ugcPost:HIST",
                    remote_url="",
                )
            )
            db.session.commit()
            post_id = post.id

        response = bureau_client.get(f"/social/{post_id}")
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        assert 'href="https://www.linkedin.com/feed/update/urn:li:ugcPost:HIST"' in html

"""Expiry alerts and reminders must ignore memberships already renewed."""

from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

from flask import Flask
from flask.testing import FlaskClient

from app.extensions import db as _db
from app.models.member import Membership, MembershipSource
from tests.conftest import UserInfo


def _add(
    app: Flask,
    user_id: int,
    *,
    expires_in: int,
    pending: bool = False,
) -> None:
    """Insert a membership expiring ``expires_in`` days from today."""
    expires = date.today() + timedelta(days=expires_in)
    with app.app_context():
        _db.session.add(
            Membership(
                user_id=user_id,
                source=MembershipSource.CASH,
                amount=Decimal("15.00"),
                started_at=expires - timedelta(days=365),
                expires_at=expires,
                is_pending=pending,
            )
        )
        _db.session.commit()


def _superseded_flags(app: Flask) -> dict[int, bool]:
    """Return {expires_in_days: kept_by_not_superseded} for all rows."""
    with app.app_context():
        kept = set(
            _db.session.scalars(_db.select(Membership.id).where(Membership.not_superseded()))
        )
        rows = _db.session.scalars(_db.select(Membership)).all()
        return {(m.expires_at - date.today()).days: m.id in kept for m in rows}


class TestNotSuperseded:
    """Membership.not_superseded() SQL filter."""

    def test_single_membership_is_kept(self, app: Flask, member_user: UserInfo):
        _add(app, member_user.id, expires_in=10)
        assert _superseded_flags(app) == {10: True}

    def test_renewed_membership_is_superseded(self, app: Flask, member_user: UserInfo):
        _add(app, member_user.id, expires_in=10)
        _add(app, member_user.id, expires_in=375)
        assert _superseded_flags(app) == {10: False, 375: True}

    def test_pending_renewal_does_not_supersede(self, app: Flask, member_user: UserInfo):
        _add(app, member_user.id, expires_in=10)
        _add(app, member_user.id, expires_in=375, pending=True)
        assert _superseded_flags(app)[10] is True

    def test_other_members_renewal_does_not_supersede(
        self, app: Flask, member_user: UserInfo, bureau_user: UserInfo
    ):
        _add(app, member_user.id, expires_in=10)
        _add(app, bureau_user.id, expires_in=375)
        assert _superseded_flags(app)[10] is True


class TestDashboardBanner:
    """Bureau dashboard banner of memberships expiring within 30 days."""

    def test_renewed_member_not_listed(
        self,
        app: Flask,
        bureau_client: FlaskClient,
        member_user: UserInfo,
        bureau_user: UserInfo,
    ):
        _add(app, member_user.id, expires_in=10)
        _add(app, member_user.id, expires_in=375)  # renewed
        _add(app, bureau_user.id, expires_in=12)  # not renewed
        html = bureau_client.get("/").get_data(as_text=True)
        assert "Alice Dupont" not in html
        assert "Bob Martin" in html
        assert "1 adhésion" in html

    def test_no_banner_when_everyone_renewed(
        self, app: Flask, bureau_client: FlaskClient, member_user: UserInfo
    ):
        _add(app, member_user.id, expires_in=10)
        _add(app, member_user.id, expires_in=375)
        html = bureau_client.get("/").get_data(as_text=True)
        assert "dans les 30 jours" not in html


class TestExpiryReminders:
    """Daily 30/7-day reminder e-mails."""

    def test_reminder_skipped_for_renewed_member(
        self, app: Flask, member_user: UserInfo, bureau_user: UserInfo
    ):
        from app.tasks.reminders import check_membership_expiry

        _add(app, member_user.id, expires_in=30)
        _add(app, member_user.id, expires_in=365)  # renewed
        _add(app, bureau_user.id, expires_in=30)  # not renewed

        with (
            app.test_request_context(),
            patch("app.services.mailer.send_membership_expiry_email") as send,
        ):
            # .run() bypasses the ContextTask wrapper (which builds its own app).
            check_membership_expiry.run()

        recipients = [c.kwargs["to_email"] for c in send.call_args_list]
        assert recipients == [bureau_user.email]

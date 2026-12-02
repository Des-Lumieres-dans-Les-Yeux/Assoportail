"""Tests pour app.security.safe_local_path (validation des redirections)."""

import pytest

from app.security import safe_local_path


@pytest.mark.parametrize(
    "target",
    ["/", "/events/", "/machines/3?x=1", "/ok/path#frag", "/%5Cevil.com"],
)
def test_accepts_same_site_paths(target: str) -> None:
    assert safe_local_path(target) == target


@pytest.mark.parametrize(
    "target",
    [
        None,
        "",
        "evil.com",
        "https://evil.com",
        "//evil.com",
        "/\\evil.com",  # les navigateurs lisent "\" comme "/"
        "/\\/evil.com",
        "/\t/evil.com",  # tabulations/retours ligne ignorés par les navigateurs
        "/\n/evil.com",
        "/\r/evil.com",
        "/\x00/evil.com",
    ],
)
def test_rejects_offsite_or_ambiguous_targets(target: str | None) -> None:
    assert safe_local_path(target) is None

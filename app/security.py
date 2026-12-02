"""Small, dependency-free security helpers shared by blueprints."""

from urllib.parse import urlsplit


def safe_local_path(target: str | None) -> str | None:
    """Return ``target`` if it is a same-site absolute path, else ``None``.

    Used to validate user-supplied redirect targets (``?next=``, ``_next``).
    A bare ``startswith("/")`` check is not enough: browsers normalise ``\\``
    to ``/`` and ignore tabs/newlines inside a URL, so ``/\\evil.com`` and
    ``/\\t/evil.com`` are both treated as ``//evil.com`` (protocol-relative,
    off-site). Anything containing a backslash or a control character is
    therefore rejected, as is anything that parses with a scheme or host.
    """
    if not target or not target.startswith("/") or target.startswith("//"):
        return None
    if "\\" in target or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in target):
        return None
    parts = urlsplit(target)
    if parts.scheme or parts.netloc:
        return None
    return target

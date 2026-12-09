"""IS-2R3S1: exact HTTPS origins configured by the provider integration."""

from urllib.parse import urlsplit


def _origin(value, *, policy=False):
    if not isinstance(value, str) or not value:
        return None
    if any(character.isspace() or ord(character) < 32 or ord(character) == 127
           for character in value) or "\\" in value:
        return None
    try:
        parsed = urlsplit(value)
        if parsed.scheme != "https" or not parsed.hostname:
            return None
        if parsed.username is not None or parsed.password is not None:
            return None
        if policy and (parsed.path not in ("", "/") or parsed.query or parsed.fragment):
            return None
        port = parsed.port
        return parsed.hostname.lower(), 443 if port is None else port
    except ValueError:
        return None


def is_approved_checkout_destination(provider, destination):
    """Fail closed on absent, empty, or malformed server-side policy.

    Subdomains are not implicitly trusted. HTTPS default port 443 is
    equivalent to an omitted port. No policy is inferred from the response.
    """
    policy = getattr(provider, "allowed_checkout_origins", None)
    if not isinstance(policy, (tuple, list, set, frozenset)) or not policy:
        return False
    approved = {_origin(item, policy=True) for item in policy}
    if None in approved:
        return False
    candidate = _origin(destination)
    return candidate is not None and candidate in approved

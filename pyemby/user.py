"""
pyemby.user
~~~~~~~~~~~~~~~~~~~~
User account class.
Copyright (c) 2017-2026 John Mihalic <https://github.com/mezz64>
Licensed under the MIT license.

"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
import re
from typing import Any

# Emby writes dates like 2026-12-23T02:58:17.2120578Z: seven fractional
# digits, which datetime.fromisoformat() only accepts from Python 3.11.
_EMBY_DATE = re.compile(
    r'^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:\d{2})?$')


def parse_emby_date(value: Any) -> datetime | None:
    """Parse an Emby date string into an aware datetime, or return None."""
    if not isinstance(value, str):
        return None
    match = _EMBY_DATE.match(value)
    if match is None:
        return None
    base, fraction, offset = match.groups()
    text = base
    if fraction:
        text += '.' + fraction[:6].ljust(6, '0')
    if offset and offset != 'Z':
        text += offset
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


class EmbyUser(object):
    """One user account on the Emby server.

    A snapshot taken when it was fetched; call EmbyServer.get_users() or
    get_user() again for current values. The server's full record is in
    raw.
    """

    def __init__(self, raw: Mapping[str, Any]) -> None:
        self.raw = raw

    def __repr__(self) -> str:
        return '<EmbyUser {!r} {}>'.format(self.name, self.id)

    @property
    def _policy(self) -> Mapping[str, Any]:
        policy = self.raw.get('Policy')
        return policy if isinstance(policy, Mapping) else {}

    @property
    def id(self) -> str:
        """The user's ID, as in EmbyDevice.user_id."""
        return str(self.raw.get('Id', ''))

    @property
    def name(self) -> str:
        """The user's name."""
        return str(self.raw.get('Name', ''))

    @property
    def server_id(self) -> str | None:
        """The ID of the server the user belongs to."""
        return self.raw.get('ServerId')

    @property
    def is_administrator(self) -> bool:
        """True if the user can manage the server."""
        return bool(self._policy.get('IsAdministrator', False))

    @property
    def is_hidden(self) -> bool:
        """True if the user is hidden from the server's login screen."""
        return bool(self._policy.get('IsHidden', False))

    @property
    def is_disabled(self) -> bool:
        """True if the user is not allowed to sign in."""
        return bool(self._policy.get('IsDisabled', False))

    @property
    def has_password(self) -> bool:
        """True if the user needs a password to sign in."""
        return bool(self.raw.get('HasPassword', False))

    @property
    def primary_image_tag(self) -> str | None:
        """Tag of the user's profile picture, or None if there is none."""
        return self.raw.get('PrimaryImageTag')

    @property
    def last_activity_date(self) -> datetime | None:
        """When the user last used the server (UTC), if known."""
        return parse_emby_date(self.raw.get('LastActivityDate'))

    @property
    def last_login_date(self) -> datetime | None:
        """When the user last signed in (UTC), if known."""
        return parse_emby_date(self.raw.get('LastLoginDate'))

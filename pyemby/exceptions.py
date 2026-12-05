"""
pyemby.exceptions
~~~~~~~~~~~~~~~~~~~~
Exceptions raised by pyEmby
Copyright (c) 2017-2026 John Mihalic <https://github.com/mezz64>
Licensed under the MIT license.

"""


class EmbyError(Exception):
    """Base class for errors talking to an Emby server."""


class EmbyAuthError(EmbyError):
    """The server rejected the API key (HTTP 401 or 403)."""


class EmbyConnectionError(EmbyError):
    """The server could not be reached or did not answer like Emby.

    Covers network errors, timeouts, HTTP error statuses other than
    401/403, and responses that are not valid JSON.
    """

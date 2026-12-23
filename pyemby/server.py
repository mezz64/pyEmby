"""
pyemby.server
~~~~~~~~~~~~~~~~~~~~
Provides api for Emby server
Copyright (c) 2017-2021 John Mihalic <https://github.com/mezz64>
Licensed under the MIT license.

"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
import ipaddress
import logging
import json
import uuid
from urllib.parse import quote
import asyncio
import warnings
from typing import Any, TypeVar

import aiohttp

from pyemby.device import EmbyDevice, Session, watched_values
from pyemby.constants import (
    __version__, DEFAULT_TIMEOUT, DEFAULT_HEADERS, API_URL, SOCKET_URL,
    RECONNECT_MAX_DELAY, FAST_RECONNECT_DELAY, FAST_RECONNECT_WINDOW,
    PYEMBY_CLIENT, PYEMBY_DEVICE_NAME,
    STATE_PAUSED, STATE_PLAYING, STATE_IDLE)
from pyemby.exceptions import (
    EmbyError, EmbyAuthError, EmbyConnectionError)
from pyemby.helpers import deprecated_name, clean_none_dict_values
from pyemby.user import EmbyUser

_LOGGER = logging.getLogger(__name__)

_T = TypeVar('_T')


class _NotFoundError(EmbyConnectionError):
    """HTTP 404 from a GET; callers that expect one turn it into EmbyError."""


async def _wait_with_timeout(awaitable: Awaitable[_T], timeout: float) -> _T:
    """Await with a timeout, like asyncio.wait_for, without losing cancels.

    On Python 3.11 and earlier, asyncio.wait_for swallows a cancellation
    that arrives in the same loop iteration as the awaitable finishing: it
    returns the result (or raises the awaitable's exception) instead of
    raising CancelledError. pyEmby's retry loops would then keep running
    after their task was cancelled. asyncio.wait never swallows the
    caller's cancellation, on any version.

    Raises asyncio.TimeoutError on timeout (the same exception wait_for
    raises), cancelling the awaitable.
    """
    task = asyncio.ensure_future(awaitable)
    try:
        done, _ = await asyncio.wait({task}, timeout=timeout)
    except asyncio.CancelledError:
        if task.done() and not task.cancelled():
            task.exception()  # mark retrieved; we are being cancelled
        task.cancel()
        raise
    if not done:
        task.cancel()
        await asyncio.wait({task})
        raise asyncio.TimeoutError()
    return task.result()

def _url_host(host: str) -> str:
    """Return host as it must appear in a URL.

    IPv6 literals go in brackets (http://[::1]:8096); without them the
    address's colons run into the port. A zone ID (fe80::1%eth0) is
    percent-encoded as URLs require. Hostnames, IPv4 addresses and hosts
    already in brackets are returned unchanged.
    """
    host = str(host).strip()
    address, _, zone = host.partition('%')
    try:
        ipv6 = ipaddress.IPv6Address(address)
    except ValueError:
        return host
    if zone:
        return '[{}%25{}]'.format(ipv6, zone)
    return '[{}]'.format(ipv6)


"""
Some general project notes that don't fit anywhere else:

Emby api workflow:
Any command-style actions are completed through the http api, not websockets.
Websocket provides play start and play stop notifications by default.
Can request session updates via:
{"MessageType":"SessionsStart", "Data": "0,1500"}
{"MessageType":"SessionsStop", "Data": ""}

Http api and websocket connection are handled async,
everything else can be done with normal methods
"""


class EmbyServer(object):
    """Emby test."""
    def __init__(self, host: str, api_key: str, port: int = 8096,
                 ssl: bool = False,
                 loop: asyncio.AbstractEventLoop | None = None,
                 session: aiohttp.ClientSession | None = None,
                 device_id: str | None = None) -> None:
        """Initialize base class.

        session: optional aiohttp.ClientSession to use for all requests.
        If omitted, pyEmby creates its own session on first use and closes
        it in stop(). A session passed in is never closed by pyEmby.

        device_id: optional stable ID that pyEmby registers with the server.
        Defaults to uuid.getnode(), which can change between restarts (for
        example when a container gets a new network address); each change
        leaves another stale session and device entry on the server.

        loop: deprecated, leave it out. Created inside a running event
        loop, pyEmby uses that loop and start() returns immediately.
        Created outside one, pyEmby makes a private loop that start() runs,
        blocking until stop(); if start() is then called inside a running
        loop after all, pyEmby switches to it.
        """
        self._host = host
        self._api_key = api_key
        self._port = port
        self._ssl = ssl

        self._sessions: list[Session] | None = None
        self._devices: dict[str, EmbyDevice] = {}

        _LOGGER.debug("pyEmby %s initializing new server at: %s",
                      __version__, host)

        if loop is not None:
            warnings.warn(
                'The loop argument of EmbyServer is deprecated and will be '
                'removed; pyEmby uses the running event loop.',
                DeprecationWarning, stacklevel=2)
            self._event_loop = loop
            self._own_loop = False
        else:
            try:
                self._event_loop = asyncio.get_running_loop()
                self._own_loop = False
            except RuntimeError:
                # Standalone use: no loop is running, so start() will run
                # a private one (see _use_running_loop for the exception).
                _LOGGER.debug("Creating our own event loop.")
                self._event_loop = asyncio.new_event_loop()
                self._own_loop = True

        # Enable for asyncio debug logging
        # self._event_loop.set_debug(True)

        self._api_id: str | int = (str(device_id) if device_id is not None
                                   else uuid.getnode())

        # The API key is sent as a header, never in the URL. Besides keeping
        # it out of URLs and server logs, this matters for how Emby labels
        # our websocket session: with ?api_key= in the URL, Emby names the
        # session after the API key (e.g. "HomeAssistant") instead of using
        # Client="pyEmby" below, so it can't be recognized as ours.
        self._headers = DEFAULT_HEADERS.copy()
        self._headers['X-Emby-Token'] = api_key
        self._headers.update({'x-emby-authorization':
                              'MediaBrowser Client="{}",'
                              'Device="{}",'
                              'DeviceId="{}",'
                              'Version="{}"'.format(
                                  PYEMBY_CLIENT, PYEMBY_DEVICE_NAME,
                                  self._api_id, __version__)})

        # The session is created lazily (see _get_session) so that the
        # server object can be constructed outside a running event loop.
        self._api_session = session
        self._own_session = session is None

        self.wsck: aiohttp.ClientWebSocketResponse[bool] | None = None

        # Callbacks
        self._new_devices_callbacks: list[Callable[[int], None]] = []
        self._stale_devices_callbacks: list[Callable[[str], None]] = []
        self._update_callbacks: list[tuple[Callable[[str], None], str]] = []
        self._connection_callbacks: list[Callable[[bool], None]] = []
        self._event_callbacks: list[Callable[[str, Any], None]] = []

        self._connected = False
        self._shutdown = False
        self._registered = False

        # Keep references to background tasks so they are not garbage
        # collected while running, and so stop() can cancel them.
        self._register_task: asyncio.Task[None] | None = None
        self._socket_task: asyncio.Task[None] | None = None

    def _use_running_loop(self) -> None:
        """Switch to the running event loop if called inside one.

        Covers a server constructed outside a running loop (so pyEmby made
        a private one) and then started from inside one, e.g. from a
        coroutine run with asyncio.run(). Tasks and callbacks must go to
        the loop that is actually running. No-op outside a running loop.
        """
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            return
        if running is self._event_loop:
            return
        if self._own_loop and not self._event_loop.is_running():
            self._event_loop.close()
        _LOGGER.debug('Using the running event loop.')
        self._event_loop = running
        self._own_loop = False

    def _get_session(self) -> aiohttp.ClientSession:
        """Return the aiohttp session, creating our own if needed."""
        if self._api_session is None or (self._own_session
                                         and self._api_session.closed):
            self._api_session = aiohttp.ClientSession()
        return self._api_session

    @property
    def unique_id(self) -> str | int:
        """Return unique ID for connection to Emby."""
        return self._api_id

    @property
    def connected(self) -> bool:
        """True while subscribed to live session updates from the server.

        False before the first connection, while reconnecting after the
        websocket drops, and after stop(). Device states are not updated
        while this is False, so a caller may show devices as unavailable.
        """
        return self._connected

    @property
    def api_key(self) -> str:
        """ Return api key. """
        return self._api_key

    @property
    @deprecated_name('get_sessions')
    def sessions(self) -> list[Session] | None:
        """ Return sessions json. """
        return self._sessions

    @property
    def devices(self) -> dict[str, EmbyDevice]:
        """ Return devices dictionary. """
        return self._devices

    def add_new_devices_callback(self, callback: Callable[[int], None]) -> None:
        """Register as callback for when new devices are added. """
        self._new_devices_callbacks.append(callback)
        _LOGGER.debug('Added new devices callback to %s', callback)

    def _do_new_devices_callback(self, msg: int) -> None:
        """Call registered callback functions."""
        for callback in self._new_devices_callbacks:
            _LOGGER.debug('Devices callback %s', callback)
            self._event_loop.call_soon(callback, msg)

    def add_stale_devices_callback(
            self, callback: Callable[[str], None]) -> None:
        """Register as callback for when stale devices exist. """
        self._stale_devices_callbacks.append(callback)
        _LOGGER.debug('Added stale devices callback to %s', callback)

    def _do_stale_devices_callback(self, msg: str) -> None:
        """Call registered callback functions."""
        for callback in self._stale_devices_callbacks:
            _LOGGER.debug('Stale Devices callback %s', callback)
            self._event_loop.call_soon(callback, msg)

    def add_connection_callback(
            self, callback: Callable[[bool], None]) -> None:
        """Register a callback for connection changes.

        Called with True when live updates start (after the session list
        has been reloaded, so device states are current) and with False
        when the connection is lost or stopped.
        """
        self._connection_callbacks.append(callback)
        _LOGGER.debug('Added connection callback to %s', callback)

    def remove_connection_callback(
            self, callback: Callable[[bool], None]) -> None:
        """Remove a registered connection callback."""
        if callback in self._connection_callbacks:
            self._connection_callbacks.remove(callback)

    def add_event_callback(
            self, callback: Callable[[str, Any], None]) -> None:
        """Register a callback for server messages other than session updates.

        Called with the message type and its data, e.g.
        ('RestartRequired', ''). Which messages arrive depends on the server
        and how pyEmby signs in: with an API key, Emby 4.11 sends neither
        user-specific messages such as LibraryChanged or UserDataChanged
        nor a ServerRestarting notice before a restart.
        """
        self._event_callbacks.append(callback)
        _LOGGER.debug('Added event callback to %s', callback)

    def remove_event_callback(
            self, callback: Callable[[str, Any], None]) -> None:
        """Remove a registered event callback."""
        if callback in self._event_callbacks:
            self._event_callbacks.remove(callback)

    def _do_event_callback(self, message_type: str, data: Any) -> None:
        for callback in self._event_callbacks:
            self._event_loop.call_soon(callback, message_type, data)

    def _set_connected(self, connected: bool) -> None:
        """Record the connection state and notify callbacks on a change."""
        if connected == self._connected:
            return
        self._connected = connected
        if connected:
            _LOGGER.info('Receiving live updates from Emby server at %s.',
                         self.construct_url(API_URL))
        else:
            _LOGGER.info('No longer receiving updates from Emby server '
                         'at %s.', self.construct_url(API_URL))
        for callback in self._connection_callbacks:
            self._event_loop.call_soon(callback, connected)

    def add_update_callback(
            self, callback: Callable[[str], None], device: str) -> None:
        """Register as callback for when a matching device changes."""
        self._update_callbacks.append((callback, device))
        _LOGGER.debug('Added update callback to %s on %s', callback, device)

    def remove_update_callback(
            self, callback: Callable[[str], None], device: str) -> None:
        """ Remove a registered update callback. """
        if (callback, device) in self._update_callbacks:
            self._update_callbacks.remove((callback, device))
            _LOGGER.debug('Removed update callback %s for %s',
                          callback, device)

    def _do_update_callback(self, msg: str) -> None:
        """Call registered callback functions."""
        for callback, device in self._update_callbacks:
            if device == msg:
                _LOGGER.debug('Update callback %s for device %s by %s',
                              callback, device, msg)
                self._event_loop.call_soon(callback, msg)

    def start(self) -> None:
        """Public method for initiating connectivity with the emby server."""
        self._shutdown = False
        self._use_running_loop()
        self._register_task = self._event_loop.create_task(
            self._register_loop())

        if self._own_loop:
            _LOGGER.info("Starting up our own event loop.")
            self._event_loop.run_forever()
            self._event_loop.close()
            _LOGGER.info("Connection shut down.")

    async def stop(self) -> None:
        """Async method for stopping connectivity with the emby server."""
        self._shutdown = True

        current = asyncio.current_task()
        tasks = [task for task in (self._register_task, self._socket_task)
                 if task is not None and task is not current
                 and not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._register_task = None
        self._socket_task = None

        if self.wsck:
            _LOGGER.info('Closing Emby server websocket.')
            await self.wsck.close()
            self.wsck = None
        self._set_connected(False)

        if self._own_session and self._api_session is not None:
            await self._api_session.close()
            self._api_session = None

        if self._own_loop:
            _LOGGER.info("Shutting down Emby server loop...")
            self._event_loop.call_soon_threadsafe(self._event_loop.stop)

    def construct_url(self, style: str) -> str | None:
        """ Return http/https or ws/wss url. """
        if style is API_URL:
            scheme = 'https' if self._ssl else 'http'
        elif style is SOCKET_URL:
            scheme = 'wss' if self._ssl else 'ws'
        else:
            return None
        return '{}://{}:{}'.format(scheme, _url_host(self._host), self._port)

    async def _register_loop(self) -> None:
        """Register with the server, retrying until it succeeds.

        The server may be unreachable when we start (powered off, still
        booting, network down). Keep retrying with backoff instead of
        giving up, so a later-started server is picked up automatically.
        """
        fail_count = 0
        while not self._shutdown:
            if await self.register(log_errors=fail_count == 0):
                if fail_count:
                    _LOGGER.info('Emby server reachable again after %s '
                                 'failed attempt(s).', fail_count)
                return
            fail_count += 1
            delay = self._reconnect_delay(fail_count)
            if fail_count == 1:
                _LOGGER.warning('Unable to register with Emby server at %s, '
                                'will keep retrying (next in %ss).',
                                self.construct_url(API_URL), delay)
            else:
                _LOGGER.debug('Emby registration attempt %s failed, '
                              'retrying in %ss.', fail_count, delay)
            await asyncio.sleep(delay)

    async def register(self, log_errors: bool = True) -> bool:
        """Register library device id and get initial device list.

        Returns True on success, False if the server could not be reached.
        """
        self._use_running_loop()
        url = '{}/Sessions'.format(self.construct_url(API_URL))
        log = _LOGGER.error if log_errors else _LOGGER.debug

        try:
            reg = await self._get_json(url)
        except EmbyAuthError as err:
            log('%s; check the API key.', err)
            reg = None
        except EmbyError as err:
            log('Error fetching Emby data: %s', err)
            reg = None

        if reg is None:
            self._registered = False
            _LOGGER.debug('Unable to register emby client.')
            return False
        else:
            self._registered = True
            _LOGGER.info('Emby client registered!, Id: %s', self.unique_id)
            self._sessions = clean_none_dict_values(reg)

            # Build initial device list.
            self.update_device_list(self._sessions)

            self._socket_task = self._event_loop.create_task(
                self.socket_connection())
            return True

    async def api_post(
            self, url: str, params: dict[str, Any]) -> str | None:
        """Make api post request.

        Returns the response text, or None on any failure (logged). Use
        the EmbyDevice playback commands, which raise EmbyError, when the
        cause of a failure matters.
        """
        try:
            return await self._post(url, params)
        except EmbyError as err:
            _LOGGER.error('Error posting Emby data: %s', err)
            return None

    async def _post(
            self, url: str, params: dict[str, Any] | None = None,
            json_body: dict[str, Any] | None = None) -> str:
        """POST to url and return the response text.

        json_body, if given, is sent as the JSON request body.

        Raises EmbyAuthError if the API key is rejected, EmbyConnectionError
        if the server can't be reached or answers with a 5xx error, and
        EmbyError with the server's message if it refuses the request
        (e.g. HTTP 404 when the session has ended).
        """
        try:
            response = await _wait_with_timeout(
                self._get_session().post(
                    url, params=params or {}, json=json_body,
                    headers=self._headers, ssl=False),
                DEFAULT_TIMEOUT)
        except asyncio.TimeoutError as err:
            raise EmbyConnectionError(
                'Timed out connecting to Emby server at {}'.format(
                    self.construct_url(API_URL))) from err
        except (aiohttp.ClientError, OSError) as err:
            raise EmbyConnectionError(
                'Unable to connect to Emby server at {}: {}'.format(
                    self.construct_url(API_URL), err)) from err

        try:
            try:
                text = await _wait_with_timeout(
                    response.text(), DEFAULT_TIMEOUT)
            except (asyncio.TimeoutError, aiohttp.ClientError,
                    ValueError) as err:
                if 200 <= response.status < 300:
                    raise EmbyConnectionError(
                        'Invalid response from Emby server: {}'.format(
                            err)) from err
                text = ''
        finally:
            response.release()

        if 200 <= response.status < 300:
            return text
        message = 'HTTP {}'.format(response.status)
        if text.strip():
            message = '{}: {:.200}'.format(message, text.strip())
        if response.status in (401, 403):
            raise EmbyAuthError(
                'Emby server rejected the API key ({})'.format(message))
        if response.status >= 500:
            raise EmbyConnectionError(
                'Emby server error ({})'.format(message))
        raise EmbyError('Emby server refused the request ({})'.format(message))

    async def api_request(self, url: str, params: dict[str, Any],
                          log_errors: bool = True) -> Any:
        """Make api fetch request.

        Returns the decoded JSON, or None on any failure. Failures are
        logged at error level, or at debug level when log_errors is False
        (used for repeated registration retries). Use get_server_info() or
        the EmbyError exceptions when the cause of a failure matters.
        """
        log = _LOGGER.error if log_errors else _LOGGER.debug
        try:
            return await self._get_json(url, params)
        except EmbyError as err:
            log('Error fetching Emby data: %s', err)
            return None

    async def _get_json(
            self, url: str, params: dict[str, Any] | None = None) -> Any:
        """GET url and return the decoded JSON body.

        Raises EmbyAuthError if the API key is rejected, EmbyConnectionError
        if the server can't be reached or doesn't answer with JSON, and
        EmbyError if the server reports an error in its response.
        """
        try:
            response = await _wait_with_timeout(
                self._get_session().get(
                    url, params=params or {}, headers=self._headers,
                    ssl=False),
                DEFAULT_TIMEOUT)
        except asyncio.TimeoutError as err:
            raise EmbyConnectionError(
                'Timed out connecting to Emby server at {}'.format(
                    self.construct_url(API_URL))) from err
        except (aiohttp.ClientError, OSError) as err:
            raise EmbyConnectionError(
                'Unable to connect to Emby server at {}: {}'.format(
                    self.construct_url(API_URL), err)) from err

        try:
            if response.status in (401, 403):
                raise EmbyAuthError(
                    'Emby server rejected the API key (HTTP {})'.format(
                        response.status))
            if response.status == 404:
                raise _NotFoundError('Emby server returned HTTP 404')
            if response.status != 200:
                raise EmbyConnectionError(
                    'Emby server returned HTTP {}'.format(response.status))
            try:
                data = await _wait_with_timeout(
                    response.json(), DEFAULT_TIMEOUT)
            except asyncio.TimeoutError as err:
                raise EmbyConnectionError(
                    'Timed out reading response from Emby server') from err
            except (aiohttp.ClientError, ValueError) as err:
                raise EmbyConnectionError(
                    'Invalid response from Emby server: {}'.format(
                        err)) from err
        finally:
            response.release()

        if isinstance(data, dict) and 'error' in data:
            error = data['error']
            if isinstance(error, dict):
                error = '{}: {}'.format(error.get('code'),
                                        error.get('message'))
            raise EmbyError('Emby server reported an error: {}'.format(error))
        return data

    async def get_server_info(self) -> dict[str, Any]:
        """Return the server's /System/Info as a dict.

        The dict includes 'Id' (stable server ID, suitable as a unique
        ID), 'ServerName' and 'Version'. The endpoint requires a valid API
        key, so this also checks the key; it can be called before start().

        Raises EmbyAuthError if the API key is rejected, and
        EmbyConnectionError if the server can't be reached or doesn't look
        like an Emby server.
        """
        url = '{}/System/Info'.format(self.construct_url(API_URL))
        info = await self._get_json(url)
        if not isinstance(info, dict) or not info.get('Id'):
            raise EmbyConnectionError(
                'Unexpected response from {}; is this an Emby '
                'server?'.format(url))
        return info

    async def get_users(self) -> list[EmbyUser]:
        """Return all user accounts on the server, sorted by name.

        Hidden and disabled users are included; check is_hidden and
        is_disabled to leave them out. Like get_server_info(), this can be
        called before start().

        Raises EmbyAuthError if the API key is rejected, and
        EmbyConnectionError if the server can't be reached.
        """
        base = self.construct_url(API_URL)
        url = '{}/Users/Query'.format(base)
        try:
            data = await self._get_json(url)
        except _NotFoundError:
            # Servers older than Emby 4.8 only have the plain list.
            url = '{}/Users'.format(base)
            data = await self._get_json(url)
        if isinstance(data, dict):
            data = data.get('Items')
        if not isinstance(data, list):
            raise EmbyConnectionError(
                'Unexpected response from {}'.format(url))
        users = [EmbyUser(user) for user in data
                 if isinstance(user, dict) and user.get('Id')]
        return sorted(users, key=lambda user: user.name.casefold())

    async def get_user(self, user_id: str) -> EmbyUser:
        """Return the user account with the given ID.

        Raises EmbyError if the server has no such user, EmbyAuthError if
        the API key is rejected, and EmbyConnectionError if the server
        can't be reached.
        """
        url = '{}/Users/{}'.format(
            self.construct_url(API_URL), quote(str(user_id), safe=''))
        try:
            data = await self._get_json(url)
        except _NotFoundError as err:
            raise EmbyError(
                'Emby server has no user with ID {}'.format(user_id)) from err
        if not isinstance(data, dict) or not data.get('Id'):
            raise EmbyConnectionError(
                'Unexpected response from {}'.format(url))
        return EmbyUser(data)

    async def socket_connection(self) -> None:
        """ Open websocket connection. """
        if not self._registered:
            _LOGGER.error('Client not registered, cannot start socket.')
            return

        url = '{}?DeviceID={}'.format(
            self.construct_url(SOCKET_URL), self._api_id)

        fail_count = 0
        down_since: float | None = None
        while True:
            _LOGGER.debug('Attempting Socket Connection.')
            try:
                wsck = self.wsck = await _wait_with_timeout(
                    self._get_session().ws_connect(
                        url, heartbeat=300, headers=self._headers, ssl=False),
                    DEFAULT_TIMEOUT)

                # Enable sever session updates:
                try:
                    await wsck.send_str(
                        '{"MessageType":"SessionsStart", "Data": "0,1500"}')
                except Exception as err:
                    # Catch all for now
                    _LOGGER.error('Failure setting session updates: %s', err)
                    raise ValueError('Session updates error.')

                _LOGGER.debug('Socket Connected!')
                fail_count = 0
                down_since = None

                # Emby only pushes session updates when something changes,
                # so after a (re)connect nothing would arrive to correct
                # states that went stale while we were disconnected. Reload
                # the full list now that updates are subscribed: any change
                # after this point arrives as a message processed below.
                await self._refresh_sessions()
                self._set_connected(True)

                while True:
                    msg = await wsck.receive()
                    if msg.type == aiohttp.WSMsgType.text:
                        # A single bad message must never take down the
                        # connection; log it and keep listening.
                        try:
                            self.process_msg(msg.data)
                        except Exception:  # pylint: disable=broad-except
                            _LOGGER.exception(
                                'Error processing Emby message: %.500s',
                                msg.data)

                    elif msg.type == aiohttp.WSMsgType.closed:
                        raise ValueError('Websocket was closed.')
                    elif msg.type == aiohttp.WSMsgType.error:
                        _LOGGER.debug(
                            'Websocket encountered an error: %s', msg)
                        raise ValueError('Websocket error.')

            except Exception as err:  # pylint: disable=broad-except
                # Any failure reconnects; an unexpected exception type must
                # not end this task and leave devices frozen. Cancellation
                # (stop()) is a BaseException and is not caught here.
                self._set_connected(False)
                if not self._shutdown:
                    now = self._event_loop.time()
                    if down_since is None:
                        down_since = now
                    if now - down_since >= FAST_RECONNECT_WINDOW:
                        fail_count += 1
                    delay = self._next_reconnect_delay(
                        now - down_since, fail_count)
                    _LOGGER.debug('Websocket unintentionally closed.'
                                  ' Trying reconnect in %ss. Error: %s',
                                  delay, err)
                    await asyncio.sleep(delay)
                    continue
                else:
                    break

    async def _refresh_sessions(self) -> None:
        """Reload all sessions over HTTP and update the device list.

        A failure is logged and ignored: the websocket stays up and the
        next session change still arrives as a message.
        """
        url = '{}/Sessions'.format(self.construct_url(API_URL))
        sessions = await self.api_request(url, {})
        if sessions is None:
            _LOGGER.debug('Could not reload sessions after connecting; '
                          'waiting for the next update instead.')
            return
        try:
            self._sessions = clean_none_dict_values(sessions)
            self.update_device_list(self._sessions)
        except Exception:  # pylint: disable=broad-except
            _LOGGER.exception('Error processing reloaded Emby sessions')

    def _next_reconnect_delay(
            self, down_for: float, fail_count: int) -> float:
        """Seconds to wait before the next reconnect attempt.

        down_for is how long the connection has been down. For the first
        FAST_RECONNECT_WINDOW seconds pyEmby retries every
        FAST_RECONNECT_DELAY seconds, so it is back within seconds of a
        server restart (Emby sends no notice before restarting). After
        that it backs off, counting fail_count failures since the window.
        """
        if down_for < FAST_RECONNECT_WINDOW:
            return min(self._reconnect_delay(1), FAST_RECONNECT_DELAY)
        return self._reconnect_delay(fail_count)

    @staticmethod
    def _reconnect_delay(fail_count: int) -> int:
        """Seconds to wait before reconnect attempt number fail_count."""
        return min(5 + 5 * fail_count, RECONNECT_MAX_DELAY)

    def process_msg(self, msg: str) -> None:
        """Process messages from the event stream."""
        jmsg = json.loads(msg)
        msgtype = jmsg.get('MessageType', 'unknown')
        msgdata = jmsg.get('Data', None)

        _LOGGER.debug('New websocket message recieved of type: %s', msgtype)
        if msgtype == 'Sessions':
            self._sessions = clean_none_dict_values(msgdata)
            # Check for new devices and update as needed.
            self.update_device_list(self._sessions)
            return
        self._do_event_callback(msgtype, msgdata)

    def _is_pyemby_session(self, session: Session) -> bool:
        """Return True if a session belongs to pyEmby rather than a player.

        Matches this instance's own session and any session whose client
        name starts with "pyEmby" (other or earlier pyEmby instances).

        Device names are deliberately not used: Emby files requests from
        clients that don't identify themselves under one shared fallback
        device whose name is whatever was last set on it, so unrelated
        apps can end up reporting pyEmby's device name. pyEmby versions
        before the X-Emby-Token header change report the API key's name as
        their client and can't be recognized; their sessions age out once
        they are upgraded.
        """
        if str(session.get('DeviceId')) == str(self._api_id):
            return True
        client = session.get('Client') or ''
        return client.lower().startswith(PYEMBY_CLIENT.lower())

    def update_device_list(self, sessions: Any) -> None:
        """ Update device list. """
        if not isinstance(sessions, list):
            _LOGGER.error('Error updating Emby devices, unexpected session '
                          'data: %.200r', sessions)
            return

        new_devices: list[EmbyDevice] = []
        active_devices: list[str] = []
        dev_update = False
        for device in sessions:
            try:
                dev_name = '{}.{}'.format(device['DeviceId'], device['Client'])
            except (KeyError, TypeError):
                _LOGGER.debug('Skipping session without DeviceId/Client: '
                              '%.200r', device)
                continue

            try:
                _LOGGER.debug('Session msg on %s of type: %s, themeflag: %s',
                              dev_name, device['NowPlayingItem']['Type'],
                              device['NowPlayingItem']['IsThemeMedia'])
            except KeyError:
                pass

            if self._is_pyemby_session(device):
                # pyEmby's own session, or another pyEmby instance's (e.g.
                # a second Home Assistant). Not a media player.
                continue

            active_devices.append(dev_name)
            if dev_name not in self._devices:
                _LOGGER.debug('New Emby DeviceID: %s. Adding to device list.',
                              dev_name)
                new = EmbyDevice(device, self)
                self._devices[dev_name] = new
                new_devices.append(new)
            else:
                # Before we send in new data check for changes to state
                # to decide if we need to fire the update callback
                if not self._devices[dev_name].is_active:
                    # Device wasn't active on the last update
                    # We need to fire a device callback to let subs now
                    dev_update = True

                do_update = self.update_check(
                    self._devices[dev_name], device)
                self._devices[dev_name].update_data(device)
                self._devices[dev_name].set_active(True)
                if dev_update:
                    self._do_new_devices_callback(0)
                    dev_update = False
                if do_update:
                    self._do_update_callback(dev_name)

        # Need to check for new inactive devices and flag
        for dev_id in self._devices:
            if dev_id not in active_devices:
                # Device no longer active
                if self._devices[dev_id].is_active:
                    self._devices[dev_id].set_active(False)
                    self._do_update_callback(dev_id)
                    self._do_stale_devices_callback(dev_id)

        # Call device callback if new devices were found.
        if new_devices:
            self._do_new_devices_callback(0)

    def update_check(self, existing: EmbyDevice, new: Session) -> bool:
        """ Check device state to see if we need to fire the callback.

        True if either state is 'Playing'
        True on any state transition.
        True if a watched value changed (volume, mute, repeat, shuffle,
        remote control support, supported commands, ...).
        Otherwise False, and always False for theme media.
        """
        old_state = existing.state
        if 'NowPlayingItem' in existing.session_raw:
            try:
                old_theme = existing.session_raw['NowPlayingItem']['IsThemeMedia']
            except KeyError:
                old_theme = False
        else:
            old_theme = False

        if 'NowPlayingItem' in new:
            if new.get('PlayState', {}).get('IsPaused'):
                new_state = STATE_PAUSED
            else:
                new_state = STATE_PLAYING

            try:
                new_theme = new['NowPlayingItem']['IsThemeMedia']
            except KeyError:
                new_theme = False

        else:
            new_state = STATE_IDLE
            new_theme = False

        if old_theme or new_theme:
            return False
        elif old_state == STATE_PLAYING or new_state == STATE_PLAYING:
            return True
        elif old_state != new_state:
            return True
        elif watched_values(existing.session_raw) != watched_values(new):
            return True
        else:
            return False

    def get_latest_items(
            self, user_id: str, limit: int = 3, is_played: str = 'false',
            include_item_types: str = 'episode') -> asyncio.Task[Any] | None:
        """ Get latest items by scheduling the worker method. """
        if not self._registered:
            _LOGGER.debug('Client not registered, cannot get items.')
            return None

        self._use_running_loop()
        return self._event_loop.create_task(self.async_get_latest_items(
            user_id, limit, is_played, include_item_types))

    async def async_get_latest_items(
            self, user_id: str, limit: int = 3, is_played: str = 'false',
            include_item_types: str = 'episode') -> Any:
        """ Return XX most recent movie or episode additions to library"""
        if not self._registered:
            _LOGGER.debug('Client not registered, cannot get items.')
            return

        url = '{0}/Users/{1}/Items/Latest'.format(
            self.construct_url(API_URL), user_id)
        params = {'IncludeItemTypes': include_item_types,
                  'Limit': limit,
                  'IsPlayed': is_played}

        items = await self.api_request(url, params)
        if items is None:
            _LOGGER.debug('Unable to fetch items.')
        else:
            return items

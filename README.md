[![PyPI](https://img.shields.io/pypi/v/pyEmby.svg)](https://pypi.python.org/pypi/pyEmby)
[![Tests](https://github.com/mezz64/pyEmby/actions/workflows/tests.yml/badge.svg)](https://github.com/mezz64/pyEmby/actions/workflows/tests.yml)

# Introduction

pyEmby is an asyncio Python library for the [Emby Media Server](https://emby.media) API. It tracks the server's client sessions in real time and can control playback on them:

* **`EmbyServer`**: connects to the server, loads the current sessions, then subscribes to session updates over a websocket. It keeps a dictionary of `EmbyDevice` objects and calls your callbacks when devices appear, change, or go away. The websocket reconnects automatically if the connection drops.
* **`EmbyDevice`**: one Emby client session (a TV app, web browser, phone, etc.). It exposes what is playing (title, series/season/episode, album/artist, artwork, position, runtime) and the playback state, and can send play, pause, stop, next, previous, and seek commands.
* **`EmbyUser`**: one user account on the server, as returned by `get_users()` and `get_user()`.

pyEmby was written mainly for the [Home Assistant Emby integration](https://www.home-assistant.io/integrations/emby/). The integration's source is a complete usage example.

Code is licensed under the MIT license.

# Requirements

* Python 3.10+
* [aiohttp](https://pypi.org/project/aiohttp/) >= 3.0
* An Emby server and an API key (Emby dashboard → *Advanced* → *API Keys*)

# Installation

```
pip install pyemby
```

# Usage

`EmbyServer` runs on asyncio. Create it inside your application's running event loop and pyEmby uses that loop: `start()` returns immediately and the connection runs in the background. Created outside a running loop, pyEmby runs a loop of its own, and `start()` blocks until `stop()`. The `loop` argument is deprecated and no longer needed.

```python
import asyncio
from pyemby import EmbyServer


async def main():
    emby = EmbyServer('192.168.1.10', 'YOUR_API_KEY', port=8096, ssl=False)

    def devices_changed(_):
        for dev_id, device in emby.devices.items():
            print(dev_id, device.name, device.state, device.media_title)

    def device_stale(dev_id):
        print('Device went away:', dev_id)

    emby.add_new_devices_callback(devices_changed)
    emby.add_stale_devices_callback(device_stale)

    emby.start()          # registers with the server and opens the websocket
    try:
        await asyncio.sleep(3600)
    finally:
        await emby.stop()

asyncio.run(main())
```

Device keys in `emby.devices` have the form `<DeviceId>.<Client>`. Use these keys with `add_update_callback` to watch one device:

```python
emby.add_update_callback(lambda dev_id: print('Updated:', dev_id), 'abc123.Emby Web')
```

Playback commands are coroutines:

```python
device = emby.devices['abc123.Emby Web']
await device.media_pause()
await device.media_seek(90)   # seconds
```

## `EmbyServer`

`EmbyServer(host, api_key, port=8096, ssl=False, loop=None, session=None, device_id=None)`

* `session`: an `aiohttp.ClientSession` to use. pyEmby never closes a session you pass in; without one, it creates its own and closes it in `stop()`.
* `device_id`: a stable ID for pyEmby's own session on the server. It defaults to `uuid.getnode()`, which can change between restarts.

### Callbacks
* `add_new_devices_callback(callback)`: called when new devices are discovered, or when a known device becomes active again.
* `add_stale_devices_callback(callback)`: called with the device key when a device is no longer in the session list.
* `add_update_callback(callback, device_key)` / `remove_update_callback(callback, device_key)`: called with the device key when that device changes: on every update while it plays, and while paused or idle when its state or one of its player, capability or identity properties (see `EmbyDevice` below) changes.
* `add_connection_callback(callback)` / `remove_connection_callback(callback)`: called with `True` when live updates start, and `False` when the connection to the server is lost or stopped. On a reconnect, the session list is reloaded before `True` is reported, so device states are already current. When the connection drops, pyEmby retries every 5 seconds for the first minute, then backs off (10, 15, 20, ... seconds, up to 60), so after a server restart it is back within seconds of the server.
* `add_event_callback(callback)` / `remove_event_callback(callback)`: called with `(message_type, data)` for every server message other than session updates, e.g. `('RestartRequired', '')`. What arrives depends on the server: with an API key, Emby 4.11 sends no `ServerRestarting` notice before a restart, and it only sends user-specific messages such as `LibraryChanged` and `UserDataChanged` to connections signed in as a user.

### Properties
* `devices`: dictionary of `EmbyDevice` objects keyed by `<DeviceId>.<Client>`
* `sessions`: the most recent raw session list from the server
* `connected`: `True` while pyEmby is receiving live updates. While it is `False`, device states are not being updated, so you may want to show devices as unavailable.
* `unique_id`: the client ID pyEmby registers with the server
* `api_key`: the configured API key

### Functions
* `start()`: register with the server and open the websocket. This call blocks if pyEmby owns the event loop.
* `stop()` *(coroutine)*: close the websocket and stop reconnecting
* `get_server_info()` *(coroutine)*: the server's `/System/Info` as a dictionary, including `Id`, `ServerName` and `Version`. It needs a valid API key, so it checks the connection and the key in one call, and it works without calling `start()`. It raises the exceptions below.
* `get_users()` *(coroutine)*: every user account on the server as a list of `EmbyUser`, sorted by name. Hidden and disabled users are included; filter on `is_hidden` and `is_disabled` to leave them out. Like `get_server_info()`, it works without calling `start()`.
* `get_user(user_id)` *(coroutine)*: one `EmbyUser` by ID, e.g. `device.user_id`. If the server has no such user, it raises `EmbyError` (not `EmbyConnectionError`).
* `async_get_latest_items(user_id, limit=3, is_played='false', include_item_types='episode')` *(coroutine)*: the most recently added library items for a user

### Errors

`get_server_info()`, `get_users()`, `get_user()` and the `EmbyDevice` command functions raise these exceptions, all importable from `pyemby`:

* `EmbyAuthError`: the server rejected the API key (HTTP 401 or 403).
* `EmbyConnectionError`: the server couldn't be reached, timed out, returned another HTTP error, or didn't answer like an Emby server. For device commands, only server errors (HTTP 5xx) count here.
* `EmbyError`: the base class of both. A device command the server refuses raises `EmbyError` itself, with the server's reason, e.g. `HTTP 404: Session ... not found.` when the app on the device has closed.

```python
from pyemby import EmbyAuthError, EmbyConnectionError, EmbyServer

emby = EmbyServer('192.168.1.10', 'YOUR_API_KEY')
try:
    info = await emby.get_server_info()
except EmbyAuthError:
    ...  # ask for a new API key
except EmbyConnectionError:
    ...  # retry later
else:
    print(info['ServerName'], info['Id'])
finally:
    await emby.stop()   # closes pyEmby's own HTTP session
```

The background connection started by `start()` never raises. It logs failures and keeps retrying.

## `EmbyDevice`

### Properties
* Identity: `unique_id` (the Emby device ID), `session_id`, `name`, `client` (the app, e.g. `Emby for Android`), `app_version` (the app's version), `username`, `user_id`, `supports_remote_control`
* State: `state` (`Playing`, `Paused`, `Idle`, `Off`), `is_active`, `is_nowplaying`
* Player: `volume_level` (0 to 100), `is_muted`, `repeat_mode` (`RepeatNone`, `RepeatAll`, `RepeatOne`), `shuffle`, `playback_rate`, `can_seek`, `play_method` (`DirectPlay`, `DirectStream`, `Transcode`), `audio_stream_index`, `subtitle_stream_index` (`-1` when subtitles are off). Each is `None` when the client doesn't report it; clients differ in what they report.
* Capabilities: `supported_commands` (the general commands the client accepts, such as `SetVolume`, `Mute` or `DisplayMessage`), `playable_media_types` (e.g. `['Video', 'Audio']`), `device_type`
* Media: `media_id`, `media_type`, `media_title`, `media_series_title`, `media_season`, `media_episode`, `media_album_name`, `media_artist`, `media_album_artist`, `media_image_url`
* Progress (in seconds): `media_position`, `media_runtime`, `media_percent_played`
* `session_raw`: the raw session dictionary from the server

### Functions (coroutines)
Playback:
* `media_play()`, `media_pause()`, `media_play_pause()`, `media_stop()`, `media_next()`, `media_previous()`
* `media_seek(position)`: seek to `position` seconds
* `set_playstate(state, pos=0)`: send any Emby playstate command
* `play_items(item_ids, command='PlayNow', start_position=None)`: play library items by Emby item ID. `command` is `PlayNow`, `PlayNext`, `PlayLast`, `PlayShuffle` or `PlayInstantMix` (constants in `pyemby.constants`); `start_position` is in seconds.

Player settings and messages:
* `set_volume(level)` (0 to 100), `volume_up()`, `volume_down()`
* `set_mute(muted)`, `toggle_mute()`
* `set_repeat_mode(mode)` (`RepeatNone`, `RepeatAll`, `RepeatOne`), `set_shuffle(shuffle)`
* `set_audio_stream_index(index)`, `set_subtitle_stream_index(index)` (`-1` turns subtitles off)
* `send_message(text, header=None, timeout=None)`: show a message on screen; `timeout` is in seconds, and without one the message stays until dismissed
* `send_command(command, arguments=None)`: send any Emby general command, e.g. `send_command('GoHome')`. Argument values are sent as strings.

Clients differ in which of these they accept, and a client may ignore a command it doesn't support. Check `supports_command(name)` before offering a control, e.g. `device.supports_command('SetVolume')`. Its names are those in `supported_commands`: `SetVolume`, `VolumeUp`, `VolumeDown`, `Mute`, `Unmute`, `ToggleMute`, `SetRepeatMode`, `SetShuffle`, `SetAudioStreamIndex`, `SetSubtitleStreamIndex`, `DisplayMessage` (for `send_message`). The playback functions are not listed there; they work whenever `supports_remote_control` is `True`.

All of these raise the exceptions described under *Errors* when the server refuses the command or can't be reached, and `ValueError` for an out-of-range value.

## `EmbyUser`

A snapshot of one user account, taken when it was fetched. Call `get_users()` or `get_user()` again for current values.

* `id`: the user's ID, the same as `EmbyDevice.user_id`
* `name`, `server_id`
* `is_administrator`, `is_hidden` (not shown on the server's login screen), `is_disabled` (not allowed to sign in), `has_password`
* `primary_image_tag`: the tag of the user's profile picture, or `None`
* `last_activity_date`, `last_login_date`: timezone-aware `datetime`s in UTC, or `None`
* `raw`: the raw user dictionary from the server

```python
users = await emby.get_users()
choices = {user.id: user.name for user in users if not user.is_disabled}
```

## Describing devices

To list the server and its clients as devices (for example in Home Assistant's device registry):

| | Server | Each client (`emby.devices[key]`) |
|---|---|---|
| Unique ID | `info['Id']` from `get_server_info()` | the device key, `<DeviceId>.<Client>` |
| Name | `info['ServerName']` | `device.name` |
| Model | `Emby Server` | `device.client` |
| Software version | `info['Version']` | `device.app_version` |

One physical device can run several Emby apps. Each app has its own key, so it appears as a separate client.

# Development

```
python -m venv .venv
.venv/bin/pip install -e .
.venv/bin/python -m unittest discover -s test -v
```

The tests run offline against sample session data. They run on every pull request across all supported Python versions.

pyEmby ships type hints (`py.typed`) and is checked with mypy in strict mode, also on every pull request:

```
.venv/bin/pip install mypy
.venv/bin/mypy
```

## Testing against a real server

Put your server details in a `.env` file at the repo root. The file is gitignored, so it won't be committed:

```
EMBY_HOST=192.168.1.10
EMBY_API_KEY=your-api-key
# EMBY_PORT=8096
# EMBY_SSL=1
```

Load it into your shell with `set -a; source .env; set +a`, then:

```
# Watch devices and print every event live (Ctrl-C to quit)
.venv/bin/python scripts/emby_live.py monitor

# List current sessions and their state
.venv/bin/python scripts/emby_live.py info

# List the server's user accounts
.venv/bin/python scripts/emby_live.py users

# Send a command. The device can be any unique part of its name or key.
.venv/bin/python scripts/emby_live.py control "living room" pause
.venv/bin/python scripts/emby_live.py control "living room" seek 600
.venv/bin/python scripts/emby_live.py control "living room" mute
.venv/bin/python scripts/emby_live.py control "living room" message "Hello from pyEmby"

# Save raw session JSON, e.g. to build test cases from real data
.venv/bin/python scripts/emby_live.py capture captures/sessions.json

# Read-only checks against the server (skipped when EMBY_HOST is unset)
.venv/bin/python -m unittest test.test_live -v
```

Add `-v` to the script for pyEmby debug logging. Captured session files contain user names, device IDs and IP addresses. The `captures/` folder is gitignored; review any capture before sharing it.

## Releasing

Releases go to PyPI automatically through [trusted publishing](https://docs.pypi.org/trusted-publishers/):

1. Bump `__version__` in `pyemby/constants.py`. `setup.py` reads the version from there.
2. Commit and merge to `master`.
3. Tag the commit with the exact version and push the tag:
   ```
   git tag 1.11 -m "1.11 release"
   git push origin 1.11
   ```

The *Publish to PyPI* workflow checks that the tag matches the package version, then builds the sdist and wheel and uploads them.

# Version history

* **1.12**: Ships type hints and a `py.typed` marker, so type checkers such as mypy use pyEmby's annotations. pyEmby passes `mypy --strict`, and CI checks it on every pull request. No behavior changes.
* **1.11**: Requires Python 3.10+. Fixes for event loop handling, reconnects, stale device states after a reconnect, and IPv6 hosts. Adds distinct exceptions (`EmbyError`, `EmbyAuthError`, `EmbyConnectionError`), `get_server_info()`, connection state (`connected` and connection callbacks), and `EmbyDevice.app_version`. The API key is sent in a header, and pyEmby's own sessions are hidden from `devices`. **Behavior changes:** playback commands now raise `EmbyError` when they fail instead of only logging, and the `loop` argument of `EmbyServer` is deprecated.
* **1.0+**: Rewritten on asyncio. Device updates arrive over a websocket, so polling is no longer needed.
* **0.2 and earlier**: A simple, synchronous `requests`-based interface. It is still available from the `0.2` tag and the `original` branch.

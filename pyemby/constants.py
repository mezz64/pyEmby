"""
pyemby.constants
~~~~~~~~~~~~~~~~~~~~
Constants list
Copyright (c) 2017-2026 John Mihalic <https://github.com/mezz64>
Licensed under the MIT license.
"""

__version__ = '1.12'

DEFAULT_TIMEOUT = 10

# Websocket reconnect backoff: 10s, 15s, 20s, ... capped at this value.
RECONNECT_MAX_DELAY = 60

# When a working connection drops, retry every FAST_RECONNECT_DELAY seconds
# for the first FAST_RECONNECT_WINDOW seconds (a server restart usually takes
# less), then back off as above.
FAST_RECONNECT_DELAY = 5
FAST_RECONNECT_WINDOW = 60

DEFAULT_HEADERS = {
    'Content-Type': "application/json",
    'Accept': "application/json",
}

# How pyEmby identifies itself to the server (x-emby-authorization header).
PYEMBY_CLIENT = 'pyEmby'
PYEMBY_DEVICE_NAME = 'HomeAssistant'

API_URL = 'api'
SOCKET_URL = 'socket'

STATE_PLAYING = 'Playing'
STATE_PAUSED = 'Paused'
STATE_IDLE = 'Idle'
STATE_OFF = 'Off'

# EmbyDevice.repeat_mode values, accepted by EmbyDevice.set_repeat_mode().
REPEAT_NONE = 'RepeatNone'
REPEAT_ALL = 'RepeatAll'
REPEAT_ONE = 'RepeatOne'
REPEAT_MODES = (REPEAT_NONE, REPEAT_ALL, REPEAT_ONE)

# How EmbyDevice.play_items() adds items to the device's queue.
PLAY_NOW = 'PlayNow'
PLAY_NEXT = 'PlayNext'
PLAY_LAST = 'PlayLast'
PLAY_SHUFFLE = 'PlayShuffle'
PLAY_INSTANT_MIX = 'PlayInstantMix'
PLAY_COMMANDS = (PLAY_NOW, PLAY_NEXT, PLAY_LAST, PLAY_SHUFFLE,
                 PLAY_INSTANT_MIX)

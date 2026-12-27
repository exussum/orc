"""Static assertion that every provider backend satisfies its interface.

mypy checks these assignments; the block never runs, so nothing is imported at
runtime. A backend drifting from its Protocol (a renamed or missing method, a
changed signature) fails type-checking here rather than at load time.
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from orc.dal import interfaces
    from orc.dal.audio import pyaudio
    from orc.dal.audio import stub as audio_stub
    from orc.dal.blaster import broadlink
    from orc.dal.blaster import stub as blaster_stub
    from orc.dal.broker import paho
    from orc.dal.broker import stub as broker_stub
    from orc.dal.chromecast import pychromecast
    from orc.dal.chromecast import stub as chromecast_stub
    from orc.dal.findhub import nova
    from orc.dal.findhub import stub as findhub_stub
    from orc.dal.holiday import polygon
    from orc.dal.holiday import stub as holiday_stub
    from orc.dal.hub import hubitat
    from orc.dal.hub import none as hub_none
    from orc.dal.hub import stub as hub_stub
    from orc.dal.push import stub as push_stub
    from orc.dal.push import webpush
    from orc.dal.secrets import bws, keepass
    from orc.dal.secrets import stub as secrets_stub
    from orc.dal.weather import open_meteo
    from orc.dal.weather import stub as weather_stub

    _secrets_real: interfaces.SecretsService = bws
    _secrets_keepass: interfaces.SecretsService = keepass
    _secrets_stub: interfaces.SecretsService = secrets_stub
    _weather_real: interfaces.WeatherService = open_meteo
    _weather_stub: interfaces.WeatherService = weather_stub
    _holiday_real: interfaces.HolidayService = polygon
    _holiday_stub: interfaces.HolidayService = holiday_stub
    _findhub_real: interfaces.FindHubService = nova
    _findhub_stub: interfaces.FindHubService = findhub_stub
    _hub_real: interfaces.HubService = hubitat
    _hub_none: interfaces.HubService = hub_none
    _hub_stub: interfaces.HubService = hub_stub
    _broker_real: interfaces.BrokerService = paho
    _broker_stub: interfaces.BrokerService = broker_stub
    _chromecast_real: interfaces.ChromecastService = pychromecast
    _chromecast_stub: interfaces.ChromecastService = chromecast_stub
    _blaster_real: interfaces.BlasterService = broadlink
    _blaster_stub: interfaces.BlasterService = blaster_stub
    _audio_real: interfaces.AudioService = pyaudio
    _audio_stub: interfaces.AudioService = audio_stub
    _push_real: interfaces.PushService = webpush
    _push_stub: interfaces.PushService = push_stub

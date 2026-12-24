# Seeding a snapshot at boot

Stubs: nothing on, so a real capture reads `💡 0 · 🔊 0`. For a populated snapshot on the system page or log, run `orc-dev` through a scratchpad launcher that patches the capture functions after startup. Each `<NAME>` is a device from the config you run with (`api.config.devices`); never write device names here:

```python
from datetime import timedelta
from unittest.mock import patch
from orc_engine import model as em
from orc import api
from orc import model as m
from orc.interfaces import runner
from orc.log import ActiveTrigger

orig = runner._start_services

def patched(ctx, boot):
    orig(ctx, boot)
    lights, cast = api.config.devices.Light, m.Devices(api.config.devices.Chromecast.<NAME>)
    on = (em.Command(m.Devices(lights.<NAME>), m.ON), em.Command(m.Devices(lights.<NAME>), 60))
    sound = (em.Command(cast, 40), em.Command(cast, m.RESUME))
    ActiveTrigger.set(m.Button("demo", log_source=m.LogSource.MANUAL))
    ctx.log.write("Snapshot demo")
    with patch.object(api, "capture_lights", return_value=on), patch.object(api, "capture_sounds", return_value=sound):
        api.override_scene(api.ORC_SYSTEM_SNAPSHOT, (), api.local_now() + timedelta(hours=1), "demo")

runner._start_services = patched
runner.flask()
```

Start: `ORC_CONFIG_DIR=$S/cfg uv run python <launcher>`. System page: Internals → Status (both accordions start collapsed); log: `/log/`.

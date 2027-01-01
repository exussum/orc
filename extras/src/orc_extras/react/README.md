# `react` plugin

Event-driven rules: when a Hubitat device reports a change, a `react` rule
can set other devices, after an optional delay and under an optional
condition. Rules live in `$ORC_CONFIG_DIR/plugins/orc_extras/react.ccfg` and
load once at startup.

## Quick start

1. Add `plugin React orc_extras.react --section system` to `config.ccfg`.
2. Create `plugins/orc_extras/react.ccfg` with one rule per line (see below).
3. Restart orc. The System page's **React** button lists every rule name
   with a switch that puts it to sleep for its `--pause`.

## Grammar

```
react <name> <devices> turns <to> [if <condition>...] set [<target>] <action> [--delay=<seconds>] [--pause=<minutes>] [--cooldown=<seconds>]
react <name> <devices> if <condition>...            set [<target>] <action> [--delay=<seconds>] [--pause=<minutes>] [--cooldown=<seconds>]
```

A `let <NAME> <value>` line names a device set or a condition once; the lines
below it can then use it as `${NAME}`, other `let` lines included. A name can't
be defined twice or be an environment variable such as `HOME`.

| Part         | Meaning                                                                                                                                                                                                                  |
| ------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `<name>`     | Groups rules for the System page's sleep switch; quote names with spaces.                                                                                                                                                |
| `<devices>`  | The devices to watch — one, a type, or a set: `Light.desk`, `Light`, `'{Light.a, Light.b}'`, `AC.living`. Each device becomes its own rule.                                                                              |
| `turns <to>` | Fire when the device's attribute becomes `<to>`: `on`/`off` (switch), `open`/`closed` (contact), `active`/`inactive` (motion). An AC takes `on`, `off` or `ac:mode[:fan[:temp]]`.                                        |
| `if …`       | A condition that must hold when the rule is evaluated, written as one quoted expression (vocabulary below). Without `turns`, it is the trigger.                                                                          |
| `<target>`   | The devices to set; defaults to the watched device, or to the AC for an AC action.                                                                                                                                       |
| `<action>`   | `on`, `off`, a brightness, a Chromecast state (`pause`), a colour `hue:<hue>:<saturation>` or `ct:<kelvin>`, or an AC command `ac:mode[:fan[:temp]]` such as `ac:cool:low:72`; an unsaid part keeps what the device has. |
| `--delay`    | Seconds to wait before setting. A `turns` rule drops a pending command if the attribute changes again first.                                                                                                             |
| `--pause`    | Minutes the System page's sleep switch silences the rule (default 10).                                                                                                                                                   |
| `--cooldown` | Seconds before the rule may run again for the same device (at least 1; without it, there is no wait). Stops two rules that undo each other from looping.                                                                 |

`CrossedUp` and `CrossedDown` are edges like `Entered`, but a wobble inside the
dead band between `low` and `high` cannot fire them twice: each re-arms only
after the measurement has been past the other threshold, so `CrossedUp(m, 55, 52)`
and `CrossedDown(m, 55, 52)` switch something on at 55 and off below 52 and never
chatter in between. A reading never seen on the arming side fires nothing, so a
restart inside the dead band acts on the next real crossing. A crossing a rule's
cooldown holds back is dropped, not retried. The thresholds can
come in either order, but they must differ.

A rule without `turns` is evaluated on every report from its device and the
`if` decides; write a measurement condition as `Entered(...)` so it fires once
when the value crosses into the range rather than on every reading.

## The `if` expression

The expression is Python, evaluated at startup over this vocabulary and
nothing else (no builtins). Quote it once on the config line; state words
inside it are strings, so use the other quote: `if 'Eq(switch, "on")'`.

| Expression                      | Holds when                                                                                     |
| ------------------------------- | ---------------------------------------------------------------------------------------------- |
| `And(a, b, …)` / `Or(a, b, …)`  | All / any of the conditions hold.                                                              |
| `Not(a)`                        | The condition does not hold.                                                                   |
| `Eq(<subject>, "<state>")`      | The subject reads that value.                                                                  |
| `Has(<subject>)`                | The subject reads anything but `None`.                                                         |
| `Became(<attribute>, "<to>")`   | The attribute just changed to that state (what `turns` uses).                                  |
| `Range(<measure>, low, high)`   | `low <= measurement < high` (level: holds on every reading in range).                          |
| `Entered(<measure>, low, high)` | The measurement just crossed into `low <= x < high` (edge: holds on that reading only).        |
| `CrossedUp(<measure>, high, low)`   | The measurement just reached `high` after being below `low` (edge with hysteresis).      |
| `CrossedDown(<measure>, high, low)` | The measurement just fell below `low` after being at or above `high` (edge with hysteresis). |
| `AcIs(AC.<member>, "<state>")`  | The AC is in that state: `on`, `off`, or `ac:mode[:fan[:temp]]`; an unsaid part matches anything. |
| `Playing(Chromecast.<member>)`  | That Chromecast is playing.                                                                    |
| `Present("alice", "bob")`       | Any of the named people is home.                                                               |
| `Anyone()` / `Nobody()`         | Someone / no one is home.                                                                      |
| `During("22:00", "10:00")`      | The time is in `start <= now < stop`; a window may cross midnight.                             |

Names resolve in two layers:

- A bare name is an attribute of the rule's own device: `switch`,
  `temperature`, `humidity`.
- A dotted name is absolute: `Light.desk.switch` is that light's attribute;
  `Chromecast.tv` and `AC.living` are the whole device.
- `dewpoint(self, "temperature", "humidity")` is the dew point (°F) computed
  from those two attributes, averaged over the devices given; `self` is the
  rule's own device, and `Sensor.LIVING_ROOM` or a bare `Sensor` work too.
- `Outside.temperature` is the outside temperature (°F) from the weather
  provider, fetched at most once an hour; use it with `Range`, since the
  weather doesn't report changes.

## Examples

```
react 'Lights off' Light turns on set off --delay=900 --pause=30
react 'Cool'       Sensor.LIVING_ROOM if 'Entered(temperature, 68, 75)' set AC ac:cool:low:72
react 'Dry'        Sensor.LIVING_ROOM if 'And(Present("alice","bob"), Entered(dewpoint(self, "temperature", "humidity"), 50, 60))' set AC ac:fan_only:low:70
react 'Dry off'    Sensor.LIVING_ROOM if 'And(AcIs(AC.LIVING_ROOM, "on"), Entered(dewpoint(self, "temperature", "humidity"), 0, 56))' set AC off
react Arrive Sensor.ENTRANCE_SENSOR turns active set Light      on
react Arrive Sensor.ENTRANCE_SENSOR turns active set Chromecast pause
react 'Hall light' Sensor.ENTRANCE_SENSOR turns active if 'During("22:00", "10:00")' set Light.HALL 1
```

A long expression can continue on indented lines:

```
react 'Cool the house when it gets warm'
      '{Sensor.OFFICE, Sensor.BEDROOM}'
      if 'And(
             Anyone(),
             Eq(Sensor.PATIO_DOOR.contact, "closed"),
             Entered(dewpoint(self, "temperature", "humidity"), 60, 100)
          )'
      set AC ac:cool:low:77
      --pause=180
```

## Behaviour

- Each fired rule logs ``Running `<name>` `` under the `react` source, as
  routines do; a delayed rule logs when it runs.
- A rule won't fire twice within 10 seconds for the same device.
- Two rules firing on one report are merged into a single dispatch; if they
  disagree about a device, the log says so.

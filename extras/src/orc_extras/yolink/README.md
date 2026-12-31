# `yolink` plugin

YoLink leak sensors as `Leak` devices. A wet sensor is an emergency: the
message is spoken and broadcast at `EMERGENCY` severity at any hour and
pushed to every phone. Drying out again and losing the YoLink cloud are
`ATTENTION` alerts.

## Quick start

1. In the YoLink app, create a User Access Credential and store its id and
   secret in the secrets provider as `YOLINK_ID` and `YOLINK_SECRET`.
2. Declare each sensor in `config.ccfg` with its YoLink device id as the
   target.
3. Add the plugin line:
   `plugin 'Test Leak Alarm' orc_extras.yolink test_alarm --section device`.
   Low battery warnings come from `plugin Battery orc.plugins.battery`.
4. Restart orc. The state page gains a **YoLink Sensor** section with each
   sensor's state, battery, report interval and last change.

## Devices

```
device define Leak
device add Leak KITCHEN d88b4c0100012345 --name 'Kitchen sink'
device add Leak LAUNDRY d88b4c0100016789 --name 'Washing machine'
device seal Leak
```

The label is the name used in every log line and notification. With no
`Leak` devices the plugin logs that it is skipping and does nothing.

## Behaviour

- At boot a background thread authenticates against the YoLink cloud,
  fetches every sensor's current state, and subscribes to its MQTT feed;
  it re-authenticates before the token expires. If that thread ever dies,
  orc exits so the process manager restarts it. A sensor that is already wet
  raises the alarm at that point.
- Each change is logged once, under the `plugin` source, with the
  sensor's name: water detected or cleared, battery restored, and
  online/offline. The cloud connection dropping or returning is logged once
  for all sensors. A drop counts only after three disconnects within a
  minute, since the client reconnects transient ones itself.
- The report interval only shows on the state page.
- Notifications carry the tag `leak:<name>` for water, `battery:<name>` for
  the battery and `yolink:YoLink` for a lost cloud connection, so a phone
  shows one line for each and the dry line replaces the wet one. The cloud
  connection returning is logged and spoken, not pushed.
- Pressing a sensor's row in **YoLink Sensor** sounds the leak alarm for
  that sensor and announces it cleared five seconds later, unless it really
  is wet: a drill for the alert devices that leaves its state alone.
  `provider orc_extras.yolink cloud orc_extras.yolink.dal.stub`
  leaves the cloud out for a dev server.

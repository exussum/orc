setting cleanup_delay_minutes  12
setting entrance               Sensor.ENTRANCE_SENSOR
setting patio_door             Sensor.PATIO_DOOR
setting active_event           active
setting inactive_event         inactive
setting snapshot               50
setting listener               zach

message log_present   'Trigger sensor off: skip (people present)'
message log_door_open 'Trigger sensor off: skip (patio door open)'
message log_absent    'Trigger sensor off: skip (zach home)'
message log_shutdown  'Trigger sensor off: applying OFF'
message log_nobody    'Entrance motion with nobody tracked before or after'

rules inside   AD_HOC_ENTRANCE_OFF
rules present  AD_HOC_SILENCE
rules absent   AD_HOC_RESUME
rules shutdown AD_HOC_RESET

timed Day          10:00 16:30 AD_HOC_ENTRANCE_DAY
timed Evening      16:30 22:00 AD_HOC_ENTRANCE_EVENING
timed Night        22:00 00:30 AD_HOC_ENTRANCE_NIGHT
timed 'Over Night' 00:30 06:00 AD_HOC_ENTRANCE_OVER_NIGHT
timed Morning      06:00 10:00 AD_HOC_ENTRANCE_MORNING

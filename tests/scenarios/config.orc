version 3

setting base_url         http://orc.internal.example
setting lan_domain       orc.internal.example
setting jobs_db          /tmp/scenario-jobs.sqlite
setting lat              40.7143
setting long             -74.0060
setting broadlink_codes  /etc/orc/broadlink_codes.json
setting mqtt_host        hubitat.example
setting warning_device   Chromecast.LIVING_ROOM
setting attention_device USB.TEST
setting emergency_device USB.TEST
setting emergency_routine ROUTINE_EMERGENCY

provider secrets    orc.dal.secrets.stub
provider weather    orc.dal.weather.stub
provider holiday    orc.dal.holiday.stub
provider chromecast orc.dal.chromecast.stub
provider blaster    orc.dal.blaster.stub
provider hubitat    orc.dal.hubitat.stub
provider broker     orc.dal.broker.stub
provider audio      orc.dal.audio.stub
provider push       orc.dal.push.stub
provider findhub    orc.dal.findhub.stub

device define Light
device add Light BEDROOM_LAMP 'bedroom lamp'  --room Bedroom
device add Light LIVING_ROOM  'living room desk'
device seal Light

device define USB
device add USB TEST 'NO_AUDIO_DEVICE_IN_TESTS'
device seal USB

device only Chromecast LIVING_ROOM 'Living room mini' --room Living
device only Button     LIVING_ROOM_REMOTE scene       --room Living
device only AC LIVING_ROOM_AC 'Living room AC'
device only LGTV
device only WebOS
device only Leak

device define Sensor
device add Sensor ENTRANCE_SENSOR 'entrance motion'
device add Sensor PATIO_DOOR      'patio door'
device add Sensor FRONT_DOOR      'front door'
device seal Sensor

routine define ROUTINE_RESET      Reset
routine append ROUTINE_RESET      Light off --trigger-person SYSTEM
routine define ROUTINE_DEFAULT    Welcome
routine append ROUTINE_DEFAULT    Light on  --trigger-person SYSTEM
routine define ROUTINE_EMERGENCY  Emergency
routine append ROUTINE_EMERGENCY  USB.TEST 100
routine define ROUTINE_NIGHT      Night
routine append ROUTINE_NIGHT      Light off --trigger-person zach

theme 'work day' ROUTINE_RESET 1:00
theme 'work day' ROUTINE_NIGHT 2:00

person zach zach.example aa:bb:cc:dd:ee:01
tag    zach 'Zach'
person Rex  rex.example  aa:bb:cc:dd:ee:03
person Alice alice.example aa:bb:cc:dd:ee:02
tag    Rex 'Rex Tag'

ad_hoc define AD_HOC_SILENCE           Silence           --section scene --no-reset Chromecast stop
ad_hoc define AD_HOC_ENTRANCE_OFF      'Entrance Off'    --section scene --no-reset Light off
ad_hoc define AD_HOC_ENTRANCE_DAY      'Entrance Day'    --section scene --no-reset Light on
ad_hoc define AD_HOC_ENTRANCE_EVENING  'Entrance Evening' --section scene --no-reset Light on
ad_hoc define AD_HOC_ENTRANCE_NIGHT    'Entrance Night'  --section scene --no-reset Chromecast stop
ad_hoc define AD_HOC_ENTRANCE_OVER_NIGHT 'Entrance Over Night' --section scene --no-reset Chromecast stop
ad_hoc define AD_HOC_ENTRANCE_MORNING  'Entrance Morning' --section scene --no-reset Light on
ad_hoc define AD_HOC_RESUME            Resume            --section scene --no-reset Light on
ad_hoc define AD_HOC_RESET             Reset             --section scene --no-reset Light off
ad_hoc define AD_HOC_BEDROOM_ON        'Bedroom On'      --section scene
ad_hoc append .                       Light.BEDROOM_LAMP on

remote Button.LIVING_ROOM_REMOTE 1 pushed AD_HOC_RESUME

plugin 'Entrance Sensor' orc_extras.entrance_sensor
plugin React             orc_extras.react --section system
plugin Battery           orc.plugins.battery
plugin Buttons           orc.plugins.buttons
# validate() requires both themes; the day off theme is never reached by these scenarios.
theme 'day off'  ROUTINE_RESET 23:00

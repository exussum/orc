react 'Lamp on at arrival' Sensor.ENTRANCE_SENSOR turns active set Light.BEDROOM_LAMP on
react 'Lamp off after desk' Light.LIVING_ROOM turns on set off --delay=600
react 'Living room on at arrival' Sensor.ENTRANCE_SENSOR turns active set Light.LIVING_ROOM on
react 'AC cool on arrival' Sensor.ENTRANCE_SENSOR turns active set AC.LIVING_ROOM_AC ac:cool:low:75
react 'AC off on clear' Sensor.ENTRANCE_SENSOR turns inactive set AC.LIVING_ROOM_AC off

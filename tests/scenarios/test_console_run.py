from orc_extras.sim.simulator import Log, Set


def test_scene_turns_off_lights_it_doesnt_use(house):
    house.press_routine("AD_HOC_BEDROOM_ON")

    assert house.events(Log, Set) == [
        Log("12:00", "manual", "Running `Bedroom On`"),
        Set("12:00", "LAMP", "on"),
        Set("12:00", "DEN", "off"),
    ]

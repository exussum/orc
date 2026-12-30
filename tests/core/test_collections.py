import threading

from orc.collections import LockedDict


def test_with_block_keeps_other_threads_out():
    states = LockedDict({"react": 1})
    other = threading.Thread(target=states.__setitem__, args=("react", 10))
    with states:
        other.start()
        other.join(0.05)
        states["react"] += 1
        assert states["react"] == 2
    other.join()
    assert states["react"] == 10

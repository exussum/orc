from typing import override

from orc import model as m
from orc.log import ActiveTrigger
from orc_extras.yolink.dal import yosmart


def report(ctx: m.AppContext, status: m.Status) -> None:
    with ActiveTrigger.scoped():
        yosmart.report(ctx, status.device.id, {status.attribute: status.new})


class YoLink(yosmart.YoLink):
    @override
    def start(self) -> None:
        for leak in self._ctx.config.devices.Leak:
            yosmart.report(self._ctx, leak.value, {"state": "normal", "online": True, "battery": 4})
        self._on_connection(True)

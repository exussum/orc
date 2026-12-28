from pathlib import Path
from typing import Any, NamedTuple

from orc_engine import cast

from orc.kernel.loader import load_plugin_config
from orc.model import AppContext, Lane
from orc_extras.calendar import plugins, web
from orc_extras.calendar.dal import ical
from orc_extras.calendar.dal.interfaces import FeedService
from orc_extras.calendar.plugins import CONFIG, GRAMMAR, SERIALIZERS


class Services(NamedTuple):
    feed: FeedService = ical


def declare(declarations: Any) -> None:
    feeds = load_plugin_config(CONFIG, declarations, GRAMMAR, SERIALIZERS).feed
    declarations.declare(
        services=Services,
        setup=[setup],
        secrets={feed.secret: cast.url for feed in feeds},
        blueprints={"choose": web.calendar_bp},
        scripts=[Path(__file__).parent / "static" / "calendar.js"],
    )


def setup(ctx: AppContext) -> None:
    ctx.scheduler.queue(plugins.QUEUE, lane=Lane.DEVICES)
    plugins.schedule_cron(ctx, load_plugin_config(CONFIG, ctx.config, GRAMMAR, SERIALIZERS).setting.cron)

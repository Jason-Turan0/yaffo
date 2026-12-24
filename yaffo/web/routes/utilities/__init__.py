from flask import Flask

from yaffo.web.routes.utilities.base import init_base_utilities_routes
from yaffo.web.routes.utilities.index_photos import init_index_photos_routes
from yaffo.web.routes.utilities.remove_duplicates import init_remove_duplicates_routes
from yaffo.web.routes.utilities.automations import init_automations_routes
from yaffo.web.routes.utilities.sync_services import init_sync_service_routes
from yaffo.web.routes.utilities.sync_views import init_sync_routes


def init_utilities_routes(app: Flask):
    init_base_utilities_routes(app)
    init_index_photos_routes(app)
    init_remove_duplicates_routes(app)
    init_automations_routes(app)
    init_sync_routes(app)
    init_sync_service_routes(app)

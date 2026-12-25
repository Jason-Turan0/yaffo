from flask import Flask

from yaffo.web.routes.albums import init_albums_routes
from yaffo.web.routes.api import init_api_routes
from yaffo.web.routes.assistant import init_assistant_routes
from yaffo.web.routes.base import init_base_routes
from yaffo.web.routes.faces import init_faces_routes
from yaffo.web.routes.filter_config import init_filter_config_routes
from yaffo.web.routes.home import init_home_routes
from yaffo.web.routes.internal_p2p import init_internal_p2p_routes
from yaffo.web.routes.jobs import init_jobs_routes
from yaffo.web.routes.labels import init_labels_routes
from yaffo.web.routes.locations import init_locations_routes
from yaffo.web.routes.pages import init_pages_routes
from yaffo.web.routes.people import init_people_routes
from yaffo.web.routes.media import init_media_routes
from yaffo.web.routes.utilities import init_utilities_routes
from yaffo.web.routes.settings import init_settings_routes
from yaffo.web.routes.sharing import init_sharing_routes
from yaffo.web.routes.themes_page import init_themes_page_routes


def init_routes(app: Flask):
    init_base_routes(app)
    init_api_routes(app)
    init_home_routes(app)
    init_filter_config_routes(app)
    init_labels_routes(app)
    init_media_routes(app)
    init_people_routes(app)
    init_locations_routes(app)
    init_faces_routes(app)
    init_jobs_routes(app)
    init_utilities_routes(app)
    init_settings_routes(app)
    init_sharing_routes(app)
    init_internal_p2p_routes(app)
    init_themes_page_routes(app)
    init_pages_routes(app)
    init_albums_routes(app)
    init_assistant_routes(app)

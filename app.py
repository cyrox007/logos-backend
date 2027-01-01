import os
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware

from settings import config

def create_app() -> FastAPI:
    from handlers.main import routers as main_router
    from handlers.authorisation import routers as auth_router
    """from views.profile import router as profile_router
    from views.game_event import router as event_router """
    
    app = FastAPI()
    app.mount(
        config.STATICS_URLPATH,
        StaticFiles(directory=config.STATICS_FILEPATH),
        name="static"
    )

    origins = [config.FROTEND_URL]

    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["ETag", "X-JSInt-Public-API"]
    )

    frontend_dist = os.environ.get('LOGOS_FRONTEND_DIST', '').strip()
    main_router.install(app, frontend_hosted=bool(frontend_dist))
    auth_router.install(app)
    if frontend_dist:
        from handlers.main.public_pages import install_public_pages
        install_public_pages(app, frontend_dist, editor_enabled=(os.environ.get('LOGOS_FRONTEND_EDITOR') == '1' and bool(config.EDITOR_ORIGIN)), editor_path=config.EDITOR_PATH)
    """ profile_router.install(app)
    event_router.install(app) """
    return app

app = create_app()

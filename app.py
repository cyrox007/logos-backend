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
    editor_enabled = os.environ.get('LOGOS_FRONTEND_EDITOR') == '1' and bool(config.EDITOR_ORIGIN)
    if config.EXTERNAL_EDITOR_API_ENABLED and not editor_enabled:
        raise ValueError('External editor API requires dedicated editor host')
    auth_router.install(app, external_enabled=config.EXTERNAL_EDITOR_API_ENABLED)
    if config.EDITOR_DYNAMIC_PATH:
        from components.editor_entry_settings import current_entry, EntryUnavailable
        from database import Database
        from sqlalchemy.exc import SQLAlchemyError
        if not (frontend_dist and editor_enabled):
            raise ValueError('Dynamic editor entry requires the dedicated editor host')
        try:
            with Database.connect_database(editor=True) as db:
                current_entry(db, static_url=config.STATICS_URLPATH)
        except (SQLAlchemyError, EntryUnavailable):
            raise RuntimeError('Dynamic editor entry is not initialized or unavailable') from None
    if frontend_dist:
        from handlers.main.public_pages import install_public_pages
        install_public_pages(app, frontend_dist, editor_enabled=editor_enabled, editor_path=config.EDITOR_PATH,
                             dynamic_entry=config.EDITOR_DYNAMIC_PATH)
    """ profile_router.install(app)
    event_router.install(app) """
    return app

app = create_app()

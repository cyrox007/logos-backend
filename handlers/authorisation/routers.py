from fastapi import FastAPI, APIRouter, status
from handlers.authorisation import handlers
from handlers.authorisation.editor_session import build_router
from settings import config

def install(app: FastAPI):
    router = APIRouter(prefix='/auth')
    router.add_api_route(
        '/login',
        methods=['GET'],
        status_code=status.HTTP_200_OK,
        endpoint=handlers.get_login
    )
    router.add_api_route(
        '/login',
        methods=['POST'],
        status_code=status.HTTP_200_OK,
        endpoint=handlers.post_login
    )
    router.add_api_route(
        '/registration',
        methods=['GET'],
        status_code=status.HTTP_200_OK,
        endpoint=handlers.get_registration
    )
    router.add_api_route(
        '/registration',
        methods=['POST'],
        status_code=status.HTTP_200_OK,
        endpoint=handlers.post_registration
    )
    router.add_api_route(
        '/logout',
        methods=['POST'],
        status_code=status.HTTP_200_OK,
        endpoint=handlers.post_logout
    )
    app.include_router(router)
    editor = build_router(config.EDITOR_ORIGIN, config.EDITOR_PATH, dynamic_entry=config.EDITOR_DYNAMIC_PATH, static_url=config.STATICS_URLPATH)
    if editor is not None:
        app.include_router(editor)

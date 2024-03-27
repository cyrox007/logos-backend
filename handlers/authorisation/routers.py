from fastapi import FastAPI, APIRouter, status
from handlers.authorisation import handlers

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
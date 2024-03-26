from fastapi import FastAPI, APIRouter, status
from handlers.main import handlers


def install(app: FastAPI):
    router = APIRouter()

    router.add_api_route(
        '/',
        methods=['GET'],
        status_code=status.HTTP_200_OK,
        endpoint=handlers.get_main_content
    )
    app.include_router(router)
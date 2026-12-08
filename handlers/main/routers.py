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
    router.add_api_route(
        '/api/public/v1/sites/logos/categories',
        methods=['GET', 'HEAD'],
        endpoint=handlers.get_public_categories,
    )
    router.add_api_route(
        '/api/public/v1/sites/logos/bootstrap',
        methods=['GET', 'HEAD'],
        endpoint=handlers.get_public_bootstrap,
    )
    router.add_api_route(
        '/api/public/v1/sites/logos/publications',
        methods=['GET', 'HEAD'],
        endpoint=handlers.get_public_publications,
    )
    router.add_api_route(
        '/api/public/v1/sites/logos/publications/{slug}',
        methods=['GET', 'HEAD'],
        endpoint=handlers.get_public_publication,
    )
    router.add_api_route(
        '/api/public/v1/sites/logos/publications/{publication_id}/images/{image_id}',
        methods=['GET', 'HEAD'],
        endpoint=handlers.get_public_publication_image,
    )
    app.include_router(router)

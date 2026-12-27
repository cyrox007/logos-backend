from fastapi import FastAPI, APIRouter, status
from handlers.main import handlers
from components.publication_pdf import get_public_pdf,get_public_course_pdf


def install(app: FastAPI, *, frontend_hosted=False):
    router = APIRouter()

    if not frontend_hosted:
        router.add_api_route(
            '/',
            methods=['GET'],
            status_code=status.HTTP_200_OK,
            endpoint=handlers.get_main_content
        )
    router.add_api_route('/api/public/v1/sites/logos/settings', methods=['GET', 'HEAD'], endpoint=handlers.get_public_settings)
    router.add_api_route('/api/public/v1/sites/logos/logo/{image_id}', methods=['GET', 'HEAD'], endpoint=handlers.get_public_logo)
    router.add_api_route('/api/public/v1/sites/logos/pages/{slug}', methods=['GET', 'HEAD'], endpoint=handlers.get_public_info_page)
    router.add_api_route(
        '/api/public/v1/sites/logos/categories',
        methods=['GET', 'HEAD'],
        endpoint=handlers.get_public_categories,
    )
    router.add_api_route(
        '/api/public/v1/sites/logos/categories/{slug}',
        methods=['GET', 'HEAD'],
        endpoint=handlers.get_public_category,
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
    router.add_api_route(
        "/api/public/v1/sites/logos/authors/{author_id}", methods=["GET", "HEAD"],
        endpoint=handlers.get_public_author,
    )
    router.add_api_route('/api/public/v1/sites/logos/dictionary', methods=['GET', 'HEAD'], endpoint=handlers.get_public_dictionary)
    router.add_api_route("/api/public/v1/sites/logos/categories/{category_id}/cover/{image_id}", methods=["GET","HEAD"], endpoint=handlers.get_public_category_cover)
    router.add_api_route('/api/public/v1/sites/logos/publications/{slug}/pdf',
                         methods=['GET'], endpoint=get_public_pdf)
    router.add_api_route('/api/public/v1/sites/logos/collections',methods=['GET','HEAD'],endpoint=handlers.get_public_collections)
    router.add_api_route('/api/public/v1/sites/logos/collections/{slug}',methods=['GET','HEAD'],endpoint=handlers.get_public_collection)
    router.add_api_route('/api/public/v1/sites/logos/works/{identifier}',methods=['GET','HEAD'],endpoint=handlers.get_public_work)
    router.add_api_route('/api/public/v1/sites/logos/sources',methods=['GET','HEAD'],endpoint=handlers.get_public_sources)
    router.add_api_route('/api/public/v1/sites/logos/sources/{identifier}',methods=['GET','HEAD'],endpoint=handlers.get_public_source)
    router.add_api_route('/api/public/v1/sites/logos/scripture-books',methods=['GET','HEAD'],endpoint=handlers.get_public_scripture_books)
    router.add_api_route('/api/public/v1/sites/logos/publications/{slug}/attachments/{asset_id}',methods=['GET','HEAD'],endpoint=handlers.get_public_attachment)
    router.add_api_route('/api/public/v1/sites/logos/collections/{slug}/pdf',methods=['GET'],endpoint=get_public_course_pdf)
    app.include_router(router)

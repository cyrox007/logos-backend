from flask import Flask
from flask_cors import CORS

from settings import config


def create_app() -> Flask:
    from views.main import routes as main_router
    from views.auth.registration import routes as registration_router
    from views.auth.login import routes as login_router
    from views.security import router as security_router
    
    app = Flask(__name__, static_folder='static')
    CORS(app, resources={r"/*": {"origins": "*"}}, supports_credentials=True)

    app.config.from_mapping(
        SECRET_KEY=config.SECRET_KEY
    ) 
    
    main_router.install(app)
    registration_router.install(app)
    login_router.install(app)
    security_router.install(app)
    
    return app

app = create_app()
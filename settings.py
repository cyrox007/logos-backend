import os
from dotenv import load_dotenv
from components.editor_entry import validate_editor_entry
#from redis import Redis

load_dotenv()
class Config:
    BASE_URL: str = os.environ.get("SERVER_HTTP_PROTOCOL") + os.environ.get("SERVER_ADDR") + ':' + os.environ.get("SERVER_PORT") 
    FROTEND_URL: str = os.environ.get("FRONTEND_HTTP_PROTOCOL") + os.environ.get("FRONTEND_ADDR") + ':' + os.environ.get("FRONTEND_PORT") 
    SITE_URL: str = os.environ.get("FRONTEND_HTTP_PROTOCOL") + os.environ.get("FRONTEND_ADDR") + ':' + os.environ.get("FRONTEND_PORT")

    EDITOR_ORIGIN: str = os.environ.get("LOGOS_EDITOR_ORIGIN", "")

    APP_DIR = os.path.dirname(os.path.abspath(__file__))
    STATICS_FILEPATH: str = os.environ.get("STATICS_DIRNAME")
    STATICS_URLPATH: str = '/' + str(STATICS_FILEPATH)
    EDITOR_PATH: str = validate_editor_entry(os.environ.get('LOGOS_EDITOR_PATH'), static_url=STATICS_URLPATH)
    EDITOR_DYNAMIC_PATH: bool = os.environ.get('LOGOS_EDITOR_DYNAMIC_PATH', '0') == '1'
    if os.environ.get('LOGOS_EDITOR_DYNAMIC_PATH', '0') not in ('0','1'):
        raise ValueError('Invalid LOGOS_EDITOR_DYNAMIC_PATH')

    EXTERNAL_EDITOR_API_ENABLED: bool = os.environ.get('LOGOS_EXTERNAL_EDITOR_API', '0') == '1'
    if os.environ.get('LOGOS_EXTERNAL_EDITOR_API', '0') not in ('0','1'):
        raise ValueError('Invalid LOGOS_EXTERNAL_EDITOR_API')

    DB_HOST: str = os.environ.get('DB_HOST')
    DB_PORT: int = os.environ.get('DB_PORT')
    DB_NAME: str = os.environ.get('DB_NAME')
    DB_USER: str = os.environ.get('DB_USER')
    DB_PASSWORD: str = os.environ.get('DB_PASSWORD')

    def database_link(self):
        return f'postgresql://{self.DB_USER}:{self.DB_PASSWORD}@'\
               f'{self.DB_HOST}:{self.DB_PORT}/{self.DB_NAME}'


config = Config()
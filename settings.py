import os
from dotenv import load_dotenv
#from redis import Redis

load_dotenv()
class Config:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))
    STATICS_FILEPATH: str = os.environ.get("STATICS_DIRNAME")
    STATICS_URLPATH: str = '/' + str(STATICS_FILEPATH)

    DB_HOST: str = os.environ.get('DB_HOST')
    DB_PORT: int = os.environ.get('DB_PORT')
    DB_NAME: str = os.environ.get('DB_NAME')
    DB_USER: str = os.environ.get('DB_USER')
    DB_PASSWORD: str = os.environ.get('DB_PASSWORD')

    def database_link(self):
        return f'postgresql://{self.DB_USER}:{self.DB_PASSWORD}@'\
               f'{self.DB_HOST}:{self.DB_PORT}/{self.DB_NAME}'


config = Config()
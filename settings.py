import os
from dotenv import load_dotenv

load_dotenv()
class Config:
    BASE_URL: str = os.environ.get("SERVER_HTTP_PROTOCOL") + os.environ.get("SERVER_ADDR") + ':' + os.environ.get("SERVER_PORT")
    FROTEND_URL: str = os.environ.get("FRONTEND_HTTP_PROTOCOL") + os.environ.get("FRONTEND_ADDR") + ':' + os.environ.get("FRONTEND_PORT")

    SECRET_KEY = os.environ.get('SECRET_KEY')

    JWT_ACCESS_TOKEN = os.environ.get("JWT_ACCESS_TOKEN")
    JWT_REFRESH_TOKEN = os.environ.get("JWT_REFRESH_TOKEN")


config = Config()
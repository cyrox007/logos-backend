import os
from dotenv import load_dotenv

load_dotenv()
class Config:
    SECRET_KEY = os.environ.get('SECRET_KEY')

    JWT_ACCESS_TOKEN = os.environ.get("JWT_ACCESS_TOKEN")
    JWT_REFRESH_TOKEN = os.environ.get("JWT_REFRESH_TOKEN")


config = Config()
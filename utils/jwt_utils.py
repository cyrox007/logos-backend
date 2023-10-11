import jwt
from datetime import datetime, timedelta

from settings import config
""" from components.users.model import Devices """
""" from components.users.decorators import get_session """


def generate_access_token(payload):
    algorithm = "HS256"
    secret_key: str = config.JWT_ACCESS_TOKEN
    expires = datetime.utcnow() + timedelta(seconds=20)
    return jwt.encode({"some": payload, "exp": expires}, secret_key, algorithm=algorithm)


def generate_refresh_token(payload):
    algorithm = "HS256"
    secret_key: str = config.JWT_REFRESH_TOKEN
    expires = datetime.utcnow() + timedelta(days=30)

    return jwt.encode({"some": payload, "exp": expires}, secret_key, algorithm=algorithm)

def validateAccessToken(token):
    try:
        payload = jwt.decode(token, config.JWT_ACCESS_TOKEN, algorithms=["HS256"])
        return payload
    except jwt.ExpiredSignatureError:
        return None

def validateRefreshToken(token):
    try:
        payload = jwt.decode(token, config.JWT_REFRESH_TOKEN, algorithms=["HS256"])
        return payload
    except jwt.ExpiredSignatureError:
        return None
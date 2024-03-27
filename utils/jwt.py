import jwt, logging
from datetime import datetime, timedelta

from settings import config

def generate_access_token(payload):
    algorithm = "HS256"
    secret_key = config.JWT_ACCESS_TOKEN
    expires = datetime.utcnow() + timedelta(minutes=30)
    return jwt.encode({"some": payload, "exp": expires}, secret_key, algorithm=algorithm)


def generate_refresh_token(payload):
    algorithm = "HS256"
    secret_key = config.JWT_REFRESH_TOKEN
    expires = datetime.utcnow() + timedelta(days=30)

    return jwt.encode({"some": payload, "exp": expires}, secret_key, algorithm=algorithm)

def validateAccessToken(token):
    logging.basicConfig(
        filename=config.COMPONENTS_DEBUG,
        filemode='a',
        format='%(asctime)s,%(msecs)d %(levelname)s [refresh] %(message)s',
        datefmt='%H:%M:%S',
        level=logging.DEBUG
    )
    
    if token is None: 
        logging.debug({"token": None})
        return None
    
    try:
        payload = jwt.decode(token, config.JWT_ACCESS_TOKEN, algorithms=["HS256"])
        return payload
    except jwt.ExpiredSignatureError as e:
        logging.error({"error": e, "token": token})
        return None

def validateRefreshToken(token):
    try:
        payload = jwt.decode(token, config.JWT_REFRESH_TOKEN, algorithms=["HS256"])
        return payload
    except jwt.ExpiredSignatureError:
        return None
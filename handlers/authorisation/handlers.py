from fastapi import Request

from components.auth.decorators import get_session

@get_session
async def get_login(db_session = None):
    if db_session is None:
        return {
            "status": "ok",
            "error_type": "error_db_session",
            "error_message": "Error! Database not connected",
            "data": None
        }
    
    return {
        "status": "ok",
        "error_type": None,
        "error_message": None,
        "data": {}
    }

@get_session
async def post_login(db_session = None):
    return {
        "status": "ok",
        "error_type": None,
        "error_message": None,
        "data": {}
    }

@get_session
async def get_registration(db_session = None):
    return {
        "status": "ok",
        "error_type": None,
        "error_message": None,
        "data": {}
    }

@get_session
async def post_registration(db_session = None):
    return {
        "status": "ok",
        "error_type": None,
        "error_message": None,
        "data": {}
    }

@get_session
async def post_logout(db_session = None):
    return {
        "status": "ok",
        "error_type": None,
        "error_message": None,
        "data": {}
    }
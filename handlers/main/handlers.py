from fastapi import Request

from components.auth.decorators import get_session

@get_session
async def get_main_content(request: Request, db_session = None):
    
    return {
        "status": "ok",
        "data": {
            "last_articles": [],
            "articles": [],
        }
    }

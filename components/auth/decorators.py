import functools
from database import Database

def get_session(func):
    @functools.wraps(func)
    async def _wrapper(*args, **kwargs):
        kwargs['db_session'] = Database.connect_database()
        try:
            response = await func(*args, **kwargs)
            return response
        except Exception as e:
            print({'decorator_error': e})
        finally:
            kwargs['db_session'].close()
    return _wrapper
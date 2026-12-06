from functools import lru_cache

from sqlalchemy import create_engine
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import Session

from settings import config

class Database:
    @staticmethod
    @lru_cache(maxsize=1)
    def _editor_engine():
        return create_engine(
            config.database_link(), pool_pre_ping=True, pool_size=2, max_overflow=0,
            pool_timeout=3, hide_parameters=True, connect_args={
                "connect_timeout": 3, "options": "-c statement_timeout=3000",
            },
        )

    def connect_database(*, editor=False):
        engine = Database._editor_engine() if editor else create_engine(config.database_link())
        db_session = Session(bind=engine)
        return db_session
    
    Base = declarative_base()
from sqlalchemy import Column, ForeignKey, Integer, String, DateTime, UUID, BOOLEAN
from sqlalchemy.orm import Session

from settings import config
from database import Database


class User(Database.Base):
    __tablename__ = 'users'

    id = Column(Integer, primary_key=True)
    uid = Column(UUID, nullable=False, unique=True)

    phone = Column(String(255), nullable=False, unique=True)
    email = Column(String(255), nullable=False, unique=True)
    password = Column(String, nullable=False)

    firstname = Column(String(255), nullable=False)
    surname = Column(String(255), nullable=False)
    patronymic = Column(String(255), nullable=False)

    monc = Column(BOOLEAN, nullable=False)
    moncname = Column(String(255), nullable=True)
    holy_orders = Column(BOOLEAN, nullable=False)
    holy_orders_type = Column(String(255), nullable=True)
    
    role = Column(Integer, nullable=False)
    user_image = Column(String, nullable=False)
    status = Column(String(255), nullable=False)
    register_date = Column(DateTime, nullable=False)
    verified_date = Column(DateTime, nullable=True)
    is_deleted = Column(BOOLEAN, nullable=False)

    def __repr__(self):
        return f"User {self.uid}"
    

    @classmethod
    def get_user(cls, db_session: Session, user_id: int):
        return db_session.query(cls).filter(
            cls.id == user_id
        ).first()
    
    @classmethod
    def get_user_by_uid(cls, db_session: Session, user_uid: str):
        return db_session.query(cls).filter(
            cls.uid == user_uid
        ).first()
    
    @classmethod
    def get_user_by_email(cls, db_session: Session, user_email: str):
        return db_session.query(cls).filter(
            cls.email == user_email
        ).first()
    
    @classmethod
    def get_user_by_phone(cls, db_session: Session, user_phone: str):
        return db_session.query(cls).filter(
            cls.phone == user_phone
        ).first()
    
    @classmethod
    def get_users(cls, db_session: Session, limit: int = None, offset: int = 0):
        return db_session.query(cls).limit(limit).offset(offset).all()
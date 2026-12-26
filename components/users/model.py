from uuid import uuid4
from datetime import datetime
from sqlalchemy import Column, Integer, String, DateTime, UUID, BOOLEAN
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

    country = Column(String(255), nullable=True)
    city = Column(String(255), nullable=True)
    
    role = Column(Integer, nullable=False)
    user_image = Column(String, nullable=False)
    status = Column(String(255), nullable=False)
    register_date = Column(DateTime, nullable=False)
    verified_date = Column(DateTime, nullable=True)
    is_deleted = Column(BOOLEAN, nullable=False)
    editor_only = Column(BOOLEAN, nullable=False, server_default="false")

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
    
    @classmethod
    def insert_new_user(cls, db_session: Session, data: dict):
        user_uid = uuid4()
        new_user = User(
            uid = user_uid,
            phone = data['phone'],
            email = data['email'],
            password = data['password'],

            firstname = data['firstname'] if data.get('firstname') else None,
            surname = data['surname'] if data.get('surname') else None,
            patronymic = data['patronymic'] if data.get('patronymic') else None,

            monc = data['monc'] if data.get('monc') else False,
            moncname = data['moncname'] if data.get('moncname') else None,
            holy_orders = data['holy_orders'] if data.get('holy_orders') else False,
            holy_orders_type = data['holy_orders_type'] if data.get('holy_orders_type') else None,

            country = data['country'] if data.get('country') else None,
            city = data['city'] if data.get('city') else None,
            
            role = 999,
            user_image = data['user_image'] if data.get('user_image') else "default",
            status = "offline",
            register_date = datetime.now(),
            verified_date = None,
            is_deleted = False
        )

        try:
            db_session.add(new_user)
            db_session.commit()
            return user_uid
        except Exception as e:
            print(e)
            return None
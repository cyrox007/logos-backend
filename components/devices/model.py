from uuid import uuid4
from datetime import datetime
from sqlalchemy import Column, ForeignKey, Integer, String, DateTime, UUID, BOOLEAN
from sqlalchemy.orm import Session

from settings import config
from database import Database

class Device(Database.Base):
    __tablename__ = 'devices'

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey('users.id'))

    refresh_token = Column(String, nullable=False)
    client_ip = Column(String, nullable=False)
    device = Column(String, nullable=False)

    def __repr__(self):
        return f"Device {self.id}"
    

    @classmethod
    def set_device(cls, db_session: Session, user_id: int, refresh_token: str, user_device: dict):
        new_device = Device(
            user_id = user_id,
            refresh_token = refresh_token,
            user_ip = user_device["IP"],
            device = user_device["Device"]
        )

        try: 
            db_session.add(new_device)
            db_session.commit()
            return new_device
        except Exception as e:
            print(e)
            return None

    @classmethod
    def find_device(cls, db_session: Session, refresh_token: str):
        return db_session.query(cls).filter(
            cls.refresh_token == refresh_token
        ).first()
    
    @classmethod
    def update_token(cls, db_session: Session, id: int, token: str):
        device = db_session.query(cls).filter(
            cls.id == id
        ).first()
        
        if device is None:
            return None
        
        try:
            device.refresh_token = token
            db_session.add(device)
            db_session.commit()
            return device
        except Exception as e:
            print(e)
            return None
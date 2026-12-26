from fastapi import Request, Response

from utils.csrf import csrf_generate, csrf_validate
from utils.jwt import generate_access_token, generate_refresh_token
from components.auth.decorators import get_session
from components.users.model import User

@get_session
async def get_login(request: Request, response: Response, db_session = None):
    csrf = csrf_generate(request.client.host)
    response.set_cookie(key='requestToken', value=csrf['requestToken'], max_age=60*60*24, httponly=True)
    return {
        "status": "ok",
        "error_type": None,
        "error_message": None,
        "data": {
            "csrf": csrf
        }
    }

@get_session
async def post_login(request: Request, response: Response, db_session = None):
    data: dict = await request.json()
    if data.get('login_type') is None \
        and data.get('login') is None \
        and data.get('password') is None \
        and data.get('formTokens'):
        return {
            "status": "bed",
            "error_type": "bed_request",
            "error_message": "Error! The request does not contain the required set of parameters",
            "data": None
        }
    if csrf_validate(request.cookies.get("requestToken"), data['formTokens'], request.client.host) is False:
        return {
            "status": "bed",
            "error_type": "error_csrf",
            "error_message": "Error! CSRF is not correct",
            "data": None
        }
    
        
    user: User = None
    if data['login_type'] == 'email':
        user = User.get_user_by_email(db_session, data['login'])

    if data['login_type'] == 'phone':
        user = User.get_user_by_phone(db_session, data['login'])

    if user is None or user.editor_only:
        return {
            "status": "bed",
            "error_type": "error_user",
            "error_message": "Error! There is no user or the username or password is incorrect",
            "data": None
        }
    
    payload = {
        "uid": user.uid,
        "email": user.email,
        "phone": user.phone,
        "firstname": user.firstname,
        "surname": user.surname,
        "patronymic": user.patronymic,
        "monc": user.monc,
        "moncname": user.moncname,
        "holy_orders": user.holy_orders,
        "holy_orders_type": user.holy_orders_type,
        
        "country": user.country,
        "city": user.city,
        
        "role": user.role,
        "user_image": user.user_image,
        "status": user.status,
        "register_date": user.register_date,
        "verified_date": user.verified_date,
        "is_deleted": user.is_deleted
    }

    access_token = generate_access_token(payload)
    refresh_token = generate_refresh_token(payload)

    return {
        "status": "ok",
        "error_type": None,
        "error_message": None,
        "data": {}
    }

@get_session
async def get_registration(request: Request, response: Response, db_session = None):
    csrf = csrf_generate(request.client.host)
    response.set_cookie(key='requestToken', value=csrf['requestToken'], max_age=60*60*24, httponly=True)
    return {
        "status": "ok",
        "error_type": None,
        "error_message": None,
        "data": {
            "csrf": csrf
        }
    }

@get_session
async def post_registration(request: Request, response: Response, db_session = None):
    data: dict = await request.json()
    if data.get('formTokens') is None \
        and data.get('registration_data') is None:
        return {
            "status": "bed",
            "error_type": "bed_request",
            "error_message": "Error! The request does not contain the required set of parameters",
            "data": None
        }
    
    if data['registration_data'].get('phone') is None \
        and data["registration_data"].get('email') is None \
        and data["registration_data"].get("password") is None:
        return {
            "status": "bed",
            "error_type": "fields_not_filled",
            "error_message": "Error! Required fields are not filled in",
            "data": None
        }
    
    if data['registration_data'].get('firstname') is None \
        and data["registration_data"].get('surname') is None \
        and data["registration_data"].get("patronymic") is None:
        return {
            "status": "bed",
            "error_type": "fields_not_filled",
            "error_message": "Error! Required fields are not filled in",
            "data": None
        }
    
    if data['registration_data'].get('phone') is None \
        and data["registration_data"].get('email') is None \
        and data["registration_data"].get("password") is None:
        return {
            "status": "bed",
            "error_type": "fields_not_filled",
            "error_message": "Error! Required fields are not filled in",
            "data": None
        }
    
    if User.get_user_by_email(db_session, data['registration_data']['email']) is not None:
        return {
            "status": "bed",
            "error_type": "registration_error",
            "error_message": "The user with this email has already been registered",
            "data": None
        }
    
    if User.get_user_by_phone(db_session, data['registration_data']['phone']) is not None:
        return {
            "status": "bed",
            "error_type": "registration_error",
            "error_message": "Error! A user with such a phone is already registered",
            "data": None
        }
    
    user_uid = User.insert_new_user(db_session, data['registration_data'])
    if user_uid is None:
        return {
            "status": "bed",
            "error_type": "registration_error",
            "error_message": "Error! An error occurred during user registration",
            "data": None
        }
    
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
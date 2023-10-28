import time
import re

from flask import request, make_response, Response, json, session
from flask.views import MethodView

from components.forms.csrf import csrf_validate, csrf_generate
from components.device.parser import user_device_parser
from utils.jwt_utils import generate_access_token, generate_refresh_token, validateRefreshToken


class LoginPage(MethodView):
    def get(self):
        csrf_tokens = csrf_generate(request.remote_addr)

        response = make_response()
        response.headers.set('Content-Type', 'application/json')
        response.set_cookie(key='requestToken', value=csrf_tokens['requestToken'], max_age=60*60*24, httponly=True)
        response.set_cookie(key='form-start', value=str(time.time()), max_age=60*60*24, httponly=True)
        response.data = json.dumps(csrf_tokens)

        return response


    def post(self):
        result = request.get_json() # Получаем данные с фронта
        response: Response = make_response() # Инициализируем ответ сервера
        
        # Получаем время начала
        if  request.cookies.get('form-start') is None:
            response.status_code = 403
            response.data = json.dumps({ 'error': 'form-error' })
            return response
        
        enter_form_start: float = float(request.cookies.get('form-start')) 
        difference: float = time.time() - enter_form_start
        if enter_form_start is None or difference < 5:
            response.status_code = 403
            response.data = json.dumps({ 'error': 'fast_filling_form' })
            return response
        
        # Проверяем csrf
        validate: bool = csrf_validate(request.cookies.get('requestToken'), {
            'requestToken': result['requestToken'],
            'ipHash': result['iphash'],
            'sign': result['sig']
        }, request.remote_addr)
        
        if validate is False:
            response.status_code = 403
            response.data = json.dumps({ 'error': 'csrf_error' })
            return response
        
        # Проверяем кол-во попыток ввода
        if session.get('authorization_attempts') is None:
            session['authorization_attempts'] = 0

        if int(session.get('authorization_attempts')) > 3:
            response.status_code = 403
            response.data = json.dumps({ 'error': 'authorization_error' })
            return response
        
        # Эмулируем данные из БД
        email = "cyrox007@gmail.com"
        phone = "79191603610"
        test_pass = "b5bda35b275263b4a2c4d9d98b93e9779c00ca5fb82b89101751fb1cd18b4557"
        
        if result["loginType"] == "phone":
            test_login = phone
            regex = r'[ -*+()-]'
            result['login'] = re.sub(regex, '', result['login'])
        elif result["loginType"] == "email":
            test_login = email

        
        if result['login'] != test_login or result['password'] != test_pass:
            authorization_attempts = int(session.get('authorization_attempts')) + 1
            session['authorization_attempts'] = authorization_attempts
            response.data = json.dumps({ 'error': 'incorrect_data' })
            response.status_code = 403
            return response

        # Получение пары access-token и refresh-token
        userinfo: dict = {
            "login": test_login,
            "password": test_pass
        }
        access_token: str = generate_access_token(userinfo)
        refresh_token: str = generate_refresh_token(userinfo)

        # запись IP, OS, browser, дата и время авторизации  

        user_device = user_device_parser(request.headers.get('User-Agent'))
        if user_device is None:
            response.data = json.dumps({ 'error': 'the device has not been identified' })
            response.status_code = 403
            return response

        user_device['IP'] = request.remote_addr
        print(user_device)

        # Передаем access-token уведомляем фронт об успехе
        session.pop('authorization_attempts', None)
        response.set_cookie('requestToken', '', expires=0)
        response.set_cookie('form-start', '', expires=0)
        response.set_cookie(key="token", value=refresh_token, httponly=True, max_age=60*60*24*30)
        response.data = json.dumps({ 'status': 'ok', "access_token": access_token })
        return response
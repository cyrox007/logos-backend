import time
import json

from flask import request, jsonify, make_response, session
from flask.views import MethodView

from components.forms.csrf import csrf_validate, csrf_generate


class RegistrationPage(MethodView):
    def get(self):
        data = csrf_generate(request.remote_addr)

        response = make_response()
        response.headers['Content-Type'] = 'application/json'
        response.set_cookie(key='requestToken', value=data['requestToken'], max_age=60*60*24, httponly=True)
        response.set_cookie(key='form-start', value=str(time.time()), max_age=60*60*24, httponly=True)
        response.data = json.dumps(data)
        

        session['requestToken'] = data['requestToken']
        session['form-start'] = str(time.time())
        
        return response
    
    def post(self):
        result = request.get_json()
        
        enter_form_start = float(session.get('form-start'))
        difference = time.time() - enter_form_start
        if enter_form_start is None or difference < 5:
            return jsonify({ 'error': 'fast_filling_form' }), 403

        # csrf проверка
        validate = csrf_validate(session.get('requestToken'), {
            'requestToken': result['requestToken'],
            'ipHash': result['ip_hash'],
            'sign': result['sig']
        }, request.remote_addr)
        
        if validate is False:
            return jsonify({ 'error': 'csrf_error' }), 403

        # end csrf

        return jsonify(result)
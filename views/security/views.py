from flask.views import MethodView
from flask import Flask, request, jsonify, make_response, request, session

import logging

class CSRFLogging(MethodView):
    def post(self):
        req = request.get_json()

        form = req['form']
        requestBody = req['requestBody']
        userClient = request.headers.get('User-Agent')
        userIP = request.remote_addr

        logfile = './logging/sec_csrf.log'

        logging.basicConfig(
            level=logging.WARNING,
            filename=logfile,
            filemode='a',
            format='[%(asctime)s - %(levelname)s] -> %(message)s',
            datefmt='%d-%b-%y %H:%M:%S',
        )

        logging.warning("Попытка взлома формы: IP - %s, User Agent - %s | Тело запроса - %s", userIP, userClient, requestBody)

        return {}, 201
    

class BOTLogging(MethodView):
    def post(self):
        req = request.get_json()

        form = req['form']
        requestBody = req['requestBody']
        userClient = request.headers.get('User-Agent')
        userIP = request.remote_addr

        logfile = './logging/sec_bot.log'

        logging.basicConfig(
            level=logging.WARNING,
            filename=logfile,
            filemode='a',
            format='[%(asctime)s - %(levelname)s] -> %(message)s',
            datefmt='%d-%b-%y %H:%M:%S',
        )

        logging.warning("Обнаружен бот: IP - %s, User Agent - %s | Тело запроса - %s", userIP, userClient, requestBody)

        return {}, 201
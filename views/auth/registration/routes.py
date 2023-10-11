from flask import Flask

from views.auth.registration import views

def install(app: Flask):
    app.add_url_rule(
        '/registration',
        view_func=views.RegistrationPage.as_view('registration')
    )
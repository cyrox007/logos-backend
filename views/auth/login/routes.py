from flask import Flask

from views.auth.login import views

def install(app: Flask):
    app.add_url_rule(
        '/login',
        view_func=views.LoginPage.as_view('login')
    )
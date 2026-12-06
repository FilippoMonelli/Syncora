from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.contrib.auth.views import redirect_to_login
from django.urls import include, path
from django.utils.translation import gettext_lazy

from core import twofactor
from core.views import healthz

admin.site.site_header = gettext_lazy("Syncora – amministrazione")
admin.site.site_title = "Syncora"
# anche l'amministrazione di Django passa dal nostro accesso, così vale la doppia autenticazione
admin.site.login = lambda request, extra_context=None: redirect_to_login(request.get_full_path())

urlpatterns = [
    path("healthz", healthz, name="healthz"),
    path("accesso/", twofactor.SyncoraLoginView.as_view(), name="login"),
    path("accesso/codice/", twofactor.login_2fa, name="login_2fa"),
    path("esci/", auth_views.LogoutView.as_view(), name="logout"),
    path("password/", auth_views.PasswordChangeView.as_view(success_url="/profilo/"), name="password_change"),
    path("admin/", admin.site.urls),
    path("", include("core.urls")),
]

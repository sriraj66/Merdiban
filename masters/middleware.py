"""Master (Accounts) is for admins only. Billers log in on their counter, never on the Master."""
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.shortcuts import redirect

OPEN_PATHS = ("/login/", "/logout/", "/api/", "/static/")
MASTER_ONLY_MESSAGE = "This login is for billing counters only. Accounts (Master) is for admins — log in on your counter."


class MasterAdminOnlyMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if (settings.MERDIBAN_MODE == "master" and user is not None and user.is_authenticated
                and not user.is_superuser and not request.path.startswith(OPEN_PATHS)):
            logout(request)  # an old session of a biller (or one demoted from admin) ends here
            messages.error(request, MASTER_ONLY_MESSAGE)
            return redirect("login")
        return self.get_response(request)

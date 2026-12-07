from django.conf import settings

from .models import allowed_companies


def companies_for(request):
    """Companies this user may use — on a counter, also limited to the counter's companies."""
    qs = allowed_companies(request.user)
    if settings.MERDIBAN_MODE == "biller":
        from sync.models import BillerState

        state = BillerState.get()
        qs = qs.filter(terminal=state.terminal_id) if state.terminal_id else qs.none()
    return qs


def current_company(request):
    cid = request.session.get("company_id")
    if not cid or not request.user.is_authenticated:
        return None
    return companies_for(request).filter(pk=cid).first()


def merdiban(request):
    # billing / purchase screens: inside the counter's frame, or inside Accounts on the Master (admins)
    ctx = {"mode": settings.MERDIBAN_MODE,
           "billing_base": "accounts/_billing_base.html" if settings.MERDIBAN_MODE == "master" else "biller/_base.html"}
    if getattr(request, "user", None) and request.user.is_authenticated:
        ctx["current_company"] = current_company(request)
        ctx["companies"] = companies_for(request)
        if settings.MERDIBAN_MODE == "biller":
            from sync.models import BillerState

            ctx["biller_state"] = BillerState.get()
    return ctx

"""网页路由。"""
from __future__ import annotations

import json
import pathlib

from fastapi import APIRouter, Form, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from . import accounts as accounts_service
from . import auth, db, netinfo
from .checkin import relogin, run_checkin
from .domain import CheckinStatus, Trigger
from .errors import AppError
from .redaction import scrub_optional
from .views import BADGE_CLASS, account_view, fmt, fmt_full, status_label

templates = Jinja2Templates(directory=str(pathlib.Path(__file__).parent / "templates"))
templates.env.globals.update(
    status_class=lambda status: BADGE_CLASS.get(status or "", ""),
    status_label=status_label,
    fmt=fmt,
    fmt_full=fmt_full,
)

router = APIRouter()


def _authenticated(request: Request) -> bool:
    return auth.resolve_session(request.cookies.get(auth.SESSION_COOKIE))


def _to_login(request: Request) -> Response:
    """htmx 请求要 HX-Redirect，普通请求才 303。"""
    if request.headers.get("hx-request"):
        return Response(status_code=204, headers={"HX-Redirect": "/"})
    return RedirectResponse("/", status_code=303)


def _context(**extra) -> dict:
    verifying = db.verifying_accounts()
    context = {
        "auth_required": auth.auth_required(),
        "rows": [account_view(account, verifying=account["id"] in verifying)
                 for account in db.list_accounts()],
        "open_id": None,
        "editing": None,
        "messages": {},
        "msg": "",
        "msg_kind": "",
        "account": None,
        "records": [],
    }
    context.update(extra)
    # 渲染前统一脱敏。
    for row in context["rows"]:
        row["raw"]["last_message"] = scrub_optional(row["raw"].get("last_message"))
    if context["account"]:
        context["account"]["last_message"] = scrub_optional(context["account"].get("last_message"))
    for record in context["records"]:
        record["message"] = scrub_optional(record.get("message"))
    for item in context["messages"].values():
        item["text"] = scrub_optional(item.get("text"))
    context["msg"] = scrub_optional(context.get("msg"))
    return context


def _render(request: Request, template: str, context: dict) -> HTMLResponse:
    return templates.TemplateResponse(request, template, context)


def _oob(html: str) -> str:
    """标记 htmx 带外替换。"""
    return html.replace(' id="accounts-card"', ' id="accounts-card" hx-swap-oob="true"', 1)


@router.get("/", response_class=HTMLResponse)
def page_login(request: Request):
    if _authenticated(request):
        return RedirectResponse("/dashboard", status_code=303)
    return _render(request, "login.html", {"msg": "", "msg_kind": ""})


@router.get("/dashboard", response_class=HTMLResponse)
def page_dashboard(request: Request):
    if not _authenticated(request):
        return RedirectResponse("/", status_code=303)
    return _render(request, "dashboard.html", _context())


@router.post("/ui/login")
def ui_login(request: Request, password: str = Form("")):
    if not auth.auth_required():
        return Response(status_code=204, headers={"HX-Redirect": "/dashboard"})

    context = {"msg": "", "msg_kind": "err"}
    try:
        result = auth.verify_password(
            password,
            netinfo.client_ip(request),
            request.headers.get("user-agent", ""),
        )
    except AppError as error:
        return _render(request, "partials/login_form.html", {**context, "msg": error.message})
    if not result.ok:
        return _render(request, "partials/login_form.html", {**context, "msg": result.reason})

    response = Response(status_code=204, headers={"HX-Redirect": "/dashboard"})
    response.set_cookie(auth.SESSION_COOKIE, result.token,
                        **auth.session_cookie_options())
    return response


@router.post("/ui/logout")
def ui_logout(request: Request):
    auth.destroy_session(request.cookies.get(auth.SESSION_COOKIE))
    response = Response(status_code=204, headers={"HX-Redirect": "/"})
    response.delete_cookie(auth.SESSION_COOKIE, path="/")
    return response


@router.get("/ui/accounts", response_class=HTMLResponse)
def ui_accounts(request: Request, open: str = ""):
    if not _authenticated(request):
        return _to_login(request)
    return _render(request, "partials/accounts.html", _context(open_id=int(open) if open.isdigit() else None))


@router.get("/ui/form", response_class=HTMLResponse)
def ui_form(request: Request, edit: str = ""):
    if not _authenticated(request):
        return _to_login(request)
    editing = db.get_account(int(edit)) if edit.isdigit() else None
    return _render(request, "partials/form.html", _context(editing=editing))


@router.post("/ui/accounts", response_class=HTMLResponse)
def ui_create(request: Request, csu_username: str = Form("", alias="csuUsername"),
              password: str = Form("")):
    if not _authenticated(request):
        return _to_login(request)

    payload: dict = {"csuUsername": csu_username}
    if password:
        payload["password"] = password

    try:
        result = accounts_service.create_or_update(payload, ip=netinfo.client_ip(request), source="ui")
    except AppError as error:
        return _render(request, "partials/form.html", _context(msg=error.message, msg_kind="err"))

    context = _context(open_id=result["account_id"], msg="验证通过，已保存", msg_kind="ok")
    form_html = _render(request, "partials/form.html", context).body.decode()
    accounts_html = _oob(_render(request, "partials/accounts.html", context).body.decode())
    return HTMLResponse(form_html + accounts_html)


@router.post("/ui/accounts/{account_id}/toggle", response_class=HTMLResponse)
def ui_toggle(request: Request, account_id: int, open: str = ""):
    if not _authenticated(request):
        return _to_login(request)
    accounts_service.toggle_enabled(account_id, source="ui")
    return _render(request, "partials/accounts.html", _context(open_id=int(open) if open.isdigit() else None))


@router.post("/ui/accounts/{account_id}/not-before", response_class=HTMLResponse)
def ui_not_before(request: Request, account_id: int,
                  not_before: str = Form("", alias="notBefore"), open: str = ""):
    if not _authenticated(request):
        return _to_login(request)
    message = ""
    try:
        accounts_service.update(account_id, {"notBefore": not_before})
    except AppError as error:
        message = error.message
    response = _render(request, "partials/accounts.html",
                       _context(open_id=int(open) if open.isdigit() else None))
    if message:
        response.headers["X-Not-Before-Error"] = json.dumps(message)
    return response


@router.post("/ui/accounts/{account_id}/run", response_class=HTMLResponse)
def ui_run(request: Request, account_id: int):
    if not _authenticated(request):
        return _to_login(request)
    account = db.get_account(account_id)
    if not account:
        return _render(request, "partials/accounts.html", _context())

    result = run_checkin(account, Trigger.MANUAL)
    messages = {
        account_id: {
            "text": result["message"],
            "kind": ("ok" if result["status"] in (CheckinStatus.SUCCESS, CheckinStatus.SKIPPED)
                     else "err" if result["status"] == CheckinStatus.FAILED else ""),
        },
    }
    return _render(request, "partials/accounts.html", _context(open_id=account_id, messages=messages))


@router.post("/ui/accounts/{account_id}/relogin", response_class=HTMLResponse)
def ui_relogin(request: Request, account_id: int):
    if not _authenticated(request):
        return _to_login(request)
    account = db.get_account(account_id)
    if not account:
        return _render(request, "partials/accounts.html", _context())

    try:
        result = relogin(account, ip=netinfo.client_ip(request))
    except AppError as error:
        messages = {account_id: {"text": error.message, "kind": "err"}}
        return _render(request, "partials/accounts.html", _context(open_id=account_id, messages=messages))

    messages = {account_id: {"text": result["message"], "kind": "ok" if result["ok"] else "err"}}
    return _render(request, "partials/accounts.html", _context(open_id=account_id, messages=messages))


@router.post("/ui/accounts/{account_id}/delete", response_class=HTMLResponse)
def ui_delete(request: Request, account_id: int):
    if not _authenticated(request):
        return _to_login(request)
    accounts_service.delete(account_id)
    return _render(request, "partials/accounts.html", _context())


@router.get("/ui/accounts/{account_id}/records", response_class=HTMLResponse)
def ui_records(request: Request, account_id: int):
    if not _authenticated(request):
        return _to_login(request)
    account = db.get_account(account_id)
    if not account:
        return _render(request, "partials/records.html", _context())
    return _render(request, "partials/records.html",
                   _context(account=account, records=db.list_records(account_id, 30)))


@router.get("/ui/records/close", response_class=HTMLResponse)
def ui_records_close(request: Request):
    if not _authenticated(request):
        return _to_login(request)
    return _render(request, "partials/records.html", _context())

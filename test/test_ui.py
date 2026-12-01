"""网页测试。"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import auth, db
from app import config as cfg
from app.clock import local_now, to_local_iso
from app.crypto import encrypt_secret
from app.main import app


@pytest.fixture(autouse=True)
def _clean_accounts():
    for row in db.all_accounts_raw():
        db.delete_account(row["id"])
    yield
    for row in db.all_accounts_raw():
        db.delete_account(row["id"])


@pytest.fixture()
def client():
    for limiter in auth.limiters.values():
        limiter.reset()
    return TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50000))


def ui_login(client: TestClient) -> None:
    if not auth.auth_required():
        return
    response = client.post("/ui/login", data={"password": cfg.config.password})
    assert response.status_code == 204, response.text
    assert response.headers["hx-redirect"] == "/dashboard"


def make_account(username: str, **overrides) -> dict:
    now = to_local_iso(local_now(cfg.config.tz))
    row = {
        "csu_username": username, "password_enc": encrypt_secret("whatever"),
        "enabled": 1, "dkdz": "升华8栋", "created_at": now, "updated_at": now,
    }
    row.update(overrides)
    return db.insert_account(row)


def test_root_redirects_to_dashboard_without_password(client):
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/dashboard"

    html = client.get("/dashboard").text
    assert "账号列表" in html
    assert "/ui/logout" not in html


def test_login_page_shown_when_password_configured(client, monkeypatch):
    monkeypatch.setattr(cfg.config, "password", "secret")
    html = client.get("/").text
    assert "妙妙道具" in html
    assert 'name="password"' in html


def test_wrong_password_shows_message_inside_login_panel(client, monkeypatch):
    from bs4 import BeautifulSoup

    monkeypatch.setattr(cfg.config, "password", "secret")
    html = client.post("/ui/login", data={"password": "wrong"}).text
    soup = BeautifulSoup(html, "html.parser")
    panel = soup.select_one("#login-panel")
    assert panel is not None, "片段根节点应该是 #login-panel"
    assert panel.select_one("form#login-form") is not None
    assert "访问口令不正确" in panel.select_one("p.msg").get_text()
    assert 'hx-target="#login-panel"' in html


def test_login_flow_and_dashboard_with_password(client, monkeypatch):
    monkeypatch.setattr(cfg.config, "password", "secret")
    ui_login(client)
    html = client.get("/dashboard").text
    assert "账号列表" in html
    assert "还没有打卡账号" in html
    assert "/ui/logout" in html


def test_logout_clears_session(client, monkeypatch):
    monkeypatch.setattr(cfg.config, "password", "secret")
    ui_login(client)
    assert client.post("/ui/logout").status_code == 204
    assert client.get("/dashboard", follow_redirects=False).status_code == 303


def test_session_cookie_secure_follows_config(client, monkeypatch):
    monkeypatch.setattr(cfg.config, "password", "secret")

    monkeypatch.setattr(cfg.config, "cookie_secure", False)
    assert "Secure" not in client.post("/ui/login", data={"password": "secret"}).headers["set-cookie"]

    monkeypatch.setattr(cfg.config, "cookie_secure", True)
    assert "Secure" in client.post("/ui/login", data={"password": "secret"}).headers["set-cookie"]


def test_htmx_error_body_is_not_swapped(client):
    path = "/ui/accounts/abc/records"
    assert client.get(path, headers={"hx-request": "true"}).headers["hx-reswap"] == "none"
    assert "hx-reswap" not in client.get(path).headers


def test_fragments_require_session_when_password_set(client, monkeypatch):
    monkeypatch.setattr(cfg.config, "password", "secret")
    for path in ["/ui/accounts", "/ui/form"]:
        response = client.get(path, headers={"hx-request": "true"})
        assert response.status_code == 204, path
        assert response.headers["hx-redirect"] == "/"
    response = client.get("/ui/accounts", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/"


def test_accounts_fragment_lists_rows_with_manage_panel(client):
    account = make_account("977000001")

    html = client.get(f"/ui/accounts?open={account['id']}").text
    assert "977000001" in html
    assert "升华8栋" in html
    assert "立即打卡" in html
    assert "收起" in html

    collapsed = client.get("/ui/accounts").text
    assert "立即打卡" not in collapsed


@pytest.mark.parametrize(("status", "message", "classes"), [
    ("skipped", "今日已打卡", ["msg", "ok"]),
    ("no_task", "无打卡事项", ["msg"]),
])
def test_manual_checkin_message_style(client, monkeypatch, status, message, classes):
    from bs4 import BeautifulSoup

    account = make_account(f"977100{status}")
    monkeypatch.setattr("app.ui.run_checkin", lambda *_args: {
        "status": status, "message": message, "dksj": None,
    })

    html = client.post(f"/ui/accounts/{account['id']}/run").text
    node = BeautifulSoup(html, "html.parser").select_one(".actions-row .msg")
    assert node.get_text(strip=True) == message
    assert node.get("class") == classes


def test_account_form_asks_only_for_username_and_password(client):
    html = client.get("/ui/form").text
    assert 'name="csuUsername"' in html and 'name="password"' in html
    for gone in ("coords", "pick-here", "经纬度"):
        assert gone not in html


def test_add_account_form_rejects_missing_password(client):
    html = client.post("/ui/accounts", data={"csuUsername": "977000003"}).text
    assert "密码" in html


def test_toggle_flips_enabled(client):
    account = make_account("977000004")
    response = client.post(f"/ui/accounts/{account['id']}/toggle")
    assert db.get_account_by_id(account["id"])["enabled"] == 0
    assert 'class="actions-row"' not in response.text

    response = client.post(f"/ui/accounts/{account['id']}/toggle?open={account['id']}")
    assert db.get_account_by_id(account["id"])["enabled"] == 1
    assert 'class="actions-row"' in response.text

    other = make_account("977009999")
    response = client.post(f"/ui/accounts/{account['id']}/toggle?open={other['id']}")
    assert f"/ui/accounts/{other['id']}/run" in response.text
    assert f"/ui/accounts/{account['id']}/run" not in response.text


def test_edit_form_prefills_account(client):
    account = make_account("977000005")

    html = client.get(f"/ui/form?edit={account['id']}").text
    assert "编辑打卡账号" in html
    assert "977000005" in html
    assert "取消编辑" in html
    assert "升华8栋" not in html
    assert "楼栋" not in html


def test_records_fragment_shows_history(client):
    account = make_account("977000006")
    db.add_record(account["id"], to_local_iso(local_now(cfg.config.tz)), "schedule", "waiting",
                  "当前不可打卡：未到打卡时间")

    html = client.get(f"/ui/accounts/{account['id']}/records").text
    assert "977000006" in html
    assert "未到时间" in html
    assert "当前不可打卡" in html

    closed = client.get("/ui/records/close").text
    assert "hidden" in closed


def test_no_task_is_shown_without_error_style(client):
    account = make_account("977000009", enabled=0)
    now = to_local_iso(local_now(cfg.config.tz))
    db.update_account(account["id"], {"last_status": "no_task", "last_run_at": now,
                                      "last_message": "无打卡事项"})
    db.add_record(account["id"], now, "schedule", "no_task", "无打卡事项")

    html = client.get(f"/ui/accounts?open={account['id']}").text
    records = client.get(f"/ui/accounts/{account['id']}/records").text
    assert "无需打卡" in html
    assert "无需打卡" in records
    assert "无打卡事项" in records
    assert 'aria-checked="false"' in html


def test_delete_removes_account(client, monkeypatch):
    events = []
    monkeypatch.setattr("app.accounts.log_event",
                        lambda event, **fields: events.append((event, fields)))
    account = make_account("977000007")

    client.post(f"/ui/accounts/{account['id']}/delete")

    assert db.get_account_by_id(account["id"]) is None
    assert events == [("account.deleted", {"account_id": account["id"], "csu_username_tail": "0007"})]


def test_delete_missing_account_emits_no_event(client, monkeypatch):
    from app import accounts as accounts_service

    events = []
    monkeypatch.setattr("app.accounts.log_event",
                        lambda event, **fields: events.append((event, fields)))

    assert accounts_service.delete(999_999_999) is False
    assert events == [], "没删掉就不该记事件"


def test_manage_button_toggles_between_expand_and_collapse(client):
    account = make_account("977100001")

    collapsed = client.get("/ui/accounts").text
    assert f'hx-get="/ui/accounts?open={account["id"]}"' in collapsed
    assert re.search(r">\s*管理\s*<", collapsed)

    expanded = client.get(f"/ui/accounts?open={account['id']}").text
    assert 'hx-get="/ui/accounts?open="' in expanded
    assert re.search(r">\s*收起\s*<", expanded)


def test_toggle_account_records_audit_event(client, monkeypatch):
    events = []
    monkeypatch.setattr("app.log.log_event",
                        lambda event, **fields: events.append((event, fields)))
    account = make_account("977100002")

    response = client.post(f"/ui/accounts/{account['id']}/toggle")

    assert response.status_code == 200
    assert db.get_account_by_id(account["id"])["enabled"] == 0
    assert events == [("account.enabled_changed", {
        "account_id": account["id"],
        "csu_username_tail": "0002", "enabled": False, "source": "ui",
    })]


def test_address_has_its_own_column(client):
    make_account("977500001")

    account = db.list_accounts()[0]
    html = client.get(f"/ui/accounts?open={account['id']}").text
    header = re.search(r"<thead>(.*?)</thead>", html, re.DOTALL).group(1)
    assert header.count("<th>") == 7
    assert "<th>楼栋</th>" in header
    assert "下次执行" not in html, "排期是服务端自己的事，不给用户看"
    assert "坐标" not in html
    assert "112.936833" not in html

    row = next(r for r in re.findall(r'<tr class="account[^"]*">(.*?)</tr>', html, re.DOTALL)
               if account["csu_username"] in r)
    cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.DOTALL)
    assert cells[5].strip() == "升华8栋"
    empty = make_account("977500002", dkdz="")
    empty_html = client.get(f"/ui/accounts?open={empty['id']}").text
    empty_row = next(row for row in re.findall(r'<tr class="account[^"]*">(.*?)</tr>', empty_html, re.DOTALL)
                     if empty["csu_username"] in row)
    empty_cells = re.findall(r"<td[^>]*>(.*?)</td>", empty_row, re.DOTALL)
    assert empty_cells[5].strip() == "—"


def test_expanded_row_gets_is_open_class(client):
    account = make_account("977600001")

    collapsed = client.get("/ui/accounts").text
    assert '<tr class="account">' in collapsed
    assert "account is-open" not in collapsed

    expanded = client.get(f"/ui/accounts?open={account['id']}").text
    assert expanded.count('class="account is-open"') == 1
    assert expanded.index("account is-open") < expanded.index("actions-row")


def test_edit_and_records_jump_to_their_cards(client):
    make_account("255000123")

    account = db.list_accounts()[0]
    html = client.get(f"/ui/accounts?open={account['id']}").text
    assert 'hx-swap="outerHTML show:top showTarget:body"' in html
    assert 'hx-swap="outerHTML show:top showTarget:#records-card"' in html
    assert "show:window:top" not in html and "show:#records-card:top" not in html


def test_record_row_carries_both_timestamp_forms(client):
    account = make_account("255000456")
    db.add_record(account["id"], "2026-09-12T20:18:47", "schedule", "success", "打卡成功", "2026-09-12 20:18:47")

    html = client.get(f"/ui/accounts/{account['id']}/records").text
    assert '<span class="ts-full">2026-09-12 20:18</span>' in html
    assert '<span class="ts-short">09-12 20:18</span>' in html


def test_coords_hint_icon_and_link(client):
    html = client.get("/ui/form").text
    for gone in ("coords-hint", "lbs.amap.com", "坐标拾取器"):
        assert gone not in html


def test_form_labels_use_for_attribute(client):
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(client.get("/ui/form").text, "html.parser")
    labels = list(soup.find_all("label"))
    assert labels, "表单应当有带标签的输入框"
    for label in labels:
        assert label.find("input") is not None


def test_password_field_has_a_reveal_button(client):
    html = client.get("/ui/form").text
    assert 'name="password" type="password"' in html
    assert '<span class="secret">' in html
    assert 'data-reveal' in html and 'aria-pressed="false"' in html
    assert "/static/form.js" in client.get("/dashboard").text, "仪表盘要引入这段脚本"
    script = (Path(__file__).resolve().parent.parent / "app" / "static" / "form.js").read_text(encoding="utf-8")
    assert "addEventListener('click'" in script, "用事件委托，别直接绑按钮"
    assert "input.type = show ? 'text' : 'password'" in script

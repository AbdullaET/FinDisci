"""Signing in, sessions, CSRF and who may do what."""

import re

import pytest
from werkzeug.routing import IntegerConverter

from findisci.auth import LOCK_MINUTES, MAX_FAILED_LOGINS, AuthError, create_user
from findisci.extensions import db
from findisci.models import MoneyRule, User

from findisci.owner import acting_as

from .conftest import PASSWORDS, _fresh_g_per_request, count_everyones, make_app, sign_in

PUBLIC = {"auth.login", "static"}


def _concrete_urls(app):
    """Every route in the app with sample values for its parameters."""
    for rule in app.url_map.iter_rules():
        if rule.endpoint in PUBLIC:
            continue
        values = {}
        for name, converter in rule._converters.items():
            values[name] = 1 if isinstance(converter, IntegerConverter) else "x"
        url = rule.build(values)[1]
        for method in sorted(rule.methods - {"HEAD", "OPTIONS"}):
            yield rule.endpoint, method, url


# --- Deny by default ---------------------------------------------------------


def test_every_page_and_action_needs_sign_in(app, anon_client):
    checked = 0
    for endpoint, method, url in _concrete_urls(app):
        response = anon_client.open(url, method=method)
        assert response.status_code == 302, (endpoint, method, url)
        assert "/login" in response.headers["Location"], (endpoint, method, url)
        checked += 1
    assert checked > 30  # the whole app, not just a few pages


def test_signed_out_post_changes_nothing(app, anon_client):
    category_id = 1
    anon_client.post("/rules/add", data={"category_id": category_id, "limit": "4000"})
    assert count_everyones(MoneyRule) == 0


def test_sign_in_page_is_public(anon_client, users):
    page = anon_client.get("/login")
    assert page.status_code == 200
    assert b"Sign in" in page.data
    assert b"No one can sign in yet" not in page.data


def test_sign_in_page_explains_first_account(anon_client):
    page = anon_client.get("/login")
    assert b"No one can sign in yet" in page.data
    assert b"create-user" in page.data


def test_redirect_back_to_the_page_you_asked_for(anon_client, users):
    first = anon_client.get("/rules/")
    assert first.status_code == 302
    login_url = first.headers["Location"]
    assert "next=" in login_url
    response = anon_client.post(login_url, data={"username": "admin", "password": PASSWORDS["admin"]})
    assert response.headers["Location"] == "/rules/"


@pytest.mark.parametrize("target", ["https://evil.example/", "//evil.example/", "/\\evil.example",
                                    "javascript:alert(1)"])
def test_next_never_leaves_the_site(anon_client, users, target):
    response = anon_client.post("/login", query_string={"next": target},
                                data={"username": "admin", "password": PASSWORDS["admin"]})
    assert response.status_code == 302
    assert response.headers["Location"] == "/"


# --- Passwords and sign-in ---------------------------------------------------


def test_password_is_stored_hashed(app, users):
    user = User.query.filter_by(username="admin").one()
    assert user.password_hash.startswith("scrypt:")
    assert PASSWORDS["admin"] not in user.password_hash


@pytest.mark.parametrize("username,password", [("admin", "wrong-password"), ("nobody", "whatever-123")])
def test_wrong_details_get_the_same_answer(anon_client, users, username, password):
    response = anon_client.post("/login", data={"username": username, "password": password})
    assert response.status_code == 401
    assert "That username and password don&#39;t match." in response.get_data(as_text=True)
    assert anon_client.get("/").status_code == 302


def test_username_is_not_case_sensitive(anon_client, users):
    sign_in(anon_client, "ADMIN", PASSWORDS["admin"])
    assert anon_client.get("/").status_code == 200


def test_lockout_after_too_many_wrong_passwords(app, anon_client, users):
    for _ in range(MAX_FAILED_LOGINS):
        anon_client.post("/login", data={"username": "editor", "password": "wrong-password"})
    response = anon_client.post("/login", data={"username": "editor", "password": PASSWORDS["editor"]})
    assert response.status_code == 401
    assert "Too many wrong passwords" in response.get_data(as_text=True)
    assert f"{LOCK_MINUTES} minutes" in response.get_data(as_text=True)


def test_lock_ends_after_its_time(app, anon_client, users):
    from datetime import datetime, timedelta, timezone

    user = User.query.filter_by(username="editor").one()
    user.locked_until = datetime.now(timezone.utc) - timedelta(seconds=1)
    db.session.commit()
    sign_in(anon_client, "editor")


def test_switched_off_account_cannot_sign_in(app, anon_client, users):
    users["editor"].active = False
    db.session.commit()
    response = anon_client.post("/login", data={"username": "editor", "password": PASSWORDS["editor"]})
    assert response.status_code == 401
    assert "switched off" in response.get_data(as_text=True)


def test_sign_out_needs_post_and_ends_the_session(client):
    assert client.get("/logout").status_code == 405
    response = client.post("/logout")
    assert response.headers["Location"] == "/login"
    assert client.get("/").status_code == 302


def test_keep_me_signed_in_sets_a_lasting_cookie(app, users):
    browser = app.test_client()
    response = browser.post("/login", data={"username": "admin", "password": PASSWORDS["admin"],
                                            "remember": "on"})
    assert "Expires=" in response.headers["Set-Cookie"]
    other = app.test_client()
    response = other.post("/login", data={"username": "admin", "password": PASSWORDS["admin"]})
    assert "Expires=" not in response.headers["Set-Cookie"]


def test_sign_in_cookie_is_http_only_and_same_site(app, users):
    response = app.test_client().post("/login", data={"username": "admin", "password": PASSWORDS["admin"]})
    cookie = response.headers["Set-Cookie"]
    assert "HttpOnly" in cookie
    assert "SameSite=Lax" in cookie


def test_password_rules(app):
    with pytest.raises(AuthError):
        create_user("short", "123", "admin")
    with pytest.raises(AuthError):
        create_user("no spaces allowed", "long-enough-pass", "admin")
    with pytest.raises(AuthError):
        create_user("someone", "long-enough-pass", "superuser")


def test_changing_your_password_signs_out_other_devices(app, users):
    laptop = sign_in(app.test_client(), "editor")
    phone = sign_in(app.test_client(), "editor")
    response = laptop.post("/account/password", data={
        "current_password": PASSWORDS["editor"], "new_password": "a-brand-new-pass",
        "confirm_password": "a-brand-new-pass"})
    assert "Password changed" in laptop.get(response.headers["Location"]).get_data(as_text=True)
    assert laptop.get("/").status_code == 200
    assert phone.get("/").status_code == 302
    sign_in(app.test_client(), "editor", "a-brand-new-pass")


def test_changing_password_needs_the_current_one(app, editor_client):
    editor_client.post("/account/password", data={
        "current_password": "not-it-at-all", "new_password": "a-brand-new-pass",
        "confirm_password": "a-brand-new-pass"})
    sign_in(app.test_client(), "editor")  # old password still works


# --- Roles ---------------------------------------------------------------


@pytest.mark.parametrize("path", ["/", "/transactions/", "/rules/", "/reviews/", "/adviser/",
                                  "/nudges/", "/cooling-off/", "/categories/", "/goals/", "/import/",
                                  "/transactions/export", "/account"])
def test_viewer_can_read(viewer_client, path):
    assert viewer_client.get(path).status_code == 200


def test_viewer_sees_read_only_note(viewer_client):
    page = viewer_client.get("/rules/").get_data(as_text=True)
    assert "your account can't change anything" in page
    assert "data-read-only" in page


def test_viewer_cannot_change_anything(app, viewer_client):
    for endpoint, method, url in _concrete_urls(app):
        if method == "GET" or endpoint in {"auth.logout", "auth.change_password"}:
            continue
        response = viewer_client.open(url, method=method)
        assert response.status_code == 403, (endpoint, url)
    assert count_everyones(MoneyRule) == 0


def test_viewer_can_change_own_password_and_sign_out(app, viewer_client):
    viewer_client.post("/account/password", data={
        "current_password": PASSWORDS["viewer"], "new_password": "viewer-new-pass",
        "confirm_password": "viewer-new-pass"})
    sign_in(app.test_client(), "viewer", "viewer-new-pass")
    assert viewer_client.post("/logout").status_code == 302


def test_editor_can_change_data_but_not_users(editor_client, users):
    response = editor_client.post("/rules/add", data={"category_id": 1, "limit": "4000"})
    assert response.status_code == 302
    with acting_as(users["editor"]):
        assert MoneyRule.query.count() == 1
    assert editor_client.get("/users/").status_code == 403
    assert editor_client.post("/users/add", data={"username": "x", "password": "y"}).status_code == 403
    assert b"Users</a>" not in editor_client.get("/").data


def test_admin_sees_users_in_the_menu(client):
    assert b"bi-people" in client.get("/").data


# --- Managing users ----------------------------------------------------------


def test_admin_adds_a_user(app, client):
    response = client.post("/users/add", data={"username": "Spouse", "role": "viewer",
                                               "password": "spouse-pass-123",
                                               "confirm_password": "spouse-pass-123"})
    assert response.status_code == 302
    user = User.query.filter_by(username="spouse").one()
    assert user.role == "viewer"
    sign_in(app.test_client(), "spouse", "spouse-pass-123")
    assert "spouse" in client.get("/users/").get_data(as_text=True)


def test_add_user_refuses_duplicates_and_short_passwords(client):
    client.post("/users/add", data={"username": "editor", "role": "viewer",
                                    "password": "long-enough-1", "confirm_password": "long-enough-1"})
    client.post("/users/add", data={"username": "newbie", "role": "viewer",
                                    "password": "short", "confirm_password": "short"})
    client.post("/users/add", data={"username": "other", "role": "viewer",
                                    "password": "long-enough-1", "confirm_password": "different-11"})
    assert User.query.count() == 3


def test_role_change_signs_them_out(app, client, users):
    editor = sign_in(app.test_client(), "editor")
    client.post(f"/users/{users['editor'].id}/role", data={"role": "viewer"})
    assert db.session.get(User, users["editor"].id).role == "viewer"
    assert editor.get("/").status_code == 302


def test_cannot_remove_the_last_admin(client, users):
    client.post(f"/users/{users['admin'].id}/role", data={"role": "viewer"})
    assert db.session.get(User, users["admin"].id).role == "admin"


def test_can_demote_an_admin_when_another_remains(client, users):
    client.post(f"/users/{users['editor'].id}/role", data={"role": "admin"})
    client.post(f"/users/{users['editor'].id}/role", data={"role": "editor"})
    assert db.session.get(User, users["editor"].id).role == "editor"


def test_cannot_switch_yourself_off(client, users):
    client.post(f"/users/{users['admin'].id}/active", data={})
    assert db.session.get(User, users["admin"].id).active


def test_switching_someone_off_ends_their_session(app, client, users):
    viewer = sign_in(app.test_client(), "viewer")
    client.post(f"/users/{users['viewer'].id}/active", data={})
    assert not db.session.get(User, users["viewer"].id).active
    assert viewer.get("/").status_code == 302
    client.post(f"/users/{users['viewer'].id}/active", data={"active": "on"})
    sign_in(app.test_client(), "viewer")


def test_admin_resets_a_password(app, client, users):
    client.post(f"/users/{users['viewer'].id}/password",
                data={"password": "reset-pass-123", "confirm_password": "reset-pass-123"})
    sign_in(app.test_client(), "viewer", "reset-pass-123")


# --- CSRF and headers ------------------------------------------------------


@pytest.fixture
def csrf_app(tmp_path):
    from findisci.seed import seed_defaults

    app = make_app(tmp_path, WTF_CSRF_ENABLED=True)
    _fresh_g_per_request(app)
    with app.app_context():
        db.create_all()
        seed_defaults()
        create_user("admin", PASSWORDS["admin"], "admin")
        yield app
        db.session.remove()
        db.drop_all()


def _token(page) -> str:
    return re.search(r'name="csrf_token" value="([^"]+)"', page.get_data(as_text=True)).group(1)


def test_csrf_protects_sign_in_and_every_form(csrf_app):
    browser = csrf_app.test_client()
    refused = browser.post("/login", data={"username": "admin", "password": PASSWORDS["admin"]})
    assert refused.status_code == 400
    assert b"That form had expired" in refused.data

    token = _token(browser.get("/login"))
    signed_in = browser.post("/login", data={"username": "admin", "password": PASSWORDS["admin"],
                                             "csrf_token": token})
    assert signed_in.status_code == 302

    assert browser.post("/rules/add", data={"category_id": 1, "limit": "4000"}).status_code == 400
    assert count_everyones(MoneyRule) == 0
    token = _token(browser.get("/rules/"))
    assert browser.post("/rules/add", data={"category_id": 1, "limit": "4000",
                                            "csrf_token": token}).status_code == 302
    with acting_as(User.query.filter_by(username="admin").one()):
        assert MoneyRule.query.count() == 1


def test_every_post_form_carries_a_csrf_token(csrf_app):
    browser = csrf_app.test_client()
    token = _token(browser.get("/login"))
    browser.post("/login", data={"username": "admin", "password": PASSWORDS["admin"], "csrf_token": token})
    for path in ["/", "/transactions/", "/rules/", "/reviews/", "/adviser/", "/nudges/",
                 "/cooling-off/", "/categories/", "/goals/", "/import/", "/account", "/users/"]:
        page = browser.get(path).get_data(as_text=True)
        forms = re.findall(r'<form method="POST"[^>]*>(.*?)</form>', page, flags=re.S | re.I)
        for form in forms:
            assert 'name="csrf_token"' in form, path


def test_security_headers(client):
    response = client.get("/")
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Cache-Control"] == "no-store"


# --- Command line ------------------------------------------------------------


def test_cli_creates_lists_and_resets_users(app):
    runner = app.test_cli_runner()
    result = runner.invoke(args=["create-user", "abdu", "--password", "first-pass-123"])
    assert result.exit_code == 0, result.output
    assert User.query.filter_by(username="abdu").one().role == "admin"

    again = runner.invoke(args=["create-user", "abdu", "--password", "first-pass-123"])
    assert again.exit_code != 0
    assert "already" in again.output

    short = runner.invoke(args=["create-user", "x2y", "--password", "short"])
    assert short.exit_code != 0

    listing = runner.invoke(args=["list-users"])
    assert "abdu" in listing.output and "admin" in listing.output

    reset = runner.invoke(args=["set-password", "abdu", "--password", "second-pass-123"])
    assert reset.exit_code == 0, reset.output
    sign_in(app.test_client(), "abdu", "second-pass-123")


def test_cli_asks_for_the_password_without_echoing_it(app):
    result = app.test_cli_runner().invoke(args=["create-user", "abdu", "--role", "editor"],
                                          input="typed-pass-123\ntyped-pass-123\n")
    assert result.exit_code == 0, result.output
    assert "typed-pass-123" not in result.output
    assert User.query.filter_by(username="abdu").one().role == "editor"


def test_cli_and_scheduled_runs_need_no_sign_in(app):
    result = app.test_cli_runner().invoke(args=["scheduled-run", "--job", "nudges"])
    assert result.exit_code == 0, result.output

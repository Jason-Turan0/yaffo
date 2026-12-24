"""A sync's Account step and the option pickers that read the account.

- Sign in: the browser goes to the provider's page and comes back to Yaffo's
  loopback root (`/`, no path; see yaffo/lib/sync/oauth.py), which `sync_oauth_return`
  answers before the normal routes when the `state` names a sign-in Yaffo started.
  When the browser can't reach Yaffo that way, the device-code fallback shows a code
  to enter on the provider's site while the page polls.
- Key or password (`api_key`, `basic`): a form posts what the user entered (and a
  self-hosted server's address), Yaffo checks it with the provider's `check` call,
  and stores the connection only if it works (credentials.py).
- Account choice: connections are shared, so an existing account for the provider
  is offered (and preselected for a new sync).
- Pickers: `remote_folder` / `remote_collection` options list what's in the account
  by calling the adapter's `choices` hook live, with read grants only. A built-in
  adapter (the peer source) lists its choices in Python instead.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from flask import Flask, abort, jsonify, redirect, request, url_for
from flask_babel import gettext
from sqlalchemy.orm import Session

from yaffo.lib.db import db
from yaffo.lib.db.models import Automation
from yaffo.lib.db.repositories import automation_repository as repo
from yaffo.lib.db.repositories import service_builder_repository as services
from yaffo.lib.db.repositories import sync_repository
from yaffo.lib.logging_config import get_logger
from yaffo.lib.sync import access, connections, credentials, oauth, oauth1, setup
from yaffo.lib.sync.providers import InstanceUrlError, normalize_instance_url
from yaffo.lib.sync.adapters import LoadedAdapter
from yaffo.lib.sync.handlers import ChoicesUnavailable, HookContext
from yaffo.lib.sync.schemas import PASS_INCREMENTAL, SyncConfig
from yaffo.lib.sync.starlark_adapter import HookFailed, StarlarkSourceHandler, StarlarkTargetHandler
from yaffo.web.services import peer_transport, web_services

logger = get_logger(__name__)

MAX_CHOICES = 500
# A pending sign-in for a service builder's test account names the service with this
# prefix instead of an automation slug.
SERVICE_TEST_ACCOUNT = "service:"


@dataclass(frozen=True)
class AccountChoice:
    key: str
    label: str


@dataclass
class AccountView:
    """The Account step: which account the sync uses, and what's wrong with it."""
    provider_label: str
    connection_key: str | None
    label: str | None
    problem: str | None
    shared_with: int
    others: list[AccountChoice] = field(default_factory=list)
    device_code: bool = False
    # How this service signs in: oauth2 (in the browser), api_key, or basic.
    auth_kind: str = "oauth2"
    # A self-hosted service: the form asks for the server's address.
    instance: bool = False
    instance_url: str | None = None
    key_label: str = ""
    key_help: str = ""

    @property
    def uses_form(self) -> bool:
        """Signs in with a key or password typed here, not on the service's page."""
        return self.auth_kind in ("api_key", "basic")

    @property
    def done(self) -> bool:
        return self.connection_key is not None and self.problem is None

    @property
    def problem_text(self) -> str | None:
        return account_problem_text(self.problem, self.provider_label, self.label)


def account_problem_text(problem: str | None, provider_label: str, label: str | None) -> str | None:
    if problem == access.ACCOUNT_NEEDS_SIGN_IN:
        return gettext("%(service)s needs you to sign in to %(account)s again.", service=provider_label,
                       account=label or provider_label)
    if problem == access.ACCOUNT_NEEDS_SCOPES:
        return gettext("This sync needs more access to %(account)s than it has. Sign in again to allow it.",
                       account=label or provider_label)
    return None


def account_view(session: Session, automation: Automation, adapter: LoadedAdapter,
                 config: SyncConfig) -> AccountView | None:
    if not adapter.needs_connection or adapter.preset is None:
        return None
    connection = connections.get(session, config.connection_key)
    problem = access.account_problem(session, adapter, config) if config.connection_key else None
    shared = 0
    if connection is not None and config.connection_key:
        shared = len([i for i in connections.references(session, config.connection_key) if i != automation.id])
    others = [AccountChoice(key, c.account_label or c.account_id)
              for key, c in connections.find_for_provider(session, adapter.provider) if key != config.connection_key]
    preset = adapter.preset
    return AccountView(provider_label=preset.label,
                       connection_key=config.connection_key if connection is not None else None,
                       label=(connection.account_label or connection.account_id) if connection else None,
                       problem=problem, shared_with=shared, others=others,
                       device_code=preset.device_code_url is not None and preset.is_oauth2,
                       auth_kind=preset.auth_kind, instance=preset.instance,
                       instance_url=connection.instance.get("base_url") if connection is not None else None,
                       key_label=gettext(preset.key_label), key_help=gettext(preset.key_help) if preset.key_help else "")


def _require_sync(slug: str) -> Automation:
    automation = repo.get_by_slug(db.session, slug)
    if automation is None or not automation.is_sync:
        abort(404)
    return automation


def _sign_in_scopes(session: Session, adapter: LoadedAdapter, config: SyncConfig, fresh: bool) -> list[str]:
    assert adapter.preset is not None
    existing = None
    if not fresh:
        connection = connections.get(session, config.connection_key)
        existing = connection.scopes if connection is not None else None
    return oauth.requested_scopes(adapter.preset, adapter.scopes, existing)


def _server_port() -> int:
    try:
        return int(request.environ.get("SERVER_PORT") or request.host.rsplit(":", 1)[-1])
    except ValueError:
        return 80


def _back(automation: Automation, **params: str):
    return redirect(url_for("automations_show", slug=automation.slug, **params))


def _hook_ctx(config: SyncConfig, automation: Automation) -> HookContext:
    runtime = sync_repository.load_sync(automation).runtime
    return HookContext(options=config.options, state=runtime.state, run_id=None, pass_kind=PASS_INCREMENTAL,
                       preview=True, automation_id=automation.id)


def _choice_items(raw: Any) -> list[dict]:
    items = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not isinstance(item.get("label"), str):
            continue
        items.append({"id": item["id"], "label": item["label"][:200],
                      "has_children": bool(item.get("has_children")), "suggested": bool(item.get("suggested"))})
    return items[:MAX_CHOICES]


def _builtin_choices(adapter: LoadedAdapter, option: str, config: SyncConfig):
    """A built-in adapter's picker (the peer source's devices and shared scopes),
    listed by its Python handler. Nothing to sign in to; a reason it can't list is
    shown in the picker."""
    adapter.handler.connect(peer_transport())
    try:
        envelope = adapter.handler.choices(option, request.args.get("parent") or None,
                                           request.args.get("cursor") or None, config.options)
    except ChoicesUnavailable as e:
        return jsonify({"error": str(e)})
    next_cursor = envelope.get("next_cursor")
    return jsonify({"items": _choice_items(envelope.get("items")),
                    "next_cursor": next_cursor if isinstance(next_cursor, str) else None})


def init_sync_account_routes(app: Flask) -> None:
    @app.before_request
    def sync_oauth_return():
        """The loopback return address of a browser sign-in is Yaffo's bare root. An
        OAuth 2 sign-in comes back with the `state` Yaffo sent; an OAuth 1 sign-in with
        its request token (`oauth_token`), which is the pending sign-in's id."""
        if request.path != "/" or request.method != "GET":
            return None
        state = request.args.get("state")
        request_token = request.args.get("oauth_token")
        pending = oauth.pending_sign_in(db.session, web_services().secrets, state) if state else \
            oauth1.pending_sign_in(db.session, web_services().secrets, request_token) if request_token else None
        if pending is None:
            return None
        return_to = pending.return_to
        try:
            if state:
                signed_in = oauth.finish_sign_in(db.session, web_services().secrets, state, request.args.to_dict(), http=access.make_http())
            else:
                signed_in = oauth1.finish_sign_in(db.session, web_services().secrets, request.args.to_dict(), http=access.make_http())
        except oauth.SignInError as e:
            logger.warning(f"sign-in failed: {e.code} {e}")
            joiner = "&" if "?" in return_to else "?"
            return redirect(f"{return_to}{joiner}sync_error=sign_in_failed")
        logger.info(f"browser sign-in completed: {signed_in.connection_key}")
        marker = signed_in.automation_slug or ""
        if marker.startswith(SERVICE_TEST_ACCOUNT):
            # The service builder's test account (sync_services.TEST_ACCOUNT_MARKER).
            service = services.get_service(db.session, marker[len(SERVICE_TEST_ACCOUNT):])
            if service is not None:
                service.test_connection_key = signed_in.connection_key
                db.session.commit()
        elif signed_in.automation_slug:
            automation = repo.get_by_slug(db.session, signed_in.automation_slug)
            if automation is not None and automation.is_sync:
                try:
                    setup.set_connection(db.session, web_services().secrets, automation, signed_in.connection_key)
                except ValueError:
                    pass
        return redirect(signed_in.return_to)

    @app.route("/utilities/automations/<slug>/sync/sign-in", methods=["POST"])
    def sync_sign_in(slug: str):
        automation = _require_sync(slug)
        adapter = setup.adapter_of(db.session, automation)
        config = sync_repository.load_sync(automation).config
        if adapter.preset is None or not adapter.preset.is_oauth:
            abort(400)
        return_to = request.host_url.rstrip("/") + url_for("automations_show", slug=automation.slug)
        if not adapter.preset.is_oauth2:
            try:
                return redirect(oauth1.begin_sign_in(db.session, web_services().secrets, adapter.preset, _server_port(), return_to,
                                                     automation.slug, http=access.make_http()))
            except oauth.SignInError as e:
                logger.warning(f"OAuth 1 sign-in for '{automation.slug}' didn't start: {e.code} {e}")
                return _back(automation, sync_error=e.code if e.code == "app_missing" else "sign_in_failed")
        fresh = request.form.get("fresh") == "1"
        scopes = _sign_in_scopes(db.session, adapter, config, fresh)
        url = oauth.begin_sign_in(db.session, web_services().secrets, adapter.preset, scopes, _server_port(), return_to, automation.slug)
        return redirect(url)

    @app.route("/utilities/automations/<slug>/sync/credentials", methods=["POST"])
    def sync_sign_in_with_secret(slug: str):
        """Sign in with a key or a password (and a self-hosted server's address):
        checked with the service before it's stored."""
        automation = _require_sync(slug)
        adapter = setup.adapter_of(db.session, automation)
        provider = adapter.preset
        if provider is None or provider.is_oauth:
            abort(400)
        instance = None
        if provider.instance:
            try:
                instance = {"base_url": normalize_instance_url(request.form.get("base_url") or "",
                                                               allow_http=request.form.get("allow_http") == "1")}
            except InstanceUrlError as e:
                return _back(automation, sync_error=e.code)
        try:
            secret = credentials.secret_from_form(provider, request.form)
            key = credentials.sign_in_with_secret(db.session, web_services().secrets, provider, secret, instance, http=access.make_http())
        except oauth.SignInError as e:
            logger.warning(f"{provider.key} sign-in for '{automation.slug}' failed: {e.code} {e}")
            return _back(automation, sync_error=e.code)
        logger.info(f"{provider.key} sign-in completed: {key} for '{automation.slug}'")
        setup.set_connection(db.session, web_services().secrets, automation, key)
        return _back(automation)

    @app.route("/utilities/automations/<slug>/sync/device-code", methods=["POST"])
    def sync_device_code(slug: str):
        automation = _require_sync(slug)
        adapter = setup.adapter_of(db.session, automation)
        config = sync_repository.load_sync(automation).config
        if adapter.preset is None or not adapter.preset.is_oauth2:
            abort(400)
        scopes = _sign_in_scopes(db.session, adapter, config, request.form.get("fresh") == "1")
        try:
            handle, pending = oauth.begin_device_code(db.session, web_services().secrets, adapter.preset, scopes, automation.slug,
                                                      http=access.make_http())
        except oauth.SignInError as e:
            logger.warning(f"device-code sign-in failed to start: {e.code} {e}")
            return jsonify({"error": gettext("%(service)s didn't start the sign-in. Try again.",
                                             service=adapter.preset.label)}), 502
        return jsonify({"handle": handle, "user_code": pending.user_code,
                        "verification_uri": pending.verification_uri, "interval": pending.interval})

    @app.route("/utilities/automations/<slug>/sync/device-code/poll", methods=["POST"])
    def sync_device_code_poll(slug: str):
        automation = _require_sync(slug)
        handle = request.form.get("handle") or (request.get_json(silent=True) or {}).get("handle") or ""
        try:
            status, signed_in = oauth.poll_device_code(db.session, web_services().secrets, handle, http=access.make_http())
        except oauth.SignInError as e:
            logger.warning(f"device-code sign-in for '{automation.slug}' failed: {e.code} {e}")
            text = (gettext("The code expired. Start again.") if e.code == "expired_token"
                    else gettext("The sign-in was refused."))
            return jsonify({"status": "failed", "error": text})
        if status == oauth.DEVICE_DONE and signed_in is not None:
            logger.info(f"device-code sign-in completed: {signed_in.connection_key} for '{automation.slug}'")
            setup.set_connection(db.session, web_services().secrets, automation, signed_in.connection_key)
            return jsonify({"status": "done"})
        return jsonify({"status": "pending"})

    @app.route("/utilities/automations/<slug>/sync/account", methods=["POST"])
    def sync_use_account(slug: str):
        automation = _require_sync(slug)
        key = request.form.get("connection_key") or ""
        try:
            setup.set_connection(db.session, web_services().secrets, automation, key)
        except ValueError:
            return _back(automation, sync_error="account_unknown")
        return _back(automation)

    @app.route("/utilities/automations/<slug>/sync/choices", methods=["GET"])
    def sync_choices(slug: str):
        """One level of an option picker: the folders (or albums) under `parent`."""
        automation = _require_sync(slug)
        adapter = setup.adapter_of(db.session, automation)
        config = sync_repository.load_sync(automation).config
        option = request.args.get("option") or ""
        spec = adapter.options.get(option)
        if spec is None or not spec["type"].startswith("remote_") or not adapter.has_choices:
            abort(404)
        if adapter.is_builtin:
            return _builtin_choices(adapter, option, config)
        if access.account_problem(db.session, adapter, config):
            return jsonify({"error": gettext("Sign in first.")}), 409
        client = access.attach(db.session, web_services().secrets, adapter, config, read_only=True)
        handler = adapter.handler
        assert isinstance(handler, (StarlarkSourceHandler, StarlarkTargetHandler)) and client is not None
        try:
            envelope = handler.choices(option, request.args.get("parent") or None, request.args.get("cursor") or None,
                                       _hook_ctx(config, automation))
        except HookFailed as e:
            logger.warning(f"choices for '{automation.slug}' failed: {e}")
            return jsonify({"error": gettext("Couldn't list what's in %(service)s.",
                                             service=adapter.preset.label if adapter.preset else "")}), 502
        if client.auth_failed or (envelope.get("error") or {}).get("code") == "auth":
            return jsonify({"error": gettext("Sign in again first.")}), 409
        if envelope.get("error"):
            code = envelope["error"].get("code")
            text = (gettext("That folder no longer exists.") if code == "not_found"
                    else gettext("%(service)s didn't answer. Try again.",
                                 service=adapter.preset.label if adapter.preset else ""))
            return jsonify({"error": text}), 502
        next_cursor = envelope.get("next_cursor")
        return jsonify({"items": _choice_items(envelope.get("items")),
                        "next_cursor": next_cursor if isinstance(next_cursor, str) else None})

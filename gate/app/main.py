"""The gate application: the design doc §6 responsibilities and nothing else.

  1. POST /session   -- verify a Firebase ID token, mint a `__session` cookie.
  2. The allowlist   -- Firestore members/{email}, id lowercased; `role: owner`
                        gates share management.
  3. GET /p/{path}   -- verify the session, then stream from the private bucket.
  4. Share links     -- POST/GET /share and DELETE /share/{token} (owner only,
                        origin-checked where state changes) mint, list and revoke
                        a bounded grant for one item; GET /s/{token}/{path} serves
                        that item's `_doc/` files with no session, resolving the
                        path inside the token's item prefix only (SEAM-S1..S3).

Two properties are worth stating up front, because both are easy to break
without any test going red (ADR-0004):

  * The session cookie is named `__session`. Firebase Hosting strips every
    other cookie on a Cloud Run rewrite, so any other name produces a gate that
    passes direct tests and fails only through Hosting.
  * The Cloud Run invoker is `allUsers`, deliberately: authorisation is
    application-level. Nothing below reads a header, hostname or path shape
    that only Hosting adds, so every check holds on a direct *.run.app request
    exactly as it does through the CDN.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sys
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.datastructures import QueryParams
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import pages
from .access import (
    AccessMap,
    BucketCatalogStore,
    FirestoreAccessPolicyStore,
    RuntimeAccessMap,
    visible_listings,
)
from .admin import (
    AdminError,
    AdminStore,
    FirestoreAdminStore,
    parse_publish_status,
)
from .annotations import (
    ANNOTATION_INTENTS,
    DEFAULT_INTENT,
    MAX_COMMENT_CHARS,
    MAX_CONTEXT_CHARS,
    MAX_EXACT_CHARS,
    MAX_TAG_CHARS,
    MAX_TAGS,
    POSITION_SELECTOR_TYPE,
    QUOTE_SELECTOR_TYPE,
    Annotation,
    AnnotationStore,
    FirestoreAnnotationStore,
    TextPositionSelector,
    TextQuoteSelector,
    new_annotation_id,
)
from .auth import FirebaseTokenVerifier, Principal, TokenRejected, TokenVerifier
from .calendar import (
    BucketCalendarStore,
    CalendarEvent,
    CalendarSource,
    FirestoreCalendarEventStore,
    OwnerCalendarStore,
)
from .config import ALLOWED_ORIGINS_VAR, SESSION_COOKIE_NAME, Settings, load_settings, parse_origin
from .invites import (
    GmailInviteSender,
    InviteContent,
    InviteRateLimiter,
    InviteResult,
    InviteSender,
    project_titles,
    safe_email,
)
from .members import FirestoreMemberDirectory, MemberDirectory, MemberProfile, normalise_email
from .notes_sync import (
    ExportEntry,
    FirestoreExportQueue,
    NotesSync,
    RealGitHubAppClient,
    SecretManagerRestProvider,
    parse_routing,
    sanitize_error,
)
from .serve import (
    INDEX_DOCUMENT,
    GcsObjectStore,
    ObjectStore,
    UnsafePath,
    safe_object_path,
    safe_prefix,
)
from .shares import (
    MAX_SHARE_DAYS,
    MIN_SHARE_DAYS,
    FirestoreShareStore,
    Share,
    ShareStore,
    expiry_from_days,
    mint_token,
)

logger = logging.getLogger("gate")


def _configure_logging() -> str:
    """Give the gate's logger somewhere to actually write.

    WITHOUT THIS, EVERY logger CALL IN THIS FILE IS DISCARDED IN PRODUCTION.
    `logging.getLogger("gate")` creates a logger with no handler; under uvicorn
    the root logger sits at WARNING with no handler either, so INFO records go
    nowhere. Uvicorn's own access lines still appear -- it configures its own
    loggers -- which makes the gate look like it is logging when it is not.

    That was true for four revisions and 48 hours: not one `event=` line ever
    reached Cloud Logging, so both log-based metrics in infra/monitoring.tf were
    dead on arrival and the sign-in alert could never have fired. It was invisible
    because the tests use pytest's caplog, which attaches its OWN handler and
    forces propagation -- the harness supplied the very thing production lacked.
    tests/test_logging_config.py asserts against stdout instead, for that reason.

    A plain StreamHandler to stdout, deliberately, and NOT CloudLoggingHandler:
    Cloud Run already ships stdout to Cloud Logging as `textPayload`, which is
    what the metric filters match. CloudLoggingHandler would write `jsonPayload`
    instead and silently empty those same metrics -- trading one invisible
    failure for another.

    Returns the handler name so the caller can say which one it chose; silent
    degradation should be readable from the boot logs.
    """
    if any(getattr(h, "_hub_gate_handler", False) for h in logger.handlers):
        return "already-configured"

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s %(message)s"))
    # Marked so repeated create_app() calls -- every test builds one -- do not
    # stack duplicate handlers and multiply every line.
    handler._hub_gate_handler = True  # type: ignore[attr-defined]
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    # uvicorn's root handler would otherwise print every line a second time.
    logger.propagate = False
    return "StreamHandler(stdout)"


# The exact value §6 and the roadmap require. Firebase Hosting marks rewrite
# responses private by default and its CDN caches a gate response only if the
# gate itself sends `public` or `s-maxage` (ADR-0004), so this string -- and the
# middleware that applies it unconditionally -- is the whole defence.
PRIVATE_CACHE_CONTROL = "private, no-store"

# The session cookie's attributes, defined ONCE and used by both the mint path
# and the sign-out path.
#
# WHY IT IS A SHARED CONSTANT. A browser keys a cookie on name, domain and path,
# so a `Set-Cookie` that clears `__session` at a different Path -- or that omits
# Secure, HttpOnly or SameSite -- can be stored as a SECOND cookie and leave the
# original in place. The member is told they signed out, the gate logs that they
# did, and the 14-day session is still there. Nothing observable goes wrong.
# Sharing one definition makes the two headers identical by construction;
# tests/test_signout.py still parses both and compares them, because a shared
# constant is a reason to believe, not a proof.
SESSION_COOKIE_ATTRS = {
    "path": "/",
    "httponly": True,
    "secure": True,
    "samesite": "lax",
}

# An ID token is a JWT of a few kilobytes. Anything larger is not a sign-in
# attempt, and reading it would be work done on behalf of an anonymous caller.
MAX_SESSION_BODY_BYTES = 8192

# A mint body is four short fields. The cap is the same discipline as /session:
# an anonymous caller must never make the gate read an arbitrary amount.
MAX_SHARE_BODY_BYTES = 4096

# An admin write is a small JSON object. Same discipline as the share body.
MAX_ADMIN_BODY_BYTES = 16384

# The public repository the sync status links back to. Not private content.
REPOSITORY_SLUG = "djjay0131/website"

# An annotation body carries a quote (up to 2000 chars), context (2 x 64), a
# comment (up to 5000) and tags (10 x 40), plus JSON overhead. The cap is large
# enough for the largest valid note and small enough that an authenticated
# caller cannot make the gate read an arbitrary amount.
MAX_ANNOTATION_BODY_BYTES = 16384

# How much of an annotation id a log line or list may reveal (mirrors shares).
ANNOTATION_ID_CHARS = 12

# An annotation id is server-minted URL-safe base64. The DELETE route receives
# it as a CLIENT-SUPPLIED path segment, so the charset is validated BEFORE the
# value can reach any log line: a member who requests
# `/annotations/event=deny` must not be able to put the gate's own `event=`
# grammar (or a `%0a` newline) into a log line and forge the `hub-gate-denials`
# metric or an entire log entry (Red Team Wave 6 RT6-08a/08b). The same charset
# `secrets.token_urlsafe` emits. Anchored with `\A`/`\Z`, NOT `^`/`$`: Python's
# `$` also matches immediately before a single trailing newline, so `abc%0a`
# would pass a `^...$` pattern and still reach the log line (Red Team R2-01).
_ANNOTATION_ID_PATTERN = re.compile(r"\A[A-Za-z0-9_-]{1,64}\Z")

# The notes-export background loop's poll interval (ADR-0022 D18). Small enough
# that a 30-60s debounce fires promptly while the instance is warm.
NOTES_SYNC_POLL_SECONDS = 15

# How much of a token a list response may reveal. A prefix is enough to tell two
# rows apart in owner UI and is not enough to reconstruct the credential; the
# full token is returned exactly once, from the mint that created it.
SHARE_ID_CHARS = 12

# Client event ingestion. Smaller than a session body on purpose: this endpoint
# is UNAUTHENTICATED, because the failures worth capturing happen before a
# session exists, so these caps are the only thing standing between it and
# anyone who finds it.
MAX_CLIENT_EVENT_BODY_BYTES = 4096
MAX_CLIENT_EVENTS_PER_BATCH = 20
# Field values are truncated, not rejected: a too-long value should cost the
# detail, not the whole event.
MAX_CLIENT_FIELD_CHARS = 200
# Allowlist, matched case-insensitively as a substring. The browser scrubs too;
# this is the copy that cannot be bypassed by editing the page.
CLIENT_EVENT_REDACT = ("password", "token", "secret", "email", "code", "cookie", "auth")

# The gate's OWN log grammar, which no client-supplied string may contain (#54).
#
# Both log-based metrics in infra/monitoring.tf match a SUBSTRING of textPayload
# anywhere in the line -- `textPayload:"event=deny"` and
# `textPayload:"event=client_signin_failed"`. So an anonymous caller who puts a
# metric's trigger inside an ordinary field value makes that metric count an
# event that never happened. Demonstrated against production: a `note=event=deny`
# field made the denials metric count a denial from an endpoint that performs no
# authorisation at all.
#
# _clean_client_value() is NOT at fault and is unchanged: it correctly stops
# NEWLINE injection, so no caller can forge a separate LINE. This is the narrower
# hole -- the grammar INSIDE one line -- and this is where it closes.
CLIENT_EVENT_GRAMMAR = "event="
# Replaced rather than deleted, with a spelling no metric filter matches, so the
# operator can still read what was attempted. `event=deny` becomes `event-deny`.
CLIENT_EVENT_GRAMMAR_NEUTRALISED = "event-"


@dataclass
class Dependencies:
    """Everything the request handlers need, injectable for testing.

    The three collaborators are Protocols (see auth, members, serve) so the
    whole suite runs against in-memory fakes. There are no cloud credentials in
    the development environment and none may be created.
    """

    settings: Settings
    verifier: TokenVerifier
    members: MemberDirectory
    store: ObjectStore
    shares: ShareStore
    annotations: AnnotationStore
    # The per-item access policy (ADR-0025, D24-B). The rule comes from
    # Firestore at request time; the object -> item map comes from the private
    # bucket. Injected as a static double by the tests.
    access: AccessMap
    # D26 / ADR-0027: satellite deadlines (private bucket) merged with
    # owner-managed Firestore events. None means that source contributes
    # nothing; no route treats None as "allow everything".
    calendar: CalendarSource | None = None
    calendar_events: OwnerCalendarStore | None = None
    # The notes export (ADR-0022/D18). None when unconfigured, so a dormant gate
    # behaves exactly as before and makes no GitHub call.
    notes_sync: NotesSync | None = None
    # D32 / ADR-0029: owner administration. None leaves every /admin/* route
    # closed (503) rather than open; production always wires it.
    admin: AdminStore | None = None
    # D34 / ADR-0031: invitation email. None is a supported state: the gate
    # records `disabled` and sends nothing until the owner configures a sender.
    invites: InviteSender | None = None
    # Optional per-process burst brake; create_app supplies a default. The
    # durable limit is the member document's cooldown.
    invite_limiter: InviteRateLimiter | None = None


def _export_entries(rows: object) -> list[ExportEntry]:
    """Map stored annotations (incl. tombstones) to the exporter's view."""
    return [
        ExportEntry(
            intent=annotation.intent,
            quote=annotation.quote,
            comment=annotation.comment,
            member=annotation.member,
            created=annotation.created,
            deleted=annotation.deleted,
            deleted_at=annotation.deleted_at,
        )
        for annotation in rows  # type: ignore[union-attr]
    ]


def build_dependencies(settings: Settings | None = None) -> Dependencies:
    """Production wiring: Firebase Admin, Firestore, the private bucket."""
    resolved = settings or load_settings()
    annotations = FirestoreAnnotationStore(
        collection=resolved.annotations_collection, project_id=resolved.project_id
    )
    notes_sync: NotesSync | None = None
    if resolved.notes_export_enabled and resolved.notes_app_id and resolved.notes_installation_id:
        # Configured only after the owner's two hard stops (ADR-0022 D18); a
        # malformed routing string fails startup loudly rather than silently
        # exporting to the wrong place.
        notes_sync = NotesSync(
            queue=FirestoreExportQueue(project_id=resolved.project_id),
            github=RealGitHubAppClient(
                app_id=resolved.notes_app_id,
                installation_id=resolved.notes_installation_id,
                secret_provider=SecretManagerRestProvider(resolved.project_id or ""),
                secret_name=resolved.notes_secret_name,
            ),
            routing=parse_routing(resolved.notes_routing),
            entries_for_item=lambda section, source, slug: _export_entries(
                annotations.all_for_item(section, source, slug)
            ),
            canonical_origin=resolved.notes_canonical_origin,
            enabled=True,
            debounce=resolved.notes_debounce_seconds,
        )
    store = GcsObjectStore(resolved.private_bucket)
    invites: InviteSender | None = None
    if resolved.invite_enabled and resolved.invite_from and resolved.project_id:
        invites = GmailInviteSender(
            secret_name=resolved.invite_secret_name,
            from_email=resolved.invite_from,
            from_name=resolved.invite_from_name,
            secret_reader=SecretManagerRestProvider(resolved.project_id),
        )
    return Dependencies(
        settings=resolved,
        verifier=FirebaseTokenVerifier(project_id=resolved.project_id),
        members=FirestoreMemberDirectory(
            collection=resolved.members_collection, project_id=resolved.project_id
        ),
        store=store,
        shares=FirestoreShareStore(collection=resolved.shares_collection, project_id=resolved.project_id),
        annotations=annotations,
        access=RuntimeAccessMap(
            policy_source=FirestoreAccessPolicyStore(
                collection=resolved.access_policy_collection,
                document=resolved.access_policy_document,
                project_id=resolved.project_id,
                cache_seconds=resolved.access_policy_cache_seconds,
            ),
            catalog_source=BucketCatalogStore(
                store,
                resolved.catalog_object,
                cache_seconds=resolved.catalog_cache_seconds,
            ),
        ),
        calendar=BucketCalendarStore(
            store,
            resolved.calendar_object,
            cache_seconds=resolved.calendar_cache_seconds,
        ),
        calendar_events=FirestoreCalendarEventStore(
            collection=resolved.calendar_events_collection,
            project_id=resolved.project_id,
            cache_seconds=resolved.calendar_cache_seconds,
        ),
        notes_sync=notes_sync,
        admin=FirestoreAdminStore(
            project_id=resolved.project_id,
            members_collection=resolved.members_collection,
            policy_collection=resolved.access_policy_collection,
            policy_document=resolved.access_policy_document,
        ),
        invites=invites,
    )


def _html(body: str, status_code: int) -> HTMLResponse:
    return HTMLResponse(content=body, status_code=status_code)


def _clean_client_value(value: object) -> str:
    """Flatten an untrusted client value into something safe to put in a log line.

    Anything a browser sends can contain newlines, control characters or a
    megabyte of text. A log line is a single line, and a caller that can inject
    newlines can forge log entries -- so this strips them rather than escaping
    them, and truncates.
    """
    text = value if isinstance(value, str) else repr(value)
    text = "".join(ch for ch in text if ch.isprintable())
    text = text.replace(" ", "_")
    return text[:MAX_CLIENT_FIELD_CHARS]


def _neutralise_grammar(text: str) -> tuple[str, int]:
    """Take the gate's own `event=` grammar out of a client string; count the hits.

    Returns the neutralised text and how many occurrences were found, because the
    count is the thing an operator needs: a single stray value in a browser error
    message is noise, and a sustained stream of them is someone working on the
    metrics. The caller emits it as a field.
    """
    hits = text.lower().count(CLIENT_EVENT_GRAMMAR)
    if not hits:
        return text, 0
    # Case-insensitive and in one pass, so `EVENT=` cannot survive by spelling.
    return re.sub(
        re.escape(CLIENT_EVENT_GRAMMAR),
        CLIENT_EVENT_GRAMMAR_NEUTRALISED,
        text,
        flags=re.IGNORECASE,
    ), hits


def _log_path(name: str, settings: Settings) -> str:
    """Render an object path for a log line, or nothing.

    An object path under /p/** IS a private slug. Cloud Logging is readable by
    anyone holding project-level log access, which is a wider audience than the
    allowlist, so paths stay out of logs unless someone deliberately turns them
    on (GATE_LOG_OBJECT_PATHS).
    """
    return f" object={name}" if settings.log_object_paths else ""


def create_app(dependencies: Dependencies | None = None) -> FastAPI:
    _chosen = _configure_logging()

    deps = dependencies or build_dependencies()

    # D34 / ADR-0031. The limiter is per process; the member document's
    # cooldown is the durable limit across Cloud Run instances.
    invite_limiter = deps.invite_limiter or InviteRateLimiter(
        max_events=deps.settings.invite_rate_limit,
        window_seconds=60,
    )
    if deps.settings.invite_enabled and deps.invites is None:
        logger.error("event=misconfigured setting=GATE_INVITE_ENABLED effect=invites_disabled")

    # The accepted-origin set, named in the boot log. These are public hostnames
    # -- the site's domain and a *.run.app URL anyone can reach (ADR-0004) -- not
    # secrets, and printing them is what makes a typo in Terraform visible as a
    # missing entry rather than as a sign-out that 403s for reasons nobody can
    # reconstruct three weeks later.
    if deps.settings.allowed_origins:
        logger.info(
            "event=boot logging=%s allowed_origins=%s",
            _chosen,
            ",".join(sorted(deps.settings.allowed_origins)),
        )
    else:
        logger.info("event=boot logging=%s allowed_origins=none", _chosen)
        logger.error(
            "event=misconfigured setting=%s effect=signout_refuses_every_request",
            ALLOWED_ORIGINS_VAR,
        )

    # The notes-export background loop (ADR-0022 D18). Started only when the
    # subsystem is configured, and only under a real ASGI lifespan -- the tests
    # drive `drain` directly, so nothing races them.
    @asynccontextmanager
    async def lifespan(_app: FastAPI):  # type: ignore[no-untyped-def]
        task = asyncio.create_task(_notes_sync_loop(deps)) if _notes_sync_configured(deps) else None
        try:
            yield
        finally:
            if task is not None:
                task.cancel()

    # No /docs, /redoc or /openapi.json. The service is reachable by anyone at
    # its *.run.app URL, and a schema document would publish the shape of the
    # private routes to callers who are refused everything else.
    app = FastAPI(
        title="hub-gate",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.dependencies = deps

    # ---------------------------------------------------------------------
    # Headers. Applied to EVERY response -- success, refusal and error alike,
    # and after the route has run, so a framework or file-serving default
    # cannot leave a cacheable header behind (ADR-0004's stated risk).
    # ---------------------------------------------------------------------
    @app.middleware("http")
    async def security_headers(request: Request, call_next):  # type: ignore[no-untyped-def]
        response = await call_next(request)
        response.headers["Cache-Control"] = PRIVATE_CACHE_CONTROL
        response.headers["Vary"] = "Cookie"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        # D23 (owner, 2026-10-19): the private pages already carry a `robots`
        # META noindex, but a crawler that fetches a non-HTML private response
        # (a PDF, a served payload document, a share asset) never sees a meta
        # tag. Send the header on EVERY gate response, like Cache-Control:
        # refused, missing, served and gate-control responses alike are never
        # indexable. `nofollow` also stops a crawler following links it somehow
        # obtains from a private document.
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
        # The ONE deliberate exception to DENY (AN-CAP 3 / AN-GUARD-8). The
        # capture island reads the selection from the item payload iframe at
        # `/p/_payload/<source>/<path>`, same origin as the frame, so a served
        # private payload document must be frameable by that same origin; every
        # other response stays DENY. The decision is made on the SERVED object
        # name -- set by serve_private only on a 200 -- so a 404, a denial or a
        # miss keeps DENY. `served_object_name` is absent on every non-/p route.
        served = getattr(request.state, "served_object_name", None)
        share_view = getattr(request.state, "share_view", False)
        if share_view or (
            isinstance(served, str) and _is_payload_object(served, deps.settings.private_prefix)
        ):
            # A share's PDF/HTML wrapper frames only its own token root, and a
            # private payload document is framed only by the capture island on
            # the same origin. Every other response stays DENY.
            response.headers["X-Frame-Options"] = "SAMEORIGIN"
        else:
            response.headers["X-Frame-Options"] = "DENY"
        return response

    # ---------------------------------------------------------------------
    # Error handling. Every body below is static. None echoes the request
    # path, the request body or an exception message: a private slug must not
    # appear in anything the gate returns to a caller it has just refused.
    # ---------------------------------------------------------------------
    @app.exception_handler(StarletteHTTPException)
    async def http_exception(request: Request, exc: StarletteHTTPException) -> Response:
        # Unknown routes and wrong methods land here. They are told the same
        # thing a member is told about a missing object.
        status = exc.status_code if exc.status_code >= 400 else 404
        return _html(pages.not_found(deps.settings.site_origin), status)

    @app.exception_handler(RequestValidationError)
    async def validation_exception(request: Request, exc: RequestValidationError) -> Response:
        # FastAPI's default 422 body includes the offending input, which for
        # POST /session would be an ID token. Replaced wholesale.
        logger.info("event=reject reason=malformed_request")
        return JSONResponse({"status": "invalid_request"}, status_code=400)

    @app.exception_handler(Exception)
    async def unhandled_exception(request: Request, exc: Exception) -> Response:
        # Logged server-side with its traceback; the caller gets none of it.
        logger.exception("event=error reason=unhandled")
        return _html(pages.server_error(deps.settings.site_origin), 500)

    # ---------------------------------------------------------------------
    # Responsibility 1: sessions.
    # ---------------------------------------------------------------------
    @app.post("/session")
    async def create_session(request: Request) -> Response:
        declared = request.headers.get("content-length")
        if declared is not None and declared.isdigit() and int(declared) > MAX_SESSION_BODY_BYTES:
            logger.info("event=reject reason=body_too_large")
            return JSONResponse({"status": "invalid_request"}, status_code=413)

        raw = await request.body()
        if len(raw) > MAX_SESSION_BODY_BYTES:
            logger.info("event=reject reason=body_too_large")
            return JSONResponse({"status": "invalid_request"}, status_code=413)

        # Parsed by hand rather than through a Pydantic model so that no part
        # of the submitted token can reach an error body.
        try:
            payload = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            logger.info("event=reject reason=malformed_json")
            return JSONResponse({"status": "invalid_request"}, status_code=400)

        id_token = payload.get("idToken") if isinstance(payload, dict) else None
        if not isinstance(id_token, str) or not id_token.strip():
            logger.info("event=reject reason=missing_id_token")
            return JSONResponse({"status": "invalid_request"}, status_code=400)

        try:
            principal = deps.verifier.verify_id_token(id_token.strip())
        except TokenRejected as exc:
            logger.info("event=deny scope=session reason=%s", exc.reason)
            return JSONResponse({"status": "invalid_token"}, status_code=401)

        # An unverified address is never a member: sign-up with an unverified
        # email would otherwise be a way to claim an allowlisted identity.
        if not principal.email_verified:
            logger.info("event=deny scope=session reason=email_not_verified")
            return JSONResponse({"status": "not_a_member"}, status_code=200)

        if not deps.members.is_member(principal.email):
            # SEAM-3: a verified sign-in that is not on the allowlist gets the
            # "not shared with you" answer and no cookie -- not a 403 body, not
            # a redirect loop.
            logger.info("event=deny scope=session reason=not_a_member member=%s", principal.email)
            return JSONResponse({"status": "not_a_member"}, status_code=200)

        try:
            cookie = deps.verifier.create_session_cookie(
                id_token.strip(), timedelta(days=deps.settings.session_days)
            )
        except TokenRejected as exc:
            logger.info("event=deny scope=session reason=%s", exc.reason)
            return JSONResponse({"status": "invalid_token"}, status_code=401)

        response = JSONResponse({"status": "ok"}, status_code=200)
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=cookie,
            max_age=deps.settings.session_max_age_seconds,
            **SESSION_COOKIE_ATTRS,
        )
        logger.info("event=allow scope=session member=%s", principal.email)
        return response

    # Sign-out (SD-4). Until this route existed there was NO WAY OUT: a 14-day
    # HttpOnly cookie that only the browser could forget, so a member on a shared
    # machine could not end their own session. That is a defect today, and Phase 4
    # adds more session state on top of it.
    #
    # Four properties, each of which is a test in tests/test_signout.py:
    #
    #   * it clears the cookie with EVERY attribute the mint path set (see
    #     SESSION_COOKIE_ATTRS), because a header that differs in one of them can
    #     be stored as a different cookie and leave the session standing;
    #   * it refuses a cross-origin POST. A forged sign-out is only a nuisance --
    #     but the mint and revoke routes Phase 4 adds are POSTs with the same
    #     SameSite=Lax cookie, and Lax does not stop a top-level form POST. The
    #     check is written here, once, where getting it wrong costs nothing;
    #   * it answers identically whether or not a session existed. It never reads
    #     the cookie, so there is no oracle to build and nothing to time -- the
    #     rule C29 already imposes on /p/**;
    #   * it says so in the log, in the same `event=` grammar as every other
    #     decision here, so a sign-out is visible in Cloud Logging.
    #
    # No revocation. Clearing the cookie ends the session in THIS browser; it does
    # not invalidate the cookie server-side, which would need the uid, which would
    # need the cookie verified -- work done for an anonymous caller, and an oracle.
    # "Sign out everywhere" is Phase 4's, and `check_revoked` already makes it bite
    # on every request once something calls it. See the handoff.
    @app.post("/session/end")
    async def end_session(request: Request) -> Response:
        if not deps.settings.allowed_origins:
            # Distinct from a refused caller, and at ERROR, because this is a
            # deployment fault rather than an attack. Sign-out is down until it
            # is fixed -- which is the direction this check is allowed to fail
            # in, and the reason it is not a silent fallback to header
            # comparison.
            logger.error(
                "event=deny scope=signout reason=no_allowed_origins_configured setting=%s",
                ALLOWED_ORIGINS_VAR,
            )
            return JSONResponse({"status": "forbidden"}, status_code=403)

        if not _same_origin(request, deps.settings):
            logger.info("event=deny scope=signout reason=cross_origin")
            # No Set-Cookie on this path: a refused caller must not be able to
            # clear anything, or the refusal would be the attack it prevents.
            return JSONResponse({"status": "forbidden"}, status_code=403)

        response = JSONResponse({"status": "ok"}, status_code=200)
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value="",
            max_age=0,
            **SESSION_COOKIE_ATTRS,
        )
        # No member= field, deliberately: naming the member would mean verifying
        # the cookie, which is the existence oracle this route does not build.
        logger.info("event=allow scope=signout")
        return response

    # ---------------------------------------------------------------------
    # D32 / ADR-0029: owner administration. Every route below is owner-only,
    # state changes are origin-checked, and every write appends an audit
    # record (the store owns the transaction). A non-owner receives the SAME
    # 404 a missing private path returns, so the admin surface is not an oracle.
    # ---------------------------------------------------------------------
    def _admin_profile(request: Request) -> Principal | None:
        principal, reason = _authenticate(request, deps)
        if principal is None or not principal.email_verified:
            logger.info("event=deny scope=admin reason=%s", reason or "email_not_verified")
            return None
        profile = deps.members.profile(principal.email)
        if profile is None or not profile.is_owner:
            logger.info("event=deny scope=admin reason=not_owner member=%s", principal.email)
            return None
        return principal

    def _admin_missing() -> Response:
        return JSONResponse({"status": "not_found"}, status_code=404)

    def _admin_unavailable() -> Response:
        return JSONResponse({"status": "unavailable"}, status_code=503)

    def _admin_bad(exc: AdminError) -> Response:
        logger.info("event=reject scope=admin reason=%s", exc.code)
        return JSONResponse({"status": exc.code}, status_code=400)

    @app.get("/p/admin")
    @app.get("/p/admin/")
    async def admin_page(request: Request) -> Response:
        # The admin shell is a private-build object, but it is deliberately NOT
        # in the catalog: this route is the only way to reach it, and it runs
        # the owner check before the bucket. A member can neither enumerate nor
        # read it.
        if _admin_profile(request) is None:
            return _html(pages.not_found(deps.settings.site_origin), 404)
        try:
            name = safe_object_path("admin/index.html", deps.settings.private_prefix)
        except UnsafePath as exc:
            logger.warning("event=deny scope=admin stage=path reason=%s", exc.reason)
            return _html(pages.not_found(deps.settings.site_origin), 404)
        obj = deps.store.fetch(name)
        if obj is None:
            logger.info("event=miss scope=admin")
            return _html(pages.not_found(deps.settings.site_origin), 404)
        logger.info("event=allow scope=admin action=page")
        headers = {} if obj.size is None else {"content-length": str(obj.size)}
        return StreamingResponse(obj.chunks(), status_code=200, media_type=obj.content_type, headers=headers)

    @app.get("/admin/members")
    async def admin_list_members(request: Request) -> Response:
        if _admin_profile(request) is None:
            return _admin_missing()
        if deps.admin is None:
            return _admin_unavailable()
        return JSONResponse(
            {
                "members": [row.as_json() for row in deps.admin.list_members()],
                "invite": {"enabled": deps.invites is not None},
            }
        )

    @app.post("/admin/members")
    async def admin_add_member(request: Request) -> Response:
        header_only = _refuse_cross_origin("admin", request, deps)
        if header_only is not None:
            return header_only
        if _admin_profile(request) is None:
            return _admin_missing()
        if deps.admin is None:
            return _admin_unavailable()
        body = await _read_small_body(request, MAX_ADMIN_BODY_BYTES)
        if body is None:
            return JSONResponse({"status": "invalid_request"}, status_code=413)
        payload, bad = _json_object_body(body)
        if payload is None:
            return bad  # type: ignore[return-value]
        email = payload.get("email")
        note = payload.get("note")
        send_invite = payload.get("send_invite", False)
        if (
            not isinstance(email, str)
            or (note is not None and not isinstance(note, str))
            or not isinstance(send_invite, bool)
        ):
            return JSONResponse({"status": "invalid_request"}, status_code=400)
        if send_invite and safe_email(email) is None:
            return JSONResponse({"status": "invalid_request"}, status_code=400)
        actor = normalise_email(_admin_actor(_admin_profile(request))) or ""
        try:
            member = deps.admin.add_member(
                email,
                payload.get("role", "member"),
                payload.get("groups", []),
                note,
                actor,
            )
        except AdminError as exc:
            return _admin_bad(exc)
        logger.info("event=allow scope=admin action=add_member by=%s", actor)
        invite = None
        if send_invite:
            invite = _send_invite(deps, invite_limiter, member, actor)
        body: dict[str, object] = {"member": _member_with_invite(deps, member).as_json()}
        if invite is not None:
            body["invite"] = invite
        return JSONResponse(body, status_code=200)

    @app.post("/admin/members/{email}/invite")
    async def admin_resend_invite(email: str, request: Request) -> Response:
        header_only = _refuse_cross_origin("admin", request, deps)
        if header_only is not None:
            return header_only
        principal = _admin_profile(request)
        if principal is None:
            return _admin_missing()
        if deps.admin is None:
            return _admin_unavailable()
        key = normalise_email(email)
        if key is None:
            return _admin_missing()
        record = deps.admin.member(key)
        if record is None:
            return _admin_missing()
        actor = normalise_email(principal.email) or principal.email
        if not invite_limiter.allow(actor):
            retry_after = invite_limiter.retry_after(actor)
            logger.info("event=reject scope=admin action=invite_member reason=rate_limited by=%s", actor)
            return JSONResponse(
                {"status": "rate_limited"},
                status_code=429,
                headers={"Retry-After": str(retry_after)},
            )
        cooldown = _invite_cooldown_remaining(record, deps.settings.invite_cooldown_seconds)
        if cooldown > 0:
            logger.info("event=reject scope=admin action=invite_member reason=cooldown by=%s", actor)
            return JSONResponse(
                {"status": "rate_limited"},
                status_code=429,
                headers={"Retry-After": str(cooldown)},
            )
        invite = _send_invite(deps, invite_limiter, record, actor, already_counted=True)
        return JSONResponse(
            {"invite": invite, "member": _member_with_invite(deps, record).as_json()},
            status_code=200,
        )

    @app.patch("/admin/members/{email:path}")
    async def admin_update_member(email: str, request: Request) -> Response:
        header_only = _refuse_cross_origin("admin", request, deps)
        if header_only is not None:
            return header_only
        principal = _admin_profile(request)
        if principal is None:
            return _admin_missing()
        if deps.admin is None:
            return _admin_unavailable()
        body = await _read_small_body(request, MAX_ADMIN_BODY_BYTES)
        if body is None:
            return JSONResponse({"status": "invalid_request"}, status_code=413)
        payload, bad = _json_object_body(body)
        if payload is None:
            return bad  # type: ignore[return-value]
        if "role" not in payload or "groups" not in payload:
            return JSONResponse({"status": "invalid_request"}, status_code=400)
        actor = normalise_email(principal.email) or principal.email
        try:
            member = deps.admin.update_member(email, payload.get("role"), payload.get("groups"), actor)
        except AdminError as exc:
            return _admin_bad(exc)
        logger.info("event=allow scope=admin action=update_member by=%s", actor)
        return JSONResponse({"member": member.as_json()}, status_code=200)

    @app.delete("/admin/members/{email:path}")
    async def admin_remove_member(email: str, request: Request) -> Response:
        header_only = _refuse_cross_origin("admin", request, deps)
        if header_only is not None:
            return header_only
        principal = _admin_profile(request)
        if principal is None:
            return _admin_missing()
        if deps.admin is None:
            return _admin_unavailable()
        actor = normalise_email(principal.email) or principal.email
        try:
            deps.admin.remove_member(email, actor)
        except AdminError as exc:
            return _admin_bad(exc)
        logger.info("event=allow scope=admin action=remove_member by=%s", actor)
        return JSONResponse({"status": "ok"}, status_code=200)

    @app.get("/admin/policy")
    async def admin_policy(request: Request) -> Response:
        if _admin_profile(request) is None:
            return _admin_missing()
        if deps.admin is None:
            return _admin_unavailable()
        try:
            policy = deps.admin.policy()
        except AdminError as exc:
            return _admin_bad(exc)
        return JSONResponse({"policy": policy})

    @app.post("/admin/policy/rule")
    async def admin_set_rule(request: Request) -> Response:
        header_only = _refuse_cross_origin("admin", request, deps)
        if header_only is not None:
            return header_only
        principal = _admin_profile(request)
        if principal is None:
            return _admin_missing()
        if deps.admin is None:
            return _admin_unavailable()
        body = await _read_small_body(request, MAX_ADMIN_BODY_BYTES)
        if body is None:
            return JSONResponse({"status": "invalid_request"}, status_code=413)
        payload, bad = _json_object_body(body)
        if payload is None:
            return bad  # type: ignore[return-value]
        actor = normalise_email(principal.email) or principal.email
        try:
            policy = deps.admin.set_rule(
                payload.get("scope"),
                payload.get("name"),
                payload.get("groups", []),
                payload.get("roles", []),
                actor,
            )
        except AdminError as exc:
            return _admin_bad(exc)
        logger.info("event=allow scope=admin action=set_rule by=%s", actor)
        return JSONResponse({"policy": policy}, status_code=200)

    @app.delete("/admin/policy/rule")
    async def admin_clear_rule(request: Request) -> Response:
        header_only = _refuse_cross_origin("admin", request, deps)
        if header_only is not None:
            return header_only
        principal = _admin_profile(request)
        if principal is None:
            return _admin_missing()
        if deps.admin is None:
            return _admin_unavailable()
        actor = normalise_email(principal.email) or principal.email
        try:
            policy = deps.admin.clear_rule(
                request.query_params.get("scope", ""),
                request.query_params.get("name"),
                actor,
            )
        except AdminError as exc:
            return _admin_bad(exc)
        logger.info("event=allow scope=admin action=clear_rule by=%s", actor)
        return JSONResponse({"policy": policy}, status_code=200)

    @app.get("/admin/audit")
    async def admin_audit(request: Request) -> Response:
        if _admin_profile(request) is None:
            return _admin_missing()
        if deps.admin is None:
            return _admin_unavailable()
        return JSONResponse({"audit": deps.admin.audit()})

    @app.delete("/admin/shares/{share_id}")
    async def admin_revoke_share(share_id: str, request: Request) -> Response:
        header_only = _refuse_cross_origin("admin", request, deps)
        if header_only is not None:
            return header_only
        principal = _admin_profile(request)
        if principal is None:
            return _admin_missing()
        if not _valid_share_id(share_id):
            logger.info("event=miss scope=admin action=revoke_share reason=invalid_id")
            return _admin_missing()
        matches = [share for share in deps.shares.list_active() if share.token.startswith(share_id)]
        if len(matches) != 1:
            logger.info("event=miss scope=admin action=revoke_share reason=not_unique")
            return _admin_missing()
        share = matches[0]
        deps.shares.revoke(share.token)
        _record_share(deps, "revoke", share, normalise_email(principal.email) or principal.email)
        logger.info(
            "event=allow scope=admin action=revoke_share id=%s by=%s",
            _short_share_id(share.token),
            principal.email,
        )
        return JSONResponse({"status": "ok"}, status_code=200)

    @app.get("/admin/sync")
    async def admin_sync(request: Request) -> Response:
        if _admin_profile(request) is None:
            return _admin_missing()
        try:
            obj = deps.store.fetch(deps.settings.publish_status_object)
        except Exception:  # a bucket read must not turn into a 500 for the owner
            obj = None
        if obj is None:
            return JSONResponse({"status": "failed", "reason": "missing", "projects": []})
        try:
            parsed = parse_publish_status(json.loads(b"".join(obj.chunks())))
        except Exception:
            return JSONResponse({"status": "failed", "reason": "malformed", "projects": []})
        run_id = parsed.get("run_id")
        commit = parsed.get("commit")
        return JSONResponse(
            {
                "status": "ok",
                "built_at": parsed.get("built_at"),
                "commit": commit,
                "run_id": run_id,
                "run_url": f"https://github.com/{REPOSITORY_SLUG}/actions/runs/{run_id}" if run_id else None,
                "commit_url": f"https://github.com/{REPOSITORY_SLUG}/commit/{commit}" if commit else None,
                "projects": parsed.get("projects", []),
            }
        )

    # ---------------------------------------------------------------------
    # Responsibilities 2 and 3: the allowlist, and serving the private bucket.
    # ---------------------------------------------------------------------
    @app.get("/p/{path:path}")
    async def serve_private(path: str, request: Request) -> Response:
        # Order matters. Identity, then membership, then the path, then the
        # bucket: an unauthenticated caller never reaches the path validator
        # and never causes a bucket lookup, so nothing about what exists can be
        # inferred from how the gate behaves.
        principal, reason = _authenticate(request, deps)
        if principal is None:
            logger.info("event=deny scope=private stage=session reason=%s", reason)
            return _html(pages.not_found(deps.settings.site_origin), 404)

        if not principal.email_verified:
            logger.info("event=deny scope=private stage=verify reason=email_not_verified")
            return _html(pages.no_access(deps.settings.site_origin), 404)

        profile = deps.members.profile(principal.email)
        if profile is None:
            logger.info("event=deny scope=private stage=allowlist member=%s", principal.email)
            return _html(pages.no_access(deps.settings.site_origin), 404)

        try:
            name = safe_object_path(path, deps.settings.private_prefix)
        except UnsafePath as exc:
            logger.warning(
                "event=deny scope=private stage=path reason=%s member=%s", exc.reason, principal.email
            )
            return _html(pages.not_found(deps.settings.site_origin), 404)

        # D24 / ADR-0025. The object -> item map is read from the private
        # bucket and joined with the Firestore policy before the bucket. A
        # member who may not read this object gets the same body as one asking
        # for an object that does not exist; no path or item name is logged.
        if not deps.access.allows_object(profile, name, deps.settings.private_prefix):
            logger.info("event=deny scope=private stage=access member=%s", principal.email)
            return _html(pages.no_access(deps.settings.site_origin), 404)

        obj = deps.store.fetch(name)
        if obj is None:
            logger.info(
                "event=miss scope=private member=%s%s",
                principal.email,
                _log_path(name, deps.settings),
            )
            return _html(pages.not_found(deps.settings.site_origin), 404)

        logger.info("event=allow scope=private member=%s%s", principal.email, _log_path(name, deps.settings))
        # Record the SERVED object name so the header middleware can decide the
        # one framing exception on the name actually served, not the request
        # path shape (a traversal or a miss never reaches this line).
        request.state.served_object_name = name
        headers = {} if obj.size is None else {"content-length": str(obj.size)}
        return StreamingResponse(
            obj.chunks(),
            status_code=200,
            media_type=obj.content_type,
            headers=headers,
        )

    @app.get("/private/items")
    async def list_private_items(request: Request) -> Response:
        """The landing page's only item source (D24).

        It returns exactly what the caller may open. The owner sees every item;
        a member sees public items plus the private items their role/groups
        allow. The landing page and the members' navigation no longer embed the
        full private catalogue in static HTML.
        """
        principal, reason = _authenticate(request, deps)
        if principal is None or not principal.email_verified:
            logger.info("event=deny scope=items reason=%s", reason or "email_not_verified")
            return JSONResponse({"status": "forbidden"}, status_code=403)
        profile = deps.members.profile(principal.email)
        if profile is None:
            logger.info("event=deny scope=items reason=not_a_member member=%s", principal.email)
            return JSONResponse({"status": "forbidden"}, status_code=403)

        items = deps.access.listings(profile)
        logger.info(
            "event=allow scope=items count=%d member=%s",
            len(items),
            principal.email,
        )
        return JSONResponse({"items": visible_listings(items)}, status_code=200)

    @app.get("/private/me")
    async def private_me(request: Request) -> Response:
        """The caller's own role and the navigation entries to add (D32).

        This is not a directory listing and names no item. It exists so the
        public static build can augment the ONE menu after a real sign-in
        without baking private paths into public JavaScript, and so the private
        build can reveal Admin only to the owner. A signed-out caller gets 403.
        """
        principal, reason = _authenticate(request, deps)
        if principal is None or not principal.email_verified:
            logger.info("event=deny scope=me reason=%s", reason or "email_not_verified")
            return JSONResponse({"status": "forbidden"}, status_code=403)
        profile = deps.members.profile(principal.email)
        if profile is None:
            logger.info("event=deny scope=me reason=not_a_member member=%s", principal.email)
            return JSONResponse({"status": "forbidden"}, status_code=403)

        nav = [
            {"label": "Calendar", "href": "/p/calendar/"},
            {"label": "Notes", "href": "/p/notes/"},
        ]
        if profile.is_owner:
            nav.append({"label": "Admin", "href": "/p/admin/"})
        return JSONResponse(
            {
                "member": True,
                "owner": profile.is_owner,
                "projects_href": "/p/projects/",
                "nav": nav,
            },
            status_code=200,
        )

    @app.get("/private/calendar")
    async def list_private_calendar(request: Request) -> Response:
        """Events for the projects this caller may open (D26 / ADR-0027).

        The two sources are merged before filtering. A member sees an event only
        when its project has at least one item they may read; non-project events
        are owner-only. Denied events are never returned and no count of them is
        exposed, so this is not an existence oracle. A missing/malformed source
        contributes nothing rather than widening access.
        """
        principal, reason = _authenticate(request, deps)
        if principal is None or not principal.email_verified:
            logger.info("event=deny scope=calendar reason=%s", reason or "email_not_verified")
            return JSONResponse({"status": "forbidden"}, status_code=403)
        profile = deps.members.profile(principal.email)
        if profile is None:
            logger.info("event=deny scope=calendar reason=not_a_member member=%s", principal.email)
            return JSONResponse({"status": "forbidden"}, status_code=403)

        merged: list[CalendarEvent] = []
        satellite = deps.calendar.events() if deps.calendar is not None else None
        owned = deps.calendar_events.events() if deps.calendar_events is not None else None
        for event in (satellite or []) + (owned or []):
            if profile.is_owner or (event.project and deps.access.allows_project(profile, event.project)):
                merged.append(event)
        merged.sort(key=lambda event: (event.start, event.title.lower(), event.id))
        logger.info("event=allow scope=calendar count=%d member=%s", len(merged), principal.email)
        return JSONResponse({"events": [event.as_listing() for event in merged]}, status_code=200)

    # ---------------------------------------------------------------------
    # Responsibility 4: share links (SEAM-S1..S3). Owner-only management, and a
    # session-less public view.
    #
    # The two management POSTs and the DELETE are state-changing, so they carry
    # the same allowed-origin check as /session/end: SameSite=Lax does not stop a
    # top-level cross-site form POST. GET /share and the /s/** view are reads and
    # carry no such check.
    #
    # Refusals are 403 for management (the caller is authenticated as *someone*;
    # naming the refused action to them is not an oracle the way a private slug
    # is) and 404 for /s/** (an unknown token, an expired token and a revoked
    # token are indistinguishable, so the token's existence is not confirmed).
    # ---------------------------------------------------------------------
    @app.post("/share")
    async def mint_share(request: Request) -> Response:
        header_only = _refuse_cross_origin("share", request, deps)
        if header_only is not None:
            return header_only

        body = await _read_small_body(request, MAX_SHARE_BODY_BYTES)
        if body is None:
            logger.info("event=reject scope=share reason=body_too_large")
            return JSONResponse({"status": "invalid_request"}, status_code=413)
        payload, bad_request = _json_object_body(body)
        if payload is None:
            logger.info("event=reject scope=share reason=malformed_request")
            return bad_request

        principal, reason = _authenticate(request, deps)
        if principal is None or not _is_owner(principal, deps):
            logger.info("event=deny scope=share action=mint reason=%s", reason or "not_owner")
            return JSONResponse({"status": "forbidden"}, status_code=403)

        section = payload.get("section")
        source = payload.get("source")
        slug = payload.get("slug")
        entry = _share_entry(payload)
        days = payload.get("expires_in_days")
        prefix = (
            _share_item_prefix(section, source, slug)
            if isinstance(section, str) and isinstance(source, str) and isinstance(slug, str)
            else None
        )
        if prefix is None or entry is None or not _valid_days(days):
            logger.info("event=reject scope=share reason=invalid_item")
            return JSONResponse({"status": "invalid_request"}, status_code=400)

        now = datetime.now(UTC)
        share = Share(
            token=mint_token(),
            section=section,
            source=source,
            slug=slug,
            entry=entry,
            exp=expiry_from_days(days, now=now),
            revoked=False,
            created_by=principal.email,
            created_at=now,
        )
        deps.shares.create(share)
        _record_share(deps, "mint", share, principal.email)
        # The item triple and the document filename are private material and are
        # NOT logged: the gate keeps object paths out of logs
        # (GATE_LOG_OBJECT_PATHS), and a share's section/source/slug/entry is
        # exactly such a path. The short id names the row without naming the
        # item. (Dissenter Wave 3 D5.)
        logger.info(
            "event=allow scope=share action=mint id=%s by=%s",
            _short_share_id(share.token),
            principal.email,
        )
        return JSONResponse(
            {
                "token": share.token,
                "expires_at": share.exp.isoformat(),
                "url": _share_url(deps.settings, share.token),
            },
            status_code=200,
        )

    @app.get("/share")
    async def list_shares(request: Request) -> Response:
        principal, reason = _authenticate(request, deps)
        if principal is None or not _is_owner(principal, deps):
            logger.info("event=deny scope=share action=list reason=%s", reason or "not_owner")
            return JSONResponse({"status": "forbidden"}, status_code=403)

        shares = deps.shares.list_active()
        logger.info("event=allow scope=share action=list count=%d by=%s", len(shares), principal.email)
        # No `token` field, ever: the full token is returned only by the mint
        # that created it. A short id is enough for owner UI to tell rows apart.
        return JSONResponse(
            {
                "shares": [
                    {
                        "id": _short_share_id(share.token),
                        "section": share.section,
                        "source": share.source,
                        "slug": share.slug,
                        "entry": share.entry,
                        "created_by": share.created_by,
                        "expires_at": share.exp.isoformat(),
                    }
                    for share in shares
                ]
            },
            status_code=200,
        )

    @app.delete("/share/{token}")
    async def revoke_share(token: str, request: Request) -> Response:
        header_only = _refuse_cross_origin("share", request, deps)
        if header_only is not None:
            return header_only

        principal, reason = _authenticate(request, deps)
        if principal is None or not _is_owner(principal, deps):
            logger.info("event=deny scope=share action=revoke reason=%s", reason or "not_owner")
            return JSONResponse({"status": "forbidden"}, status_code=403)

        existing = deps.shares.get(token)
        deps.shares.revoke(token)
        if existing is not None:
            _record_share(deps, "revoke", existing, principal.email)
        logger.info(
            "event=allow scope=share action=revoke id=%s by=%s",
            _short_share_id(token),
            principal.email,
        )
        return JSONResponse({"status": "ok"}, status_code=200)

    @app.get("/s/{token}/{path:path}")
    async def serve_share(token: str, path: str, request: Request) -> Response:
        # NO session, NO origin check and NO cookie. A share link is opened in a
        # fresh browser; the token is the credential. This handler never calls
        # _authenticate and never calls set_cookie, so there is nothing to mint
        # and nothing to time.
        share = deps.shares.get(token)
        if share is None or not share.is_active():
            logger.info(
                "event=deny scope=share stage=token reason=%s",
                "unknown" if share is None else "inactive",
            )
            return _html(pages.not_found(deps.settings.site_origin), 404)

        prefix = _share_item_prefix(share.section, share.source, share.slug)
        if prefix is None:
            # A corrupt stored row is refused, never served.
            logger.warning("event=deny scope=share stage=item reason=invalid_item")
            return _html(pages.not_found(deps.settings.site_origin), 404)
        if deps.settings.private_prefix:
            prefix = f"{deps.settings.private_prefix}/{prefix}"

        # The token root (the empty path) serves the item's stored `entry`
        # document rather than the old hardcoded `index.html`. `entry` is the
        # item's filename relative to `_doc/` (SEAM-S1, amended again
        # 2026-10-03), so a `pdf` item is returned as a PDF. A non-empty path
        # resolves as before; a corrupt or traversal `entry` is still refused by
        # `safe_object_path` below, which re-validates it inside the prefix.
        token_root = path == ""
        if token_root:
            path = share.entry

        try:
            name = safe_object_path(path, prefix)
        except UnsafePath as exc:
            logger.warning("event=deny scope=share stage=path reason=%s", exc.reason)
            return _html(pages.not_found(deps.settings.site_origin), 404)

        obj = deps.store.fetch(name)
        if obj is None:
            logger.info("event=miss scope=share%s", _log_path(name, deps.settings))
            return _html(pages.not_found(deps.settings.site_origin), 404)

        # D32 / ADR-0029: the recipient sees the one shared item with a small
        # attribution and expiry banner. Sub-resource requests (an item's own
        # CSS, images, a PDF requested from the wrapper) are served unchanged.
        request.state.share_view = True
        banner = pages.share_banner_html(share.exp)
        if token_root and obj.content_type.split(";")[0].strip() == "text/html":
            raw = b"".join(obj.chunks())
            with_banner = pages.inject_share_banner(raw, banner)
            if len(with_banner) != len(raw):
                # D35: the satellite document's own head also gets the site
                # icons/theme colours, so the recipient's tab is on-brand.
                with_banner = pages.inject_share_head(with_banner, deps.settings.site_origin)
                logger.info("event=allow scope=share action=view")
                return Response(
                    with_banner,
                    status_code=200,
                    media_type=obj.content_type,
                    headers={"content-length": str(len(with_banner))},
                )
            # No <body> tag: use the wrapper rather than prepend markup to a
            # document whose structure is unknown.
            payload = f"/s/{quote(share.token, safe='')}/{quote(share.entry, safe='/')}"
            return HTMLResponse(
                pages.share_document_page("Shared document", payload, banner),
                status_code=200,
            )
        if token_root and obj.content_type.split(";")[0].strip() == "application/pdf":
            payload = f"/s/{quote(share.token, safe='')}/{quote(share.entry, safe='/')}"
            logger.info("event=allow scope=share action=view")
            return HTMLResponse(
                pages.share_document_page("Shared document", payload, banner),
                status_code=200,
            )

        logger.info("event=allow scope=share%s", _log_path(name, deps.settings))
        headers = {} if obj.size is None else {"content-length": str(obj.size)}
        return StreamingResponse(
            obj.chunks(),
            status_code=200,
            media_type=obj.content_type,
            headers=headers,
        )

    # ---------------------------------------------------------------------
    # Annotations (AN-ROUTES, issue #107). A member's durable note anchored to
    # a quote in one private item; membership only (owner or member). The two
    # state-changing routes carry the same allowed-origin check as the share
    # management routes. GET is a read and does not.
    #
    # `scope=all` is the export data source and is OWNER ONLY: a non-owner that
    # asks for every member's notes is refused (403), never silently downgraded
    # to its own rows -- a downgrade would look like success and teach the
    # caller nothing, and the owner's export would be the only reader that
    # needs the wider set.
    #
    # No quote, comment, title, selector or object path is ever logged; the
    # lines name the row by a short id and the author by email only (AN-ROUTES,
    # AN-GUARD-4).
    # ---------------------------------------------------------------------
    @app.post("/annotations")
    async def create_annotation(request: Request) -> Response:
        header_only = _refuse_cross_origin("annotation", request, deps)
        if header_only is not None:
            return header_only

        body = await _read_small_body(request, MAX_ANNOTATION_BODY_BYTES)
        if body is None:
            logger.info("event=reject scope=annotation reason=body_too_large")
            return JSONResponse({"status": "invalid_request"}, status_code=413)

        payload, bad_request = _json_object_body(body)
        if payload is None:
            logger.info("event=reject scope=annotation reason=malformed_request")
            return bad_request

        principal, reason = _authenticate(request, deps)
        if principal is None or not principal.email_verified:
            logger.info("event=deny scope=annotation action=create reason=%s", reason or "email_not_verified")
            return JSONResponse({"status": "forbidden"}, status_code=403)
        profile = deps.members.profile(principal.email)
        if profile is None:
            logger.info("event=deny scope=annotation action=create reason=not_member")
            return JSONResponse({"status": "forbidden"}, status_code=403)

        fields = _annotation_fields(payload)
        if fields is None:
            logger.info("event=reject scope=annotation reason=invalid_annotation")
            return JSONResponse({"status": "invalid_request"}, status_code=400)

        # D24: a note is item-scoped, so writing one is a read of that item's
        # identity and must obey the same access rule as /p/**. The refusal is
        # a fixed 403 and names no item.
        if not deps.access.allows_item(profile, fields["section"], fields["source"], fields["slug"]):
            logger.info("event=deny scope=annotation action=create reason=no_access")
            return JSONResponse({"status": "forbidden"}, status_code=403)

        now = datetime.now(UTC)
        # `member` comes from the verified session ONLY, never from the body
        # (Red Team target 4): a note cannot be forged as another member.
        member = normalise_email(principal.email) or principal.email
        annotation = Annotation(id=new_annotation_id(), member=member, created=now, updated=now, **fields)
        deps.annotations.create(annotation)
        _enqueue_notes_export(
            deps,
            fields["section"],
            fields["source"],
            fields["slug"],
        )
        logger.info(
            "event=allow scope=annotation action=create id=%s by=%s",
            _short_annotation_id(annotation.id),
            member,
        )
        return JSONResponse({"id": annotation.id, "created": annotation.created.isoformat()}, status_code=200)

    @app.get("/annotations")
    async def list_annotations(request: Request) -> Response:
        principal, reason = _authenticate(request, deps)
        if principal is None or not principal.email_verified:
            logger.info("event=deny scope=annotation action=list reason=%s", reason or "email_not_verified")
            return JSONResponse({"status": "forbidden"}, status_code=403)
        profile = deps.members.profile(principal.email)
        if profile is None:
            logger.info("event=deny scope=annotation action=list reason=not_member")
            return JSONResponse({"status": "forbidden"}, status_code=403)

        scope = request.query_params.get("scope") or "own"
        if scope == "all":
            if not _is_owner(principal, deps):
                logger.info("event=deny scope=annotation action=list reason=not_owner")
                return JSONResponse({"status": "forbidden"}, status_code=403)
            rows = deps.annotations.list_all()
        elif scope == "own":
            member = normalise_email(principal.email) or principal.email
            rows = deps.annotations.list_for(member)
        else:
            logger.info("event=reject scope=annotation reason=invalid_scope")
            return JSONResponse({"status": "invalid_request"}, status_code=400)

        filters = _annotation_filters(request.query_params)
        if filters is None:
            logger.info("event=reject scope=annotation reason=invalid_filter")
            return JSONResponse({"status": "invalid_request"}, status_code=400)
        intent, source, slug = filters
        if intent is not None:
            rows = [row for row in rows if row.intent == intent]
        if source is not None:
            rows = [row for row in rows if row.source == source]
        if slug is not None:
            rows = [row for row in rows if row.slug == slug]

        # D24: a member's own list must not become a side channel for an item
        # their access was narrowed away from. The owner's scope=all is the
        # moderation view and is not filtered; the owner is allowed everything.
        if scope != "all":
            rows = [
                row for row in rows if deps.access.allows_item(profile, row.section, row.source, row.slug)
            ]

        logger.info(
            "event=allow scope=annotation action=list scope=%s count=%d by=%s",
            scope,
            len(rows),
            principal.email,
        )
        # PRIVACY DEFAULT (Chief Reviewer Wave 6 must-fix 1; Dissenter D1): the
        # owner may ENUMERATE and DELETE any note, but does not READ another
        # member's note content. `scope=all` therefore redacts quote, comment,
        # selector and tags for rows the owner did not write; the metadata the
        # owner needs to moderate (id, member, item, intent, dates) is present.
        # This is the safe default; widening it needs the member's consent and
        # is recorded in ADR-0021 decision 8.
        owner_member = normalise_email(principal.email) or principal.email
        sync = deps.notes_sync

        def _row(annotation: Annotation) -> dict:
            state = None
            if sync is not None:
                try:
                    state = sync.state_for(annotation.section, annotation.source, annotation.slug)
                except Exception as exc:  # a queue read must never break the list (Dissenter D6)
                    logger.warning("event=error scope=notes_sync action=state error=%s", sanitize_error(exc))
            return _annotation_row(
                annotation,
                include_content=(scope != "all" or annotation.member == owner_member),
                export_state=state,
            )

        return JSONResponse({"annotations": [_row(row) for row in rows]}, status_code=200)

    @app.delete("/annotations/{annotation_id}")
    async def delete_annotation(annotation_id: str, request: Request) -> Response:
        header_only = _refuse_cross_origin("annotation", request, deps)
        if header_only is not None:
            return header_only

        principal, reason = _authenticate(request, deps)
        if principal is None or not _is_member(principal, deps):
            logger.info("event=deny scope=annotation action=delete reason=%s", reason or "not_member")
            return JSONResponse({"status": "forbidden"}, status_code=403)

        # The id is client-supplied. A value that is not a well-formed id is a
        # 404 with a FIXED, value-free log line: it must never reach a log line,
        # where `event=deny` or an embedded newline would forge the gate's log
        # grammar or a whole physical line (Red Team Wave 6 RT6-08a/08b).
        if not _valid_annotation_id(annotation_id):
            logger.info(
                "event=miss scope=annotation action=delete reason=invalid_id by=%s",
                principal.email,
            )
            return JSONResponse({"status": "not_found"}, status_code=404)

        existing = deps.annotations.get(annotation_id)
        if existing is None:
            logger.info(
                "event=miss scope=annotation action=delete id=%s by=%s",
                _short_annotation_id(annotation_id),
                principal.email,
            )
            return JSONResponse({"status": "not_found"}, status_code=404)

        # A member may delete only their own note; the owner may delete any
        # (AN-GUARD-5). The owner-ness is re-checked here, not trusted from the
        # session.
        member = normalise_email(principal.email) or principal.email
        if not _is_owner(principal, deps) and existing.member != member:
            logger.info(
                "event=deny scope=annotation action=delete reason=not_owner id=%s by=%s",
                _short_annotation_id(annotation_id),
                principal.email,
            )
            return JSONResponse({"status": "forbidden"}, status_code=403)

        deps.annotations.soft_delete(annotation_id, now=datetime.now(UTC))
        _enqueue_notes_export(deps, existing.section, existing.source, existing.slug)
        logger.info(
            "event=allow scope=annotation action=delete id=%s by=%s",
            _short_annotation_id(annotation_id),
            principal.email,
        )
        return JSONResponse({"status": "ok"}, status_code=200)

    # NOT /healthz. That path never reaches this container on Cloud Run: Google's
    # frontend answers it with its own 1568-byte error page, while the gate's own
    # 404 is 329 bytes, and no such request ever appears in the container log.
    # Verified at Checkpoint 4 -- /_health and /nope both reach the app, /healthz
    # alone does not, and the same image returns {"status":"ok"} for /healthz when
    # run locally. Renaming the route is the fix; the handler is unchanged.
    # Browser errors, which previously went nowhere at all.
    #
    # WHY UNAUTHENTICATED. Every other route here refuses anonymous callers.
    # This one cannot: it exists to capture sign-in failures, and a sign-in
    # failure by definition has no session. The protections are therefore caps
    # and scrubbing rather than identity -- a caller can write log lines, and
    # nothing else. It reads nothing, serves nothing, and touches no bucket.
    #
    # It answers 204 to everything, including malformed input. A telemetry
    # endpoint that returns errors invites a retry storm from the very page that
    # is already broken, and the browser is told never to care about the reply.
    @app.post("/client-events")
    async def client_events(request: Request) -> Response:
        declared = request.headers.get("content-length")
        if declared is not None and declared.isdigit() and int(declared) > MAX_CLIENT_EVENT_BODY_BYTES:
            logger.info("event=reject reason=client_events_too_large")
            return Response(status_code=204)

        raw = await request.body()
        if len(raw) > MAX_CLIENT_EVENT_BODY_BYTES:
            logger.info("event=reject reason=client_events_too_large")
            return Response(status_code=204)

        try:
            payload = json.loads(raw or b"{}")
        except ValueError:
            logger.info("event=reject reason=client_events_malformed")
            return Response(status_code=204)

        if not isinstance(payload, dict):
            return Response(status_code=204)

        trace, trace_smuggled = _neutralise_grammar(_clean_client_value(payload.get("trace_id")))
        events = payload.get("events")
        if not isinstance(events, list):
            return Response(status_code=204)

        for item in events[:MAX_CLIENT_EVENTS_PER_BATCH]:
            if not isinstance(item, dict):
                continue
            # The trace id is client-supplied too, and it is on every line this
            # loop writes -- so a poisoned trace taints the whole batch, which is
            # exactly what the count below should say.
            smuggled = trace_smuggled
            name, hits = _neutralise_grammar(_clean_client_value(item.get("event")) or "unnamed")
            smuggled += hits
            fields = item.get("fields")
            pairs = []
            if isinstance(fields, dict):
                for key, value in list(fields.items())[:10]:
                    k, hits = _neutralise_grammar(_clean_client_value(key))
                    smuggled += hits
                    if not k:
                        continue
                    if any(r in k.lower() for r in CLIENT_EVENT_REDACT):
                        # A redacted value never reaches the line, so it cannot
                        # forge anything and is not counted.
                        continue
                    v, hits = _neutralise_grammar(_clean_client_value(value))
                    smuggled += hits
                    # NEUTRALISE THE ASSEMBLED PAIR, not only its halves (#54).
                    # Neutralising key and value separately misses the grammar the
                    # JOIN creates: a field {"event": "deny"} has neither half
                    # containing `event=`, but `f"{key}={value}"` is exactly
                    # `event=deny`, and the denials metric matches it. The pair is
                    # the thing that reaches the log line, so the pair is what must
                    # not contain the grammar. Found by the Wave 1 Red Team, after
                    # the value-only fix had been reported as complete.
                    pair, hits = _neutralise_grammar(f"{k}={v}")
                    smuggled += hits
                    pairs.append(pair)

            if smuggled:
                # NOT DROPPED, deliberately. A report discarded because it looks
                # suspicious is the same blindness this endpoint exists to end,
                # wearing a different costume -- and the caller would learn which
                # payloads vanish. So it is counted, emitted under its own event
                # class, and carries the neutralised text: an operator reading
                # Cloud Logging sees
                #
                #   INFO gate event=client_grammar_rejected trace=t-1 smuggled=1
                #        reported=probe note=event-deny
                #
                # which says what was sent, how many times the grammar appeared,
                # and matches NEITHER metric filter. Reclassifying is the point:
                # the caller does not get to choose which metric its report lands
                # in, so `signin_failed` with a poisoned field is not counted as a
                # sign-in failure either.
                logger.info(
                    "event=client_grammar_rejected trace=%s smuggled=%d reported=%s %s",
                    trace or "none",
                    smuggled,
                    name,
                    " ".join(pairs),
                )
                continue

            # "client_signin_failed" is the string the log-based metric in
            # infra/monitoring.tf filters on. Changing it here without changing
            # it there silently empties the metric, so they are named together.
            prefix = "client_signin_failed" if name == "signin_failed" else f"client_{name}"
            logger.info("event=%s trace=%s %s", prefix, trace or "none", " ".join(pairs))

        return Response(status_code=204)

    @app.get("/_health")
    async def healthz() -> Response:
        # Deploy verification only. Says nothing about configuration, identity
        # or content, because it answers anyone.
        return JSONResponse({"status": "ok"}, status_code=200)

    return app


def _same_origin(request: Request, settings: Settings) -> bool:
    """Did this state-changing request come from one of the gate's OWN origins?

    The CSRF check. `SameSite=Lax` is not one: Lax still sends the cookie on a
    top-level POST that a cross-site page triggers, which is exactly the shape of
    a forged sign-out -- and, in Phase 4, of a forged mint or revoke.

    THE ACCEPTED SET COMES FROM THE ENVIRONMENT, NEVER FROM THE REQUEST, and that
    is the whole of it. The version this replaces built the accepted set out of
    `Host` and `X-Forwarded-Host` and then compared `Origin` against it -- every
    value on both sides supplied by the caller, which proves nothing. Three
    spellings were demonstrated over real HTTP: a forged `X-Forwarded-Host`; a
    comma list whose second element was the attacker; and a forged `Host` alone.
    On the direct *.run.app transport the invoker is `allUsers` (ADR-0004), so
    the caller controls every header and the check was worth precisely zero there.

    The reasoning that produced it was that a configured allowlist is a fourth
    place that must be kept in step, and the first one to go stale fails closed on
    the real domain. THAT TRADE IS BACKWARDS. Failing closed on sign-out is a
    nuisance: visible immediately, and a member can work around it by clearing
    cookies. Failing open is silent, and is the vulnerability. A check an attacker
    can satisfy entirely with their own headers is not a weaker check -- it is not
    a check.

    BOTH TRANSPORTS STAY CORRECT because GATE_ALLOWED_ORIGINS names both origins
    the gate answers on: the site's domain and the service's own *.run.app URL.
    That is a requirement on the value, not a property of this code, so it is
    stated in app/config.py where the variable is read and asserted by the boot
    line create_app() writes.

    UNSET MEANS REFUSE EVERYTHING. There is no fallback to header comparison,
    because a fallback is the same bug returning under a better name. The caller
    logs it at ERROR, create_app() logs it at boot, and gate.yml's deploy smoke
    test asserts that a same-origin sign-out returns 200 -- so an unset variable
    fails the deploy loudly instead of quietly disarming the check.

    A MISSING Origin is refused, not waved through. Every browser sends Origin on
    a cross-site POST, so treating its absence as trustworthy would admit the one
    request this exists to refuse. A non-browser caller that genuinely wants the
    route sends its own Origin -- gate.yml's smoke test does exactly that.

    `null`, an http:// downgrade, and an Origin carrying a path, query or fragment
    are all refused by parse_origin(), which is the same function that parsed the
    configured set.
    """
    if not settings.allowed_origins:
        return False

    origin = parse_origin(request.headers.get("origin", ""))
    if origin is None:
        return False

    return origin in settings.allowed_origins


def _authenticate(request: Request, deps: Dependencies) -> tuple[Principal | None, str | None]:
    """Resolve the caller from the `__session` cookie.

    The cookie is the ONLY accepted credential: no Authorization header, no
    query parameter, no header that a proxy might add. That is what makes the
    check identical through Hosting and on the direct *.run.app URL.
    """
    raw = request.cookies.get(SESSION_COOKIE_NAME)
    if not raw:
        return None, "no_session_cookie"
    try:
        principal = deps.verifier.verify_session_cookie(raw, check_revoked=deps.settings.check_revoked)
    except TokenRejected as exc:
        return None, exc.reason
    return principal, None


def _refuse_cross_origin(scope: str, request: Request, deps: Dependencies) -> Response | None:
    """The state-changing route guard shared by the share management routes.

    Returns a 403 response when the origin check fails, or None to continue.
    Two failures are distinguished in the log and not in the body: an unset
    allowlist is a deployment fault, a cross-origin request is a caller. Both
    refuse, and neither sets a cookie.
    """
    if not deps.settings.allowed_origins:
        logger.error(
            "event=deny scope=%s reason=no_allowed_origins_configured setting=%s",
            scope,
            ALLOWED_ORIGINS_VAR,
        )
        return JSONResponse({"status": "forbidden"}, status_code=403)
    if not _same_origin(request, deps.settings):
        logger.info("event=deny scope=%s reason=cross_origin", scope)
        return JSONResponse({"status": "forbidden"}, status_code=403)
    return None


async def _read_small_body(request: Request, maximum: int) -> bytes | None:
    """Read a request body, returning None past the cap before reading it all."""
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > maximum:
        return None
    raw = await request.body()
    if len(raw) > maximum:
        return None
    return raw


def _json_object_body(body: bytes) -> tuple[dict | None, Response | None]:
    """Parse a JSON-object body, never echoing it: the response is static.

    Returns (payload, None) on a JSON object and (None, response) otherwise.
    Shared by the share and annotation create routes so both refuse malformed
    bodies identically.
    """
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return None, JSONResponse({"status": "invalid_request"}, status_code=400)
    if not isinstance(payload, dict):
        return None, JSONResponse({"status": "invalid_request"}, status_code=400)
    return payload, None


def _valid_days(value: object) -> bool:
    """`expires_in_days` must be a real integer inside [1, 30].

    `bool` is an `int` in Python, and `True` must not become a one-day grant.
    """
    return (
        isinstance(value, int) and not isinstance(value, bool) and MIN_SHARE_DAYS <= value <= MAX_SHARE_DAYS
    )


def _share_entry(payload: dict) -> str | None:
    """The mint body's `entry`: the item's document filename relative to `_doc/`.

    Absent defaults to `index.html`, so the API and existing clients stay usable
    without the field (Lead Architect ruling 7). A value that is present but not
    a plain relative object path -- empty, absolute, `..`, an illegal segment --
    is refused rather than defaulted, because silently serving `index.html` for a
    mistyped `pdf` is the bug this field exists to fix. Validation reuses
    `safe_prefix`, the same segment allowlist a served path passes; `entry` may
    be several segments (`site/index.html`).
    """
    raw = payload.get("entry", INDEX_DOCUMENT)
    if not isinstance(raw, str):
        return None
    try:
        return safe_prefix(raw)
    except UnsafePath:
        return None


def _is_owner(principal: Principal, deps: Dependencies) -> bool:
    """May this principal manage shares?

    Verified email, still on the allowlist, and the member document's `role` is
    `owner`. Membership is re-checked here rather than assumed from the session,
    exactly as /p/** does, so removing someone from the allowlist ends their
    share management on the next request.
    """
    return (
        principal.email_verified
        and deps.members.is_member(principal.email)
        and deps.members.is_owner(principal.email)
    )


def _is_member(principal: Principal, deps: Dependencies) -> bool:
    """May this principal read and write their own annotations?

    Verified email and still on the allowlist, re-checked per request rather
    than assumed from the session (AN-GUARD-3), exactly as /p/** and `_is_owner`
    do, so removing someone ends their annotation access on the next request.
    """
    return principal.email_verified and deps.members.is_member(principal.email)


def _is_payload_object(name: str, private_prefix: str) -> bool:
    """Is this served object a private payload document (`_payload/**`)?

    The object name is relative to the bucket root; strip the configured
    private prefix first, then the payload namespace must be the first segment.
    This is the served-name check AN-CAP 3 asks for: `/p/_payload/<source>/...`
    maps to `<prefix>/_payload/<source>/...`, and only that prefix may be
    framed by its own origin.
    """
    cleaned = private_prefix.strip("/")
    if cleaned:
        if not name.startswith(f"{cleaned}/"):
            return False
        name = name[len(cleaned) + 1 :]
    return name == "_payload" or name.startswith("_payload/")


def _admin_actor(principal: Principal | None) -> str:
    """The actor string for an audit record: the verified email only."""
    return "" if principal is None else principal.email


def _profile_for(deps: Dependencies, record: Any) -> MemberProfile | None:
    """The invitee's role and groups, from the live directory or the record.

    A newly added member is already in Firestore, but the test directory is not
    written by the admin store; the record is the same data and keeps the fake
    and production paths honest.
    """
    profile = deps.members.profile(record.email)
    if profile is not None:
        return profile
    return MemberProfile(
        email=record.email,
        role=record.role,
        groups=frozenset(record.groups),
    )


def _member_with_invite(deps: Dependencies, fallback: Any) -> Any:
    """Re-read the member so the response carries the invite status just set."""
    if deps.admin is None:
        return fallback
    try:
        return deps.admin.member(fallback.email) or fallback
    except Exception:
        return fallback


def _invite_cooldown_remaining(record: Any, seconds: int) -> int:
    """Seconds until a resend is allowed, or 0 when no successful send exists."""
    stamp = getattr(record, "invite_sent_at", None)
    if seconds <= 0 or not isinstance(stamp, str) or not stamp:
        return 0
    try:
        sent = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return 0
    if sent.tzinfo is None:
        sent = sent.replace(tzinfo=UTC)
    remaining = seconds - (datetime.now(UTC) - sent).total_seconds()
    if remaining <= 0:
        return 0
    return max(1, int(remaining))


def _send_invite(
    deps: Dependencies,
    limiter: InviteRateLimiter,
    member: Any,
    actor: str,
    *,
    already_counted: bool = False,
) -> dict[str, object]:
    """Attempt one invitation and record only its status.

    The recipient's project names live only in the message. Nothing in this
    function logs them, and the audit record carries the status alone.
    """
    if not already_counted and not limiter.allow(actor):
        result = InviteResult("failed", "rate_limited")
    elif deps.invites is None:
        result = InviteResult("disabled")
    else:
        try:
            profile = _profile_for(deps, member)
        except Exception as exc:
            logger.error("event=invite_failed reason=%s", type(exc).__name__)
            profile = None
        if profile is None:
            result = InviteResult("failed", "profile_unavailable")
        else:
            try:
                content = InviteContent(
                    to=member.email,
                    inviter=actor,
                    projects=tuple(project_titles(deps.access.listings(profile))),
                    site_origin=deps.settings.site_origin,
                    from_name=deps.settings.invite_from_name,
                )
                result = deps.invites.send(content)
            except Exception as exc:
                logger.error("event=invite_failed reason=%s", type(exc).__name__)
                result = InviteResult("failed", "transport")
    if deps.admin is not None:
        try:
            deps.admin.record_invite(member.email, result.status, actor)
        except Exception as exc:
            code = exc.code if isinstance(exc, AdminError) else type(exc).__name__
            logger.info("event=reject scope=admin action=invite_member reason=%s", code)
    logger.info(
        "event=%s scope=admin action=invite_member status=%s by=%s",
        "allow" if result.status == "sent" else "reject",
        result.status,
        actor,
    )
    body: dict[str, object] = {"status": result.status}
    if result.reason is not None:
        body["reason"] = result.reason
    return body


def _valid_share_id(value: object) -> bool:
    """A short share id is URL-safe base64; reject anything else before a lookup."""
    return isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value))


def _record_share(deps: Dependencies, action: str, share: Share, actor: str) -> None:
    """Append a share mint/revoke to the owner's change log.

    The target is the SHORT id, never the token: the full credential must not
    reach an audit document or a read-only admin response.
    """
    if deps.admin is None:
        return
    try:
        deps.admin.record_share(action, f"share:{_short_share_id(share.token)}", actor)
    except Exception:  # the share already succeeded; the audit must not undo it
        logger.warning("event=error scope=admin action=record_share")


def _share_item_prefix(section: str, source: str, slug: str) -> str | None:
    """The object prefix a token may reach: `<section>/<source>/<slug>/_doc`, or None.

    Validated with `safe_prefix`, the same segment allowlist a served path
    passes. `section` and `source` must each be a single segment (`source:
    "a/b"` would let one token's prefix overlap another's); `slug` may be
    several, because the hub's slugs are (`hub/research/soa-agentic-se`).

    The stored item address is `<section>/<source>/<slug>/`
    (`site/src/lib/frame-content.mjs: routeFor`), but that directory holds the
    hub's *member frame* -- members' navigation and absolute `/p/...` links --
    not the item's bytes. A share holder is signed out, so serving the frame
    would render empty and disclose every private item's title. SEAM-S1 (amended
    2026-10-03) therefore confines a token to the item's self-contained
    document namespace, `<section>/<source>/<slug>/_doc/`; the section is stored
    so this prefix can be built without a bucket `list`.
    """
    try:
        clean_section = safe_prefix(section)
        clean_source = safe_prefix(source)
        clean_slug = safe_prefix(slug)
    except UnsafePath:
        return None
    if "/" in clean_section or "/" in clean_source:
        return None
    return f"{clean_section}/{clean_source}/{clean_slug}/_doc"


def _share_url(settings: Settings, token: str) -> str:
    """The URL a caller hands out. Relative unless a base is configured."""
    base = settings.share_base_url
    return f"{base}/s/{token}/" if base else f"/s/{token}/"


def _short_share_id(token: str) -> str:
    """A display id for a token: enough to tell rows apart, not the credential."""
    return token[:SHARE_ID_CHARS]


def _is_int(value: object) -> bool:
    """`bool` is an `int` in Python; a boolean bound is not an integer bound."""
    return isinstance(value, int) and not isinstance(value, bool)


def _text_quote_selector(value: object) -> TextQuoteSelector | None:
    """Validate a `TextQuoteSelector`, or None when it is malformed.

    The type must be exactly `TextQuoteSelector`; `exact` is required and
    1-2000 chars; `prefix`/`suffix` default to empty and are at most 64 chars.
    """
    if not isinstance(value, dict) or value.get("type") != QUOTE_SELECTOR_TYPE:
        return None
    exact = value.get("exact")
    prefix = value.get("prefix", "")
    suffix = value.get("suffix", "")
    if not isinstance(exact, str) or not 1 <= len(exact) <= MAX_EXACT_CHARS:
        return None
    if not isinstance(prefix, str) or len(prefix) > MAX_CONTEXT_CHARS:
        return None
    if not isinstance(suffix, str) or len(suffix) > MAX_CONTEXT_CHARS:
        return None
    return TextQuoteSelector(exact=exact, prefix=prefix, suffix=suffix)


# Sentinel: `None` is a valid absent position, so malformed needs its own value.
_MALFORMED_POSITION = object()


def _text_position_selector(value: object) -> object:
    """Validate an optional `TextPositionSelector`, or refuse.

    Absent (`None`) is valid and returns None. A present value must be a
    `TextPositionSelector` with integer `start`/`end` (not `bool`) and
    `0 <= start <= end`, else `_MALFORMED_POSITION`.
    """
    if value is None:
        return None
    if not isinstance(value, dict) or value.get("type") != POSITION_SELECTOR_TYPE:
        return _MALFORMED_POSITION
    start = value.get("start")
    end = value.get("end")
    if not _is_int(start) or not _is_int(end) or start < 0 or start > end:
        return _MALFORMED_POSITION
    return TextPositionSelector(start=start, end=end)


def _annotation_fields(payload: dict) -> dict | None:
    """Validate a create body into Annotation fields, or None when malformed.

    Item identity uses the shares' segment allowlist: `section`/`source` single
    safe segments, `slug` one or more. Bounds and the intent enum are enforced
    here (AN-STORE). The returned dict excludes `id`, `member`, `created` and
    `updated`, which the route mints from the server and the verified session.
    """
    section = payload.get("section")
    source = payload.get("source")
    slug = payload.get("slug")
    if not all(isinstance(value, str) for value in (section, source, slug)):
        return None
    try:
        clean_section = safe_prefix(section)
        clean_source = safe_prefix(source)
        clean_slug = safe_prefix(slug)
    except UnsafePath:
        return None
    # `section` and `source` are single segments; a slash would let one item's
    # identity overlap another's (the same rule as `_share_item_prefix`).
    if "/" in clean_section or "/" in clean_source:
        return None

    selector = _text_quote_selector(payload.get("selector"))
    if selector is None:
        return None

    declared_quote = payload.get("quote")
    if declared_quote is not None and declared_quote != selector.exact:
        # `quote` is a convenience copy of `selector.exact` (AN-STORE). A body
        # that disagrees with itself is refused rather than silently choosing
        # one of the two values.
        return None

    position = _text_position_selector(payload.get("position"))
    if position is _MALFORMED_POSITION:
        return None

    comment = payload.get("comment", "")
    if not isinstance(comment, str) or len(comment) > MAX_COMMENT_CHARS:
        return None

    intent = payload.get("intent", DEFAULT_INTENT)
    if not isinstance(intent, str) or intent not in ANNOTATION_INTENTS:
        return None

    tags = payload.get("tags", [])
    if not isinstance(tags, list) or len(tags) > MAX_TAGS:
        return None
    clean_tags: list[str] = []
    for tag in tags:
        if not isinstance(tag, str) or len(tag) > MAX_TAG_CHARS:
            return None
        clean_tags.append(tag)

    return {
        "section": clean_section,
        "source": clean_source,
        "slug": clean_slug,
        "selector": selector,
        "position": position,
        "quote": selector.exact,
        "comment": comment,
        "intent": intent,
        "tags": tuple(clean_tags),
    }


def _annotation_filters(
    query_params: QueryParams,
) -> tuple[str | None, str | None, str | None] | None:
    """The `?intent=`/`?source=`/`?slug=` list filters, or None when malformed.

    `intent` must be in the enum; `source` a single safe segment and `slug` one
    or more, validated with the same allowlist as item identity, so a filter
    cannot smuggle traversal into a query the store then runs.
    """
    intent = query_params.get("intent")
    if intent is not None and (not intent or intent not in ANNOTATION_INTENTS):
        return None

    source = query_params.get("source")
    if source is not None:
        try:
            source = safe_prefix(source)
        except UnsafePath:
            return None
        if not source or "/" in source:
            return None

    slug = query_params.get("slug")
    if slug is not None:
        try:
            slug = safe_prefix(slug)
        except UnsafePath:
            return None

    return intent, source, slug


def _annotation_row(
    annotation: Annotation, *, include_content: bool = True, export_state: dict | None = None
) -> dict:
    """One list row.

    `include_content=False` is the owner moderating another member's note: the
    row carries the metadata needed to identify and delete it (id, member, item,
    intent, dates) but NOT the note's quote, comment, selector or tags. A
    non-owner's list is always their own rows (`list_for`), so this is only ever
    the owner's view of a member's row. `export_state` is the notes-export state
    (AN-SYNC-5) when the subsystem is configured.
    """
    metadata = {
        "id": annotation.id,
        "member": annotation.member,
        "section": annotation.section,
        "source": annotation.source,
        "slug": annotation.slug,
        "intent": annotation.intent,
        "created": annotation.created.isoformat(),
        "updated": annotation.updated.isoformat(),
    }
    if export_state is not None:
        metadata["export"] = export_state
    if not include_content:
        return {**metadata, "redacted": True}
    position = annotation.position
    return {
        **metadata,
        "selector": {
            "type": QUOTE_SELECTOR_TYPE,
            "exact": annotation.selector.exact,
            "prefix": annotation.selector.prefix,
            "suffix": annotation.selector.suffix,
        },
        "position": None
        if position is None
        else {
            "type": POSITION_SELECTOR_TYPE,
            "start": position.start,
            "end": position.end,
        },
        "quote": annotation.quote,
        "comment": annotation.comment,
        "tags": list(annotation.tags),
    }


def _short_annotation_id(annotation_id: str) -> str:
    """A display id for an annotation: enough to tell rows apart, not the id."""
    return annotation_id[:ANNOTATION_ID_CHARS]


def _valid_annotation_id(annotation_id: object) -> bool:
    """True when `annotation_id` is a well-formed server-minted id.

    Guards the DELETE path segment against the log-grammar/newline forgery in
    RT6-08: a value that is not `[A-Za-z0-9_-]{1,64}` is refused with a fixed,
    value-free log line before it can be logged or looked up.
    """
    return isinstance(annotation_id, str) and bool(_ANNOTATION_ID_PATTERN.match(annotation_id))


def _notes_sync_configured(deps: Dependencies) -> bool:
    """True only when the notes-export subsystem is wired and enabled."""
    return deps.notes_sync is not None and deps.notes_sync.enabled


def _enqueue_notes_export(deps: Dependencies, section: str, source: str, slug: str) -> None:
    """After a successful Firestore write, queue a repo update (AN-SYNC-1).

    A no-op when the subsystem is unconfigured, so a dormant gate behaves exactly
    as it did before D18.
    """
    if deps.notes_sync is None:
        return
    deps.notes_sync.enqueue(section, source, slug)
    _kick_drain(deps)


def _kick_drain(deps: Dependencies) -> None:
    """Schedule a drain on the running loop's executor (fire-and-forget).

    A cold instance should not wait for the background loop's next tick after
    the request that queued the job. Best-effort: the queue is in Firestore, so
    a failure here only delays the write (Dissenter B2).
    """
    sync = deps.notes_sync
    if sync is None or not sync.enabled:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    def _safe_drain() -> None:
        try:
            sync.drain()
        except Exception as exc:  # never let a background failure log raw
            logger.warning("event=error scope=notes_sync action=drain error=%s", sanitize_error(exc))

    loop.run_in_executor(None, _safe_drain)


async def _notes_sync_loop(deps: Dependencies) -> None:
    """Drain due export jobs while the instance is warm (ADR-0022 D18).

    The queue lives in Firestore, so a recycled instance loses no work: the next
    warm instance (or its startup) resumes. Draining under genuinely zero traffic
    is the recorded limitation; a scheduler ping is the follow-up.
    """
    sync = deps.notes_sync
    if sync is None:
        return
    while True:
        try:
            await asyncio.to_thread(sync.drain)
        except Exception as exc:  # any drain failure is retried by the queue itself
            logger.warning("event=error scope=notes_sync action=drain error=%s", sanitize_error(exc))
        await asyncio.sleep(NOTES_SYNC_POLL_SECONDS)

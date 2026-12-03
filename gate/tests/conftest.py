"""Fakes and fixtures.

There are no cloud credentials in this environment and none may be created, so
every collaborator is an in-memory fake implementing the same Protocol the
production class does. The Firestore emulator was not used: it is a Java
program and no JVM is installed here (see the handoff).

The single most important device in this file is `request_headers`. It sends
every authorisation test twice:

  * `hosting` -- as Firebase Hosting would deliver it, which means EVERY COOKIE
    EXCEPT `__session` IS STRIPPED (ADR-0004);
  * `direct`  -- as anyone on the internet can deliver it to the service's
    *.run.app URL, because the invoker is `allUsers`.

A gate that named its cookie anything else would pass every `direct` case and
fail every `hosting` one, which is exactly the failure ADR-0004 warns about,
made visible in CI instead of at Checkpoint 4.
"""

from __future__ import annotations

import io
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app.access import AccessItem, AccessPolicy, AccessRule, ItemCatalog, StaticAccessMap
from app.admin import StaticAdminStore
from app.annotations import StaticAnnotationStore
from app.auth import Principal, TokenRejected, principal_from_claims
from app.config import Settings
from app.invites import InviteContent, InviteRateLimiter, InviteResult
from app.main import Dependencies, create_app, logger
from app.members import StaticMemberDirectory
from app.serve import StoredObject, guess_content_type
from app.shares import StaticShareStore

MEMBER_EMAIL = "djjay@vt.edu"
OTHER_MEMBER_EMAIL = "cbrown@vt.edu"
NON_MEMBER_EMAIL = "djjay0131@gmail.com"  # SEAM-3's documented matching trap.

# The two private items Phase 3 puts behind the gate (SEAM-7), at their /p/**
# object names.
PRIVATE_OBJECTS = {
    "phd/milestones/index.html": b"<h1>Milestone tracker</h1>",
    "phd/committee-dossier/index.html": b"<h1>Committee dossier</h1>",
    "assets/private.css": b"body{color:#0F5C5A}",
    # The same items as a share sees them. SEAM-S1 was amended 2026-10-03: a
    # share serves the item's self-contained `_doc/` namespace, NOT the member
    # frame at `<section>/<source>/<slug>/`, so a token for ("phd",
    # "phd-milestones", "committee-dossier") reaches exactly
    # `phd/phd-milestones/committee-dossier/_doc/` and nothing beside it.
    "phd/phd-milestones/committee-dossier/_doc/index.html": b"<h1>Committee dossier</h1>",
    "phd/phd-milestones/committee-dossier/_doc/private.css": b"body{color:#0F5C5A}",
    # A non-HTML entry and a non-`index.html` document entry. The stored `entry`
    # names the file the token root serves, so the object's real content type
    # wins: a `pdf` entry is served as `application/pdf`, not `text/html` over
    # PDF bytes (SEAM-S1, amended again 2026-10-03).
    "phd/phd-milestones/committee-dossier/_doc/anthropic-fellow.pdf": b"%PDF-1.4\n%fake pdf bytes\n",
    "phd/phd-milestones/committee-dossier/_doc/dossier.html": b"<h1>Dossier entry</h1>",
    "phd/phd-milestones/milestones/_doc/index.html": b"<h1>Milestone tracker</h1>",
    "phd/phd-milestones/milestones/_doc/private.css": b"body{color:#0F5C5A}",
    "cv/cv/academic/_doc/index.html": b"<h1>Academic CV</h1>",
    # The member frame and the payload namespace exist in the bucket for a
    # member under /p/, but they sit OUTSIDE any token's `_doc/` prefix: the
    # frame carries the whole private nav, and the payload is a sibling of the
    # item directory. A share must reach neither.
    "phd/phd-milestones/committee-dossier/index.html": b"<h1>Member frame (must not serve)</h1>",
    "phd/phd-milestones/committee-dossier/_payload/hidden.html": b"<h1>Item payload (must not serve)</h1>",
    # An item-local payload at the `_payload/<source>/...` shape. A direct (not
    # traversal) `/s/<token>/_payload/<source>/...` request resolves inside the
    # token's `_doc/` prefix -- `<...>/_doc/_payload/<source>/...`, a miss -- and
    # if the `_doc` suffix were ever dropped it would resolve to this object and
    # be served. The test below watches the fetched name, not only the status.
    "phd/phd-milestones/committee-dossier/_payload/phd-milestones/site/committee.html": (
        b"<h1>Item payload namespace (must not serve)</h1>"
    ),
    "_payload/phd-milestones/site/committee.html": b"<h1>Shared payload (must not serve)</h1>",
    # Siblings the committee-dossier token must never reach: the same source
    # under a DIFFERENT section (`projects`), and a slug that extends the
    # token's slug by a string prefix (`committee-dossier-evil`).
    "projects/phd-milestones/internal-notes/_doc/index.html": b"<h1>Internal notes</h1>",
    "phd/phd-milestones/committee-dossier-evil/_doc/index.html": b"<h1>Evil sibling</h1>",
}

HOSTING_HEADERS = {
    "host": "jason.cusati.us",
    "x-forwarded-proto": "https",
    "x-forwarded-for": "203.0.113.5",
}
DIRECT_HEADERS = {"host": "hub-gate-abcdef1234-ue.a.run.app"}

# What GATE_ALLOWED_ORIGINS carries in production, modelled here.
#
# DERIVED from the two header sets above rather than written out again, for the
# same reason origin_header() is: the gate answers on BOTH origins because the
# Cloud Run invoker is `allUsers` (ADR-0004), and a test that hard-coded one of
# them would prove the CSRF check works on that one only -- which is the failure
# the ADR warns about. The real value is rendered by Terraform; see the handoff
# for its name and shape.
ALLOWED_ORIGINS = frozenset({f"https://{HOSTING_HEADERS['host']}", f"https://{DIRECT_HEADERS['host']}"})


class FakeVerifier:
    """In-memory stand-in for the Firebase Admin SDK."""

    def __init__(self) -> None:
        self.id_tokens: dict[str, dict] = {}
        self.session_cookies: dict[str, dict] = {}
        self.expired_id_tokens: set[str] = set()
        self.expired_sessions: set[str] = set()
        self.revoked_sessions: set[str] = set()
        self.minted: list[tuple[str, timedelta]] = []
        # Every cookie this verifier was ASKED about, recorded before any
        # decision. tests/test_signout.py asserts it stays empty across
        # /session/end: a sign-out that looks at the session can be timed, and
        # a route that can be timed is an existence oracle (C29).
        self.verified: list[str] = []

    def add_user(self, token: str, email: str, *, email_verified: bool = True) -> str:
        self.id_tokens[token] = {
            "email": email,
            "email_verified": email_verified,
            "sub": f"uid-{token}",
        }
        return token

    def issue_session(self, token: str) -> str:
        """Mint a session cookie directly, as POST /session would have."""
        return self.create_session_cookie(token, timedelta(days=14))

    def verify_id_token(self, id_token: str) -> Principal:
        if id_token in self.expired_id_tokens:
            raise TokenRejected("expired_id_token")
        claims = self.id_tokens.get(id_token)
        if claims is None:
            raise TokenRejected("invalid_id_token")
        return principal_from_claims(claims)

    def create_session_cookie(self, id_token: str, expires_in: timedelta) -> str:
        claims = self.id_tokens.get(id_token)
        if claims is None:
            raise TokenRejected("invalid_id_token")
        cookie = f"session-for-{id_token}"
        self.session_cookies[cookie] = claims
        self.minted.append((cookie, expires_in))
        return cookie

    def verify_session_cookie(self, cookie: str, *, check_revoked: bool) -> Principal:
        self.verified.append(cookie)
        if cookie in self.expired_sessions:
            raise TokenRejected("expired_session")
        if check_revoked and cookie in self.revoked_sessions:
            raise TokenRejected("revoked_session")
        claims = self.session_cookies.get(cookie)
        if claims is None:
            raise TokenRejected("invalid_session")
        return principal_from_claims(claims)


class FakeStore:
    """In-memory private bucket that records every lookup it is asked for."""

    def __init__(self, objects: dict[str, bytes] | None = None) -> None:
        self.objects = dict(objects or {})
        self.fetches: list[str] = []

    def fetch(self, name: str) -> StoredObject | None:
        self.fetches.append(name)
        data = self.objects.get(name)
        if data is None:
            return None
        return StoredObject(
            name=name,
            size=len(data),
            content_type=guess_content_type(name),
            chunks=lambda: iter([data]),
        )


class RecordingInviteSender:
    """A fake transport: records content; never touches the network."""

    def __init__(self, *, status: str = "sent", reason: str | None = None) -> None:
        self.status = status
        self.reason = reason
        self.sent: list[InviteContent] = []

    def send(self, content: InviteContent) -> InviteResult:
        self.sent.append(content)
        return InviteResult(self.status, self.reason)


@pytest.fixture
def invite_sender() -> RecordingInviteSender:
    return RecordingInviteSender()


@pytest.fixture
def settings() -> Settings:
    return Settings(
        private_bucket="cusati-hub-private",
        project_id="cusati-hub",
        private_prefix="",
        members_collection="members",
        session_days=14,
        check_revoked=True,
        log_object_paths=False,
        allowed_origins=ALLOWED_ORIGINS,
    )


@pytest.fixture
def verifier() -> FakeVerifier:
    return FakeVerifier()


@pytest.fixture
def store() -> FakeStore:
    return FakeStore(PRIVATE_OBJECTS)


@pytest.fixture
def members() -> StaticMemberDirectory:
    # MEMBER_EMAIL is the owner (D3: djjay@vt.edu has role: owner);
    # OTHER_MEMBER_EMAIL is a plain member -- the "cannot mint or revoke" case.
    return StaticMemberDirectory({MEMBER_EMAIL, OTHER_MEMBER_EMAIL}, owners={MEMBER_EMAIL})


@pytest.fixture
def shares() -> StaticShareStore:
    return StaticShareStore()


@pytest.fixture
def annotations() -> StaticAnnotationStore:
    return StaticAnnotationStore()


def _item(section: str, source: str, slug: str, *, visibility: str = "private") -> AccessItem:
    return AccessItem(
        section=section,
        source=source,
        slug=slug,
        title=f"{slug} title",
        format="html",
        visibility=visibility,
        href=f"/p/{section}/{source}/{slug}/",
        entry="index.html",
    )


@pytest.fixture
def access() -> StaticAccessMap:
    # The route tests inherited from main use their own object paths; the
    # catalog maps each one to a synthetic item. Access rules are exercised in
    # tests/test_access.py with synthetic names too.
    items = {
        item.key: item
        for item in (
            _item("section-test", "source-test", "item-a"),
            _item("section-test", "source-test", "item-b"),
        )
    }
    # Annotation tests name the fixture items by key. Derive those keys from the
    # inherited fixture bucket rather than repeating private path names here.
    for name in PRIVATE_OBJECTS:
        parts = name.split("/")
        if name.startswith(("_payload/", "_hub/")) or len(parts) < 3:
            continue
        derived = _item(*parts[:3])
        items.setdefault(derived.key, derived)
    # Derive the object map from the fixture bucket so this branch adds no new
    # private path names. The item keys are synthetic.
    objects = {
        name: ("section-test/source-test/item-a",) for name in PRIVATE_OBJECTS if not name.startswith("_hub/")
    }
    policy = AccessPolicy(default=AccessRule(member=True), sections={}, sources={}, items={})
    return StaticAccessMap(ItemCatalog(items=items, objects=objects), policy)


@pytest.fixture
def admin_store() -> StaticAdminStore:
    return StaticAdminStore(
        members=[
            {"email": MEMBER_EMAIL, "role": "owner", "groups": []},
            {"email": OTHER_MEMBER_EMAIL, "role": "member", "groups": ["committee"]},
        ]
    )


@pytest.fixture
def deps(
    settings, verifier, members, store, shares, annotations, access, admin_store, invite_sender
) -> Dependencies:
    return Dependencies(
        settings=settings,
        verifier=verifier,
        members=members,
        store=store,
        shares=shares,
        annotations=annotations,
        access=access,
        admin=admin_store,
        invites=invite_sender,
        invite_limiter=InviteRateLimiter(max_events=100, window_seconds=60),
    )


@pytest.fixture
def client(deps) -> TestClient:
    # raise_server_exceptions=False so the registered 500 handler is exercised
    # rather than the exception being re-raised into the test.
    return TestClient(create_app(deps), raise_server_exceptions=False)


@pytest.fixture(params=["hosting", "direct"])
def transport(request) -> str:
    """Every authorisation test runs through Hosting AND against run.app."""
    return request.param


def request_headers(transport: str, cookies: dict[str, str] | None = None) -> dict[str, str]:
    """Build request headers for one transport, modelling what it forwards."""
    headers = dict(HOSTING_HEADERS if transport == "hosting" else DIRECT_HEADERS)
    jar = dict(cookies or {})
    if transport == "hosting":
        # ADR-0004: Firebase Hosting forwards only `__session` to a Cloud Run
        # rewrite and strips every other cookie.
        jar = {name: value for name, value in jar.items() if name == "__session"}
    if jar:
        headers["cookie"] = "; ".join(f"{name}={value}" for name, value in jar.items())
    return headers


def origin_header(transport: str) -> str:
    """The `Origin` a browser sends for a SAME-ORIGIN POST on this transport.

    It is derived from the same host `request_headers` uses, so the two cannot
    drift: the gate compares Origin against the host the request was addressed
    to, and a test that hard-coded one domain would only ever prove the check
    works on that domain -- which is the failure ADR-0004 warns about, since the
    invoker is `allUsers` and both hosts are real.
    """
    headers = HOSTING_HEADERS if transport == "hosting" else DIRECT_HEADERS
    return f"https://{headers['host']}"


def through_the_gates_own_handler(call) -> str:
    """Run `call` with the gate's OWN log handler writing into a buffer.

    NOT caplog, and the difference is the whole point. pytest's caplog attaches
    its own handler and forces propagation -- which is precisely what production
    lacked for four revisions and 48 hours while every logging test passed, so
    not one `event=` line reached Cloud Logging and both log-based metrics were
    dead on arrival. A caplog assertion passes whether or not the gate can log at
    all. This one fails if the gate's logging is misconfigured, because it writes
    through the handler the gate configured for itself.

    Lives here so the sign-out tests and the client-event tests share one copy;
    tests/test_logging_config.py is the file that proves the pattern.
    """
    handler = next(h for h in logger.handlers if getattr(h, "_hub_gate_handler", False))
    buffer = io.StringIO()
    original, handler.stream = handler.stream, buffer
    try:
        call()
    finally:
        handler.stream = original
    return buffer.getvalue()


@pytest.fixture
def member_session(verifier) -> str:
    token = verifier.add_user("member-token", MEMBER_EMAIL)
    return verifier.issue_session(token)


@pytest.fixture
def non_member_session(verifier) -> str:
    token = verifier.add_user("outsider-token", NON_MEMBER_EMAIL)
    return verifier.issue_session(token)


@pytest.fixture
def other_member_session(verifier) -> str:
    """A member without `role: owner` -- the non-owner refusal case (D3)."""
    token = verifier.add_user("other-member-token", OTHER_MEMBER_EMAIL)
    return verifier.issue_session(token)

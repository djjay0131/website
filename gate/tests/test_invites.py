"""D34 / ADR-0031: member invitation emails.

The boundaries here mirror the admin suite:

  * owner-only and origin-checked;
  * the membership write survives a sender failure;
  * the audit record and the response carry status, never project names;
  * only projects the invitee can actually open are named;
  * header, recipient and HTML injection are refused or escaped;
  * a resend is rate-limited, and a disabled sender sends nothing.
"""

from __future__ import annotations

import base64
from dataclasses import replace

from conftest import (
    MEMBER_EMAIL,
    OTHER_MEMBER_EMAIL,
    RecordingInviteSender,
    origin_header,
    request_headers,
    through_the_gates_own_handler,
)
from fastapi.testclient import TestClient

from app.access import AccessItem, AccessPolicy, AccessRule, ItemCatalog, StaticAccessMap
from app.invites import (
    DEFAULT_SUBJECT,
    GMAIL_SEND_URL,
    TOKEN_URL,
    GmailInviteSender,
    InviteContent,
    InviteRateLimiter,
    project_title,
    project_titles,
    safe_email,
)
from app.main import create_app


def _write_headers(transport, session):
    return {
        **request_headers(transport, {"__session": session}),
        "origin": origin_header(transport),
        "content-type": "application/json",
    }


def _item(source: str, slug: str, title: str) -> AccessItem:
    return AccessItem(
        section="projects",
        source=source,
        slug=slug,
        title=title,
        format="html",
        visibility="private",
        href=f"/p/projects/{source}/{slug}/",
        entry="index.html",
    )


def _client(deps, **changes):
    return TestClient(create_app(replace(deps, **changes)), raise_server_exceptions=False)


def _visible_policy() -> StaticAccessMap:
    items = {
        item.key: item
        for item in (
            _item("visible", "overview", "Visible Project: Overview"),
            _item("visible", "details", "Visible Project: Details"),
            _item("hidden", "overview", "Hidden Project: Overview"),
        )
    }
    policy = AccessPolicy(
        default=AccessRule(),
        sections={},
        sources={"visible": AccessRule(member=True)},
        items={},
    )
    return StaticAccessMap(ItemCatalog(items=items, objects={}), policy)


def test_add_invite_names_only_visible_projects_and_records_status(
    deps, invite_sender, member_session, transport, admin_store
):
    client = _client(deps, access=_visible_policy())
    headers = _write_headers(transport, member_session)
    holder: dict[str, object] = {}
    log = through_the_gates_own_handler(
        lambda: holder.setdefault(
            "response",
            client.post(
                "/admin/members",
                headers=headers,
                json={
                    "email": "invitee@example.org",
                    "role": "member",
                    "groups": [],
                    "send_invite": True,
                },
            ),
        )
    )
    response = holder["response"]

    assert response.status_code == 200
    body = response.json()
    assert body["invite"]["status"] == "sent"
    assert body["member"]["invite_status"] == "sent"
    assert body["member"]["invite_sent_at"]

    assert len(invite_sender.sent) == 1
    content = invite_sender.sent[0]
    assert content.to == "invitee@example.org"
    assert content.inviter == MEMBER_EMAIL
    assert MEMBER_EMAIL in content.text()
    assert content.signin_url == "https://jason.cusati.us/signin/"
    assert "invitee@example.org" in content.text()
    assert content.projects == ("Visible Project",)
    assert "Visible Project" in content.text()
    assert "Hidden Project" not in content.text()
    assert "Hidden Project" not in content.html_body()

    record = admin_store.member("invitee@example.org")
    assert record is not None and record.invite_status == "sent"
    assert [row["action"] for row in admin_store.audit_rows[:2]] == [
        "invite_member",
        "add_member",
    ]
    assert admin_store.audit_rows[0]["after"]["invite_status"] == "sent"
    assert admin_store.audit_rows[0]["after"]["invite_sent_at"]

    # The project names are in the message, not in the gate's response or log.
    assert "Visible Project" not in response.text
    assert "Hidden Project" not in response.text
    assert "Visible Project" not in log
    assert "Hidden Project" not in log
    assert "action=invite_member status=sent" in log


def test_a_member_cannot_add_or_invite(deps, invite_sender, other_member_session, transport):
    client = _client(deps)
    headers = _write_headers(transport, other_member_session)
    response = client.post(
        "/admin/members",
        headers=headers,
        json={"email": "sneaky@example.org", "send_invite": True},
    )

    assert response.status_code == 404
    assert invite_sender.sent == []


def test_add_without_send_invite_sends_nothing(deps, invite_sender, member_session, transport):
    client = _client(deps)
    headers = _write_headers(transport, member_session)
    response = client.post(
        "/admin/members",
        headers=headers,
        json={"email": "quiet@example.org", "role": "member", "groups": []},
    )

    assert response.status_code == 200
    assert "invite" not in response.json()
    assert response.json()["member"].get("invite_status") is None
    assert invite_sender.sent == []


def test_a_disabled_sender_records_disabled_and_sends_nothing(deps, member_session, transport, admin_store):
    client = _client(deps, invites=None)
    headers = _write_headers(transport, member_session)
    response = client.post(
        "/admin/members",
        headers=headers,
        json={"email": "disabled@example.org", "send_invite": True},
    )

    assert response.status_code == 200
    assert response.json()["invite"]["status"] == "disabled"
    record = admin_store.member("disabled@example.org")
    assert record is not None and record.invite_status == "disabled"
    assert admin_store.audit_rows[0]["after"]["invite_status"] == "disabled"
    assert client.get(
        "/admin/members", headers=request_headers(transport, {"__session": member_session})
    ).json()["invite"] == {"enabled": False}


def test_resend_is_owner_only_and_origin_checked(
    deps, invite_sender, member_session, other_member_session, transport, admin_store
):
    client = _client(deps)
    path = f"/admin/members/{OTHER_MEMBER_EMAIL}/invite"

    member = client.post(path, headers=_write_headers(transport, other_member_session))
    assert member.status_code == 404
    assert invite_sender.sent == []

    no_origin = client.post(path, headers=request_headers(transport, {"__session": member_session}))
    assert no_origin.status_code == 403

    owner = client.post(path, headers=_write_headers(transport, member_session))
    assert owner.status_code == 200
    assert len(invite_sender.sent) == 1
    assert invite_sender.sent[0].to == OTHER_MEMBER_EMAIL
    assert admin_store.audit_rows[0]["action"] == "invite_member"

    # A state-changing request without an accepted Origin is refused before
    # authentication, exactly like every other admin write.
    assert client.post(path).status_code == 403


def test_resend_cooldown_is_a_rate_limit(deps, invite_sender, member_session, transport):
    client = _client(deps)
    path = f"/admin/members/{OTHER_MEMBER_EMAIL}/invite"
    headers = _write_headers(transport, member_session)

    assert client.post(path, headers=headers).status_code == 200
    second = client.post(path, headers=headers)
    assert second.status_code == 429
    assert second.json()["status"] == "rate_limited"
    assert int(second.headers["retry-after"]) >= 1
    assert len(invite_sender.sent) == 1


def test_a_sender_failure_keeps_membership_and_records_failed(deps, member_session, transport, admin_store):
    failing = RecordingInviteSender(status="failed", reason="provider")
    client = _client(deps, invites=failing)
    headers = _write_headers(transport, member_session)
    response = client.post(
        "/admin/members",
        headers=headers,
        json={"email": "failure@example.org", "send_invite": True},
    )

    assert response.status_code == 200
    assert response.json()["invite"]["status"] == "failed"
    record = admin_store.member("failure@example.org")
    assert record is not None
    assert record.invite_status == "failed"
    assert record.invite_sent_at is None
    assert admin_store.audit_rows[0]["after"]["invite_status"] == "failed"


def test_header_and_recipient_injection_is_refused(
    deps, invite_sender, member_session, transport, admin_store
):
    client = _client(deps)
    headers = _write_headers(transport, member_session)
    response = client.post(
        "/admin/members",
        headers=headers,
        json={
            "email": "victim@example.org\r\nBcc: evil@example.org",
            "send_invite": True,
        },
    )

    assert response.status_code == 400
    assert admin_store.member("victim@example.org\r\nBcc: evil@example.org") is None
    assert invite_sender.sent == []

    assert safe_email("person@example.org") == "person@example.org"
    assert safe_email("Person <person@example.org>") is None
    assert safe_email("person@example.org\r\nBcc: evil@example.org") is None
    assert safe_email("not-an-address") is None


def test_html_is_escaped_and_headers_stay_clean():
    content = InviteContent(
        to="person@example.org",
        inviter="owner@example.org",
        projects=("<script>alert(1)</script>", "Safe\nBcc: evil@example.org"),
    )
    body = content.html_body()
    assert "<script>" not in body
    assert "&lt;script&gt;" in body
    assert "Bcc:" in body  # in the message body only, flattened to one line

    message = content.message("owner@example.org")
    assert message["To"] == "person@example.org"
    assert message["Subject"] == DEFAULT_SUBJECT
    headers, _, _ = message.as_string().partition("\n\n")
    assert "\nBcc:" not in headers
    assert "\r" not in headers


def test_project_title_matches_the_private_build_shapes():
    assert project_title(["Alpha Study: Overview"], "alpha") == "Alpha Study"
    assert (
        project_title(["Alpha Study \u2014 Overview", "Alpha Study \u2014 Details"], "alpha") == "Alpha Study"
    )
    assert project_title([], "my-project") == "My project"
    assert project_title(["Overview", "Details"], "my-project") == "My project"


def test_project_titles_exclude_documents_public_items_and_the_hub():
    items = [
        _item("visible", "overview", "Visible Project: Overview"),
        AccessItem(
            section="cv",
            source="cv",
            slug="academic",
            title="Academic CV",
            format="pdf",
            visibility="private",
            href=None,
            entry="index.html",
        ),
        AccessItem(
            section="projects",
            source="public",
            slug="overview",
            title="Public Project: Overview",
            format="html",
            visibility="public",
            href=None,
            entry="index.html",
        ),
        AccessItem(
            section="research",
            source="hub",
            slug="page",
            title="Hub Page: Overview",
            format="html",
            visibility="private",
            href=None,
            entry="index.html",
        ),
    ]

    assert project_titles(items) == ["Visible Project"]


def test_rate_limiter_window_and_retry_after():
    now = [0.0]
    limiter = InviteRateLimiter(max_events=2, window_seconds=60, clock=lambda: now[0])

    assert limiter.allow("owner") is True
    now[0] = 1.0
    assert limiter.allow("owner") is True
    now[0] = 2.0
    assert limiter.allow("owner") is False
    assert limiter.retry_after("owner") >= 1
    now[0] = 62.0
    assert limiter.allow("owner") is True


class _Response:
    def __init__(self, status: int, body: dict) -> None:
        self.status_code = status
        self._body = body

    def json(self) -> dict:
        return self._body


class _Session:
    def __init__(self, send_status: int = 200) -> None:
        self.send_status = send_status
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if url == TOKEN_URL:
            return _Response(200, {"access_token": "short-lived", "expires_in": 3600})
        return _Response(self.send_status, {"id": "message-1"})


class _Secret:
    def __init__(self, value: str) -> None:
        self.value = value
        self.calls = 0

    def get(self, name: str) -> str:
        self.calls += 1
        return self.value


def test_gmail_sender_builds_a_raw_message_and_never_uses_the_secret_as_text():
    secret = _Secret('{"client_id":"id","client_secret":"client-secret","refresh_token":"refresh-token"}')
    session = _Session()
    sender = GmailInviteSender(
        secret_name="invite-secret",
        from_email="owner@example.org",
        secret_reader=secret,
        http=session,
    )
    content = InviteContent(
        to="person@example.org",
        inviter="owner@example.org",
        projects=("Visible Project",),
    )

    result = sender.send(content)
    assert result.status == "sent"
    assert session.calls[0][0] == TOKEN_URL
    assert session.calls[1][0] == GMAIL_SEND_URL
    raw = session.calls[1][1]["json"]["raw"]
    decoded = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode()
    assert "person@example.org" in decoded
    assert "Visible Project" in decoded
    assert "client-secret" not in decoded
    assert "refresh-token" not in decoded
    assert secret.calls == 1


def test_gmail_sender_reports_a_provider_failure_without_raising():
    secret = _Secret('{"client_id":"id","client_secret":"client-secret","refresh_token":"refresh-token"}')
    session = _Session(send_status=500)
    sender = GmailInviteSender(
        secret_name="invite-secret",
        from_email="owner@example.org",
        secret_reader=secret,
        http=session,
    )

    result = sender.send(InviteContent(to="person@example.org", inviter="owner@example.org"))
    assert result.status == "failed"
    assert result.reason == "provider"


def test_resend_unknown_member_is_the_same_404(deps, member_session, transport):
    client = _client(deps)
    headers = _write_headers(transport, member_session)
    response = client.post("/admin/members/nobody@example.org/invite", headers=headers)
    assert response.status_code == 404

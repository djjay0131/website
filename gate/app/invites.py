"""Member invitation email (D34 / ADR-0031).

The invitation is a best-effort notification sent after the authoritative
membership write. It carries no token and grants nothing: the recipient still
signs in with the exact address the owner added.

Everything with a decision in it is a pure function or a Protocol with a fake,
so the whole module is testable with no network, no key and no cloud
credentials. The real Gmail client is lazy-imported and the secret is read
through the gate's existing Secret Manager transport.
"""

from __future__ import annotations

import base64
import html
import json
import logging
import re
import threading
import time
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from typing import Any, Protocol

from .access import AccessItem
from .members import normalise_email

logger = logging.getLogger("gate")

DEFAULT_SIGNIN_PATH = "/signin/"
DEFAULT_SUBJECT = "You've been invited to the research hub"
MAX_PROJECT_NAMES = 12
MAX_PROJECT_NAME_CHARS = 120
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 - a public endpoint, not a secret
GMAIL_SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_EMAIL = re.compile(r"\A[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+\Z")
_SPLIT_TITLE = re.compile(r"\s+[\u2014\u2013]\s+|:\s+")


class InviteError(Exception):
    """An invitation could not be built or sent. The code is safe to log."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def safe_email(value: object) -> str | None:
    """Return a header-safe recipient, or None.

    This is header safety, not deliverability validation: it rejects CR/LF and
    the display-name form, so an address cannot become a second header.
    """
    if not isinstance(value, str):
        return None
    key = normalise_email(value)
    if key is None or len(key) > 254:
        return None
    if _CONTROL.search(key) or any(ch in key for ch in "\r\n"):
        return None
    if not _EMAIL.fullmatch(key):
        return None
    local, _, domain = key.rpartition("@")
    if not local or not domain:
        return None
    return key


def one_line(value: object, limit: int = MAX_PROJECT_NAME_CHARS) -> str:
    """A display value flattened to one line and bounded."""
    text = _CONTROL.sub("", str(value if value is not None else ""))
    text = " ".join(text.replace("\r", " ").replace("\n", " ").split())
    return text[:limit].strip()


def _words(value: object) -> str:
    return " ".join(str(value or "").replace("-", " ").replace("_", " ").split()).strip()


def _title_from_source(source: str) -> str:
    text = _words(source)
    if not text:
        return "Project"
    return text[0].upper() + text[1:]


def _common_prefix(values: list[str]) -> str:
    if not values:
        return ""
    prefix = values[0]
    for value in values[1:]:
        at = 0
        while at < len(prefix) and at < len(value) and prefix[at] == value[at]:
            at += 1
        prefix = prefix[:at]
        if not prefix:
            break
    return prefix


def project_title(titles: Iterable[str], source: str = "") -> str:
    """Mirror the private build's project-name derivation.

    The invite and the Projects page must agree. This is the same rule as
    `site/src-private/lib/projects.mjs: projectTitle`, kept small and tested
    against the same shapes.
    """
    clean = [one_line(title) for title in titles if one_line(title)]
    if not clean:
        return _title_from_source(source)
    if len(clean) == 1:
        split = _SPLIT_TITLE.split(clean[0], maxsplit=1)
        if len(split) > 1 and len(split[0].strip()) >= 3:
            return split[0].strip()
    prefix = _common_prefix(clean).strip()
    cleaned = prefix.rstrip(" \t:\u2014\u2013-")
    if len(cleaned) >= 3:
        return cleaned
    first = _SPLIT_TITLE.split(clean[0], maxsplit=1)[0].strip()
    if 3 <= len(first) < len(clean[0]):
        return first
    return _title_from_source(source)


def project_titles(items: Iterable[AccessItem]) -> list[str]:
    """Display names of the private projects in the viewer's own listings.

    Public items and document collections are not projects. A name appears once,
    and a name the viewer cannot open never reaches this function because the
    caller passes the gate-filtered listing.
    """
    by_source: dict[str, list[str]] = {}
    for item in items:
        if item.section == "cv" or item.source == "hub" or item.visibility != "private":
            continue
        by_source.setdefault(item.source, []).append(item.title)
    names = [project_title(titles, source) for source, titles in by_source.items()]
    unique = sorted({one_line(name) for name in names if one_line(name)}, key=str.casefold)
    return unique[:MAX_PROJECT_NAMES]


@dataclass(frozen=True)
class InviteResult:
    status: str
    reason: str | None = None


class InviteSender(Protocol):
    def send(self, content: InviteContent) -> InviteResult: ...


@dataclass(frozen=True)
class InviteContent:
    """Everything the message says, all of it recipient-specific."""

    to: str
    inviter: str
    projects: tuple[str, ...] = ()
    site_origin: str = "https://jason.cusati.us"
    from_name: str = "Jason Cusati"
    sent_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    @property
    def signin_url(self) -> str:
        return f"{self.site_origin.rstrip('/')}{DEFAULT_SIGNIN_PATH}"

    def text(self) -> str:
        who = one_line(self.from_name) or "The hub owner"
        inviter = safe_email(self.inviter) or "the hub owner"
        lines = [
            "Hi,",
            "",
            f"{who} ({inviter}) invited you to the private research hub.",
            "",
            f"Sign in at {self.signin_url} and open Projects.",
            f"Use this exact address when you sign in: {self.to}",
            "",
            "What you can see:",
        ]
        if self.projects:
            lines.extend(f"  - {one_line(name)}" for name in self.projects)
        else:
            lines.append("  No projects are visible for this address yet.")
            lines.append("  The owner can grant access from Admin.")
        lines.extend(
            [
                "",
                "If you were not expecting this invitation, you can ignore this message.",
            ]
        )
        return "\n".join(lines) + "\n"

    def html_body(self) -> str:
        who = html.escape(one_line(self.from_name) or "The hub owner")
        inviter = html.escape(safe_email(self.inviter) or "the hub owner")
        recipient = html.escape(self.to)
        signin = html.escape(self.signin_url, quote=True)
        if self.projects:
            project_items = "".join(f"<li>{html.escape(one_line(name))}</li>" for name in self.projects)
            projects = f"<ul>{project_items}</ul>"
        else:
            projects = (
                "<p>No projects are visible for this address yet. The owner can grant access from Admin.</p>"
            )
        return (
            '<!doctype html><html lang="en"><body>'
            "<p>Hi,</p>"
            f"<p>{who} ({inviter}) invited you to the private research hub.</p>"
            f'<p>Sign in at <a href="{signin}">{signin}</a> and open Projects.<br>'
            f"Use this exact address when you sign in: <strong>{recipient}</strong></p>"
            "<h2>What you can see</h2>"
            f"{projects}"
            "<p>If you were not expecting this invitation, you can ignore this message.</p>"
            "</body></html>"
        )

    def message(self, from_email: str) -> EmailMessage:
        sender = safe_email(from_email)
        if sender is None:
            raise InviteError("invalid_sender")
        recipient = safe_email(self.to)
        if recipient is None:
            raise InviteError("invalid_recipient")
        from_name = one_line(self.from_name)
        if _CONTROL.search(from_name) or "\r" in from_name or "\n" in from_name:
            raise InviteError("invalid_sender_name")
        message = EmailMessage()
        message["From"] = formataddr((from_name, sender)) if from_name else sender
        message["To"] = recipient
        message["Subject"] = DEFAULT_SUBJECT
        message["Date"] = formatdate(localtime=False)
        message["Message-ID"] = make_msgid(domain=sender.rpartition("@")[2] or "localhost")
        message.set_content(self.text())
        message.add_alternative(self.html_body(), subtype="html")
        return message


class InviteRateLimiter:
    """A per-actor sliding window, held in this process only.

    Cloud Run can run more than one instance, so this is a burst brake rather
    than the only limit: the member document's cooldown is the durable one.
    """

    def __init__(
        self,
        *,
        max_events: int = 20,
        window_seconds: int = 60,
        clock: Any = time.monotonic,
    ) -> None:
        if max_events < 1 or window_seconds < 1:
            raise ValueError("max_events and window_seconds must be positive")
        self._max_events = max_events
        self._window = window_seconds
        self._clock = clock
        self._events: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = self._clock()
        with self._lock:
            events = self._events.setdefault(key, deque())
            while events and now - events[0] >= self._window:
                events.popleft()
            if len(events) >= self._max_events:
                return False
            events.append(now)
            return True

    def retry_after(self, key: str) -> int:
        with self._lock:
            events = self._events.get(key)
            if not events:
                return self._window
            return max(1, int(self._window - (self._clock() - events[0])))


class SecretReader(Protocol):
    def get(self, name: str) -> str: ...


class GmailInviteSender:
    """Send through the Gmail REST API as the owner's account.

    The secret is JSON: {"client_id", "client_secret", "refresh_token"}. The
    access token is short-lived and held only in memory; neither it nor the
    secret is logged.
    """

    def __init__(
        self,
        *,
        secret_name: str,
        from_email: str,
        from_name: str = "Jason Cusati",
        secret_reader: SecretReader,
        http: Any | None = None,
        clock: Any = time.monotonic,
    ) -> None:
        self._secret_name = secret_name
        self._from_email = from_email
        self._from_name = from_name
        self._secrets = secret_reader
        self._http = http
        self._clock = clock
        self._token: str | None = None
        self._expires_at = 0.0

    def _session(self) -> Any:
        if self._http is None:
            import requests

            self._http = requests.Session()
        return self._http

    def _credentials(self) -> dict[str, str]:
        try:
            raw = self._secrets.get(self._secret_name)
        except Exception as exc:  # secret store must not leak its message
            raise InviteError("secret_unavailable") from exc
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise InviteError("secret_not_json") from exc
        if not isinstance(payload, dict):
            raise InviteError("secret_not_json")
        values = {key: payload.get(key) for key in ("client_id", "client_secret", "refresh_token")}
        if not all(isinstance(value, str) and value for value in values.values()):
            raise InviteError("secret_incomplete")
        return {key: str(value) for key, value in values.items()}

    def _access_token(self) -> str:
        now = self._clock()
        if self._token and now < self._expires_at - 60:
            return self._token
        credentials = self._credentials()
        response = self._session().post(
            TOKEN_URL,
            data={"grant_type": "refresh_token", **credentials},
            timeout=10,
        )
        if getattr(response, "status_code", 0) != 200:
            raise InviteError("token_refresh_failed")
        try:
            body = response.json()
        except Exception as exc:
            raise InviteError("token_refresh_failed") from exc
        token = body.get("access_token") if isinstance(body, dict) else None
        if not isinstance(token, str) or not token:
            raise InviteError("token_refresh_failed")
        expires = body.get("expires_in", 3600)
        try:
            seconds = int(expires)
        except (TypeError, ValueError):
            seconds = 3600
        self._token = token
        self._expires_at = now + max(60, min(seconds, 3600))
        return token

    def send(self, content: InviteContent) -> InviteResult:
        try:
            message = content.message(self._from_email)
            raw = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii").rstrip("=")
            token = self._access_token()
        except InviteError as exc:
            logger.error("event=invite_failed reason=%s", exc.code)
            return InviteResult("failed", exc.code)
        response = self._session().post(
            GMAIL_SEND_URL,
            headers={"Authorization": f"Bearer {token}"},
            json={"raw": raw},
            timeout=15,
        )
        status = getattr(response, "status_code", 0)
        if status not in (200, 202):
            logger.error("event=invite_failed reason=gmail_http_%s", status or "unknown")
            return InviteResult("failed", "provider")
        logger.info("event=allow scope=admin action=invite_delivery")
        return InviteResult("sent")

"""Runtime configuration, read from the environment.

Everything here is set by Cloud Run (the infra stream owns the service's env
block). Nothing here is a credential: the gate runs as its own service account
and obtains tokens from the metadata server through Application Default
Credentials, so there is no key file to configure and none may be added
(design doc §12.2).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from urllib.parse import urlsplit

# ADR-0004, and phase-3-seams.md SEAM-2. Firebase Hosting forwards only the
# cookie named `__session` to a Cloud Run rewrite and strips every other cookie
# ("Manage cache behavior"). This is deliberately NOT configurable: an env var
# would make it possible to deploy a gate that passes every direct test and
# fails only through Hosting, which is precisely the failure the ADR names.
SESSION_COOKIE_NAME = "__session"

# Firebase caps a session cookie at 14 days, which is also what §6 specifies.
SESSION_MAX_DAYS = 14

_TRUTHY = frozenset({"1", "true", "yes", "on"})

# The variable that carries the CSRF check's accepted-origin set. Comma
# separated, each entry a serialized https origin: scheme://host[:port], nothing
# else. It MUST name both origins the gate answers on, because ADR-0004 puts the
# Cloud Run invoker at `allUsers`: the site's domain and the service's own
# *.run.app URL. Unset means /session/end refuses every request -- see
# app/main.py `_same_origin`, and the handoff for why that direction is correct.
ALLOWED_ORIGINS_VAR = "GATE_ALLOWED_ORIGINS"


def parse_origin(text: str) -> str | None:
    """Normalise a serialized origin, or return None when it is not one.

    ONE function parses both ends of the CSRF comparison -- the configured set
    and the incoming `Origin` header -- so the two cannot disagree about case,
    about a trailing slash, or about what an origin even is. A set built by a
    different rule than the one the request is measured against is the shape of
    every "it matched in staging" defect.

    A serialized origin is scheme://host[:port] and nothing else. `null`, a bare
    hostname, an http:// downgrade, userinfo, and anything carrying a path, query
    or fragment are all refused.
    """
    candidate = text.strip()
    if not candidate:
        return None
    parsed = urlsplit(candidate)
    if parsed.scheme != "https" or not parsed.netloc:
        return None
    if parsed.path or parsed.query or parsed.fragment:
        return None
    # user:pass@host would make `https://evil.example@real.example` read as the
    # real host to a careless comparison.
    if parsed.username or parsed.password:
        return None
    return f"https://{parsed.netloc.lower()}"


def _allowed_origins(name: str) -> frozenset[str]:
    """Parse the accepted-origin set. Anything malformed is dropped, not guessed.

    A dropped entry is not silent: create_app() logs the set it ended up with at
    boot, so a typo shows as an origin missing from that line rather than as a
    sign-out that mysteriously 403s months later.
    """
    raw = os.environ.get(name, "")
    parsed = (parse_origin(candidate) for candidate in raw.split(","))
    return frozenset(origin for origin in parsed if origin is not None)


def _flag(name: str, *, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in _TRUTHY


def _positive_int(name: str, *, default: int, maximum: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from exc
    if not 1 <= value <= maximum:
        raise ValueError(f"{name} must be between 1 and {maximum}, got {value}")
    return value


@dataclass(frozen=True)
class Settings:
    """Immutable runtime settings."""

    private_bucket: str
    project_id: str | None
    private_prefix: str
    members_collection: str
    session_days: int
    check_revoked: bool
    log_object_paths: bool
    # The CSRF check's accepted origins. NOT derived from any request header:
    # that was the defect. Empty means /session/end refuses everything.
    allowed_origins: frozenset[str]
    # Firestore collection holding share tokens (SEAM-S1).
    shares_collection: str = "shares"
    # Firestore collection holding annotations (AN-STORE). Same project-wide
    # `datastore.user` grant as `shares/`; no separate IAM spelling exists.
    annotations_collection: str = "annotations"
    # The public base a minted share URL is built from. Empty is deliberate and
    # safe: the minted `url` is then relative (`/s/{token}/`), which is correct
    # for the same-origin Shares page and cannot drift from the deployed host.
    # Set GATE_SHARE_BASE_URL to an absolute origin to return a copyable link.
    share_base_url: str = ""
    # Notes export (ADR-0022, D18). Off by default: an unconfigured gate behaves
    # exactly as before, makes no GitHub call and needs no secret.
    notes_export_enabled: bool = False
    notes_app_id: str = ""
    notes_installation_id: str = ""
    notes_secret_name: str = "notes-export-app-key"  # noqa: S105 - a secret NAME, not a value
    # The routing JSON (site/notes-routing.json). Empty is invalid when enabled.
    notes_routing: str = ""
    notes_debounce_seconds: int = 45
    # The canonical origin a deep link is built from.
    notes_canonical_origin: str = "https://jason.cusati.us"
    # The public site origin the gate's static error pages link to. Not a
    # security decision: the pages are identical for every path, and these are
    # outbound navigation links only.
    site_origin: str = "https://jason.cusati.us"
    # The Firestore document holding the owner's access policy (ADR-0025,
    # D24-B). It is read at request time and cached for at most 30 seconds, so
    # a policy or group change needs no PR, rebuild or redeploy.
    access_policy_collection: str = "access_policy"
    access_policy_document: str = "current"
    access_policy_cache_seconds: int = 30
    # The private-bucket object carrying item metadata and the object -> item
    # map (ADR-0025, D24-B). It carries no groups or roles. `_hub/**` is never
    # served through /p/**.
    catalog_object: str = "_hub/catalog.json"
    catalog_cache_seconds: int = 30
    # D32 / ADR-0029: per-project publish status written by the private build.
    # It carries source names and publish timestamps only; the gate returns it
    # to the owner (never to a member) from /admin/sync.
    publish_status_object: str = "_hub/publish-status.json"
    # D26 / ADR-0027: the satellite deadlines file and the owner-managed event
    # collection. The gate reads Firestore; the owner tool writes it. Dependency
    # on `datastore.user` is the same grant already used for shares and
    # annotations, so no new IAM is needed.
    calendar_object: str = "_hub/calendar.json"
    calendar_events_collection: str = "calendar_events"
    calendar_cache_seconds: int = 30
    # D34 / ADR-0031: invitation email. Dormant by default: an unconfigured
    # gate records `disabled` and sends nothing. The secret NAME is not a
    # value; the OAuth client id/secret/refresh token live in Secret Manager.
    invite_enabled: bool = False
    invite_from: str = ""
    invite_from_name: str = "Jason Cusati"
    invite_secret_name: str = "gate-invite-gmail"  # noqa: S105 - a secret NAME
    invite_cooldown_seconds: int = 60
    invite_rate_limit: int = 20

    @property
    def session_max_age_seconds(self) -> int:
        return self.session_days * 24 * 60 * 60


def load_settings() -> Settings:
    """Build Settings from the process environment.

    Raises ValueError when a required value is missing, so a misconfigured
    revision fails at startup rather than serving requests it cannot satisfy.
    """
    bucket = os.environ.get("GATE_PRIVATE_BUCKET", "").strip()
    if not bucket:
        raise ValueError("GATE_PRIVATE_BUCKET is required: the gate has nothing to serve without it.")

    prefix = os.environ.get("GATE_PRIVATE_PREFIX", "").strip().strip("/")

    return Settings(
        private_bucket=bucket,
        project_id=(os.environ.get("GOOGLE_CLOUD_PROJECT") or os.environ.get("GATE_PROJECT_ID") or None),
        private_prefix=prefix,
        members_collection=os.environ.get("GATE_MEMBERS_COLLECTION", "members").strip() or "members",
        session_days=_positive_int("GATE_SESSION_DAYS", default=SESSION_MAX_DAYS, maximum=SESSION_MAX_DAYS),
        # Revocation is checked on every request by default. It costs an
        # Identity Toolkit lookup per request, and it is what makes "sign this
        # person out everywhere" actually work for a committee dossier.
        check_revoked=_flag("GATE_CHECK_REVOKED", default=True),
        # Off by default: an object path under /p/** IS a private slug, and
        # Cloud Logging is readable by anyone with project-level log access.
        log_object_paths=_flag("GATE_LOG_OBJECT_PATHS", default=False),
        # Deliberately NOT required at startup, unlike GATE_PRIVATE_BUCKET, and
        # the difference is reasoned: an unset bucket means the gate has nothing
        # to serve, so refusing to boot costs nothing. An unset origin list means
        # one route -- sign-out -- cannot be used. Refusing to boot on it would
        # take the private area down to protect a nuisance-grade POST. So the
        # gate boots, logs the misconfiguration at ERROR, and refuses every
        # sign-out; gate.yml's deploy smoke test asserts a same-origin sign-out
        # returns 200, so an unset variable fails the deploy rather than sitting
        # there quietly.
        allowed_origins=_allowed_origins(ALLOWED_ORIGINS_VAR),
        shares_collection=os.environ.get("GATE_SHARES_COLLECTION", "shares").strip() or "shares",
        annotations_collection=(
            os.environ.get("GATE_ANNOTATIONS_COLLECTION", "annotations").strip() or "annotations"
        ),
        share_base_url=os.environ.get("GATE_SHARE_BASE_URL", "").strip().rstrip("/"),
        notes_export_enabled=_flag("GATE_NOTES_EXPORT_ENABLED", default=False),
        notes_app_id=os.environ.get("GATE_NOTES_APP_ID", "").strip(),
        notes_installation_id=os.environ.get("GATE_NOTES_INSTALLATION_ID", "").strip(),
        notes_secret_name=(
            os.environ.get("GATE_NOTES_SECRET_NAME", "notes-export-app-key").strip() or "notes-export-app-key"
        ),
        notes_routing=os.environ.get("GATE_NOTES_ROUTING", "").strip(),
        notes_debounce_seconds=_positive_int("GATE_NOTES_EXPORT_DEBOUNCE_SECONDS", default=45, maximum=60),
        notes_canonical_origin=(
            os.environ.get("GATE_NOTES_CANONICAL_ORIGIN", "https://jason.cusati.us").strip().rstrip("/")
        ),
        site_origin=(os.environ.get("GATE_SITE_ORIGIN", "https://jason.cusati.us").strip().rstrip("/")),
        access_policy_collection=(
            os.environ.get("GATE_ACCESS_POLICY_COLLECTION", "access_policy").strip() or "access_policy"
        ),
        access_policy_document=(
            os.environ.get("GATE_ACCESS_POLICY_DOCUMENT", "current").strip() or "current"
        ),
        access_policy_cache_seconds=_positive_int("GATE_ACCESS_POLICY_CACHE_SECONDS", default=30, maximum=30),
        catalog_object=(
            os.environ.get("GATE_CATALOG_OBJECT", "_hub/catalog.json").strip() or "_hub/catalog.json"
        ),
        catalog_cache_seconds=_positive_int("GATE_CATALOG_CACHE_SECONDS", default=30, maximum=30),
        publish_status_object=(
            os.environ.get("GATE_PUBLISH_STATUS_OBJECT", "_hub/publish-status.json").strip()
            or "_hub/publish-status.json"
        ),
        invite_enabled=_flag("GATE_INVITE_ENABLED", default=False),
        invite_from=os.environ.get("GATE_INVITE_FROM", "").strip(),
        invite_from_name=(os.environ.get("GATE_INVITE_FROM_NAME", "Jason Cusati").strip() or "Jason Cusati"),
        invite_secret_name=(
            os.environ.get("GATE_INVITE_SECRET_NAME", "gate-invite-gmail").strip() or "gate-invite-gmail"
        ),
        invite_cooldown_seconds=_positive_int("GATE_INVITE_COOLDOWN_SECONDS", default=60, maximum=3600),
        invite_rate_limit=_positive_int("GATE_INVITE_RATE_LIMIT", default=20, maximum=100),
    )

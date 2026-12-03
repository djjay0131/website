# ADR-0031: Member invitation emails

Status: Accepted
Date: 2026-12-03
Builds on: ADR-0025 (roles, groups and the Firestore access policy), ADR-0029
(owner administration), ADR-0030 (project relationships and display names)

## Context

Adding a member writes `members/{email}` and appends an audit record. Nothing
tells the new member that they were added, which sign-in identity to use, or
what they can open. The owner asked for an invitation to be sent when a member
is added, and for a way to resend it.

The private area is a set of per-item grants, not a single "member" role. An
invitation must therefore not promise access to a project the invitee cannot
open, and it must not leak a project name to a log, an audit record or a public
repository.

## Decision

1. **Membership stays authoritative; the invite is best effort.** The member
   document is written first, in the existing audit-bearing transaction. The
   email is attempted after that write. A sender failure records
   `invite_status: failed`; it never removes the member and never returns a
   server error to the owner.

2. **Two owner-only triggers.** The Admin add form carries a
   `Send invitation` checkbox (default on), and each member row carries a
   `Resend invitation` control. The gate exposes:
   - `POST /admin/members` with an optional `send_invite` boolean;
   - `POST /admin/members/{email}/invite` for a resend.
   Both routes run the same authentication, owner check and Origin check as the
   other admin writes. The CLI's `--invite` flag is deferred; the Admin surface
   is the supported path.

3. **The message names only what the invitee can open.** The body carries the
   inviter, a link to `https://jason.cusati.us/signin/` (Projects), the exact
   email address that must be used, and the display names of projects the
   invitee can open. Those names are derived server-side from the same
   `access.listings()` join that `/private/items` uses. The message contains no
   token or credential: access still requires a Firebase sign-in with the
   verified address.

4. **State and audit are status-only.** The member document gains
   `invite_status` (`sent`, `failed`, `disabled`) and, on success,
   `invite_sent_at`. `access_audit` gains `invite_member` with the status and no
   project names. A resend within a cooldown window is refused, and a per-actor
   sliding-window limit bounds bursts.

5. **Sender: Gmail API as the owner.** One Secret Manager secret holds the OAuth
   client id, client secret and refresh token for the owner's account. The gate
   reads it through the existing `SecretManagerRestProvider` (ADC, no key) and
   sends through the Gmail REST `messages.send` endpoint. The feature is
   dormant until `GATE_INVITE_ENABLED` is set; an unconfigured gate sends
   nothing and records `disabled`. Tests inject a fake transport; no test sends
   a real message.

## Rationale

- Gmail is the smallest safe change for a small private hub: no vendor account,
  no DNS change, zero cost, and the message arrives from the person the invitee
  already knows.
- The gate already has a secret-reading transport and an ADC identity, so the
  only new production dependency is configuration.
- Computing visibility on the server is the only place that can reuse the real
  access policy. A client-computed list would either leak unopenable names or
  disagree with `/private/items`.
- A best-effort invite keeps the Admin add operation honest: a mail outage is a
  visible `failed` status that can be retried, not a lost membership.

## Alternatives Considered

### Transactional provider (SendGrid, Postmark, Resend)

One API key and a simpler credential lifecycle than an OAuth refresh token, and
strong deliverability with a verified domain. Rejected for D34 because it adds a
vendor and usually a DNS/domain-verification step for a handful of invitations;
the owner's Gmail account is already the natural sender.

### Firebase Auth email-link / Identity Platform templates

The email-link flow is a sign-in mechanism, not a notification. Using it for an
invitation would create or mutate the user and make the sign-in experience do
the inviting. Rejected as a mismatch of purpose.

### Client-side project list

Rejected. The browser would learn names it cannot open, or the Admin UI would
need a second access implementation that could drift from the gate.

## Consequences

### Positive

- A new member receives a clear, low-friction path to the exact sign-in identity
  and the projects they can read.
- The owner can see and resend an invitation from Admin, and the audit trail
  records every attempt.
- No project name reaches a log line, audit document or public file.

### Negative / Tradeoffs

- The OAuth refresh token is a long-lived credential that must be rotated by
  hand if revoked.
- The invite is a point-in-time snapshot. A later access-policy change is
  visible on the Projects page but not in an already-sent email.
- Gmail's own sending limits apply; this is not a bulk-mail system.

### Risks

- A compromised refresh token can send mail as the owner. The scope is
  `gmail.send`, not mailbox read; the secret is scoped to the gate identity and
  the value is never logged.
- A malformed project title could inject HTML or a header. Titles are
  normalised to one line, HTML-escaped in the HTML part, and never used in a
  header; the recipient is validated and the subject is constant.

## Owner setup (hard stop)

1. Create a Google Cloud OAuth client (Desktop) with the `gmail.send` scope and
   complete consent as the owner's account; obtain a refresh token.
2. Store a JSON secret with `client_id`, `client_secret` and `refresh_token`
   under one name (proposed `gate-invite-gmail`) through the repository's
   secrets-sync flow.
3. Grant the gate runtime identity `roles/secretmanager.secretAccessor` on that
   one secret.
4. Set `GATE_INVITE_ENABLED=1` and `GATE_INVITE_FROM` to the authorized account.
5. Smoke-test one message to the owner's own address before inviting anyone
   else.

## Impacted Areas

- [x] Product
- [ ] Domain model
- [x] Data architecture
- [ ] AI architecture
- [ ] Domain-specific systems (see governance delta)
- [x] Integrations
- [x] UX
- [x] Security/privacy
- [x] Implementation
- [x] Documentation

## Related Documents

- ADR-0025 — roles, groups and the Firestore access policy.
- ADR-0029 — one navigation, owner administration.
- ADR-0030 — project display names and relationships.
- `llm/governance/patterns/secrets-management.md`.

## Related Issues / PRs

- D34 owner task, 2026-12-03.

## Supersedes

None.

## Superseded By

None.

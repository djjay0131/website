# Architecture Decision Records

Durable decisions for this repository. An ADR *is* the decision, not a
report of one, so ADRs are control-plane content and live here under
`llm/governance/adr/`. A published ADR index may be generated into the
artifacts tree as a derived view.

Files are named `NNNN-short-title.md`, numbered from `0001`. Draft new ADRs
from `0000-template.md`.

## Index

| ADR | Title | Status |
|---|---|---|
| [0001](0001-promote-website-to-hub-on-firebase-hosting.md) | Promote `website` to the hub and move hosting to Firebase Hosting | Accepted |
| [0002](0002-satellite-publishing-via-content-bucket-and-dispatch.md) | Satellites publish to a content bucket (the dispatch half is superseded by ADR-0007) | Accepted |
| [0003](0003-keep-astro-with-react-islands.md) | Keep Astro, with React islands for interactive widgets | Accepted |
| [0004](0004-private-area-cloud-run-gate-behind-hosting.md) | Private area via a Cloud Run gate behind Hosting rewrites | Accepted |
| [0005](0005-two-output-build-with-leak-check.md) | Two-output build with a leak check | Accepted |
| [0006](0006-hub-on-jason-cusati-us-subdomain.md) | The hub lives at `jason.cusati.us`; `research.cusati.us` redirects; `cusati.us` is reserved for a family site | Accepted |
| [0007](0007-hub-polls-content-bucket-no-satellite-github-credential.md) | The hub polls the content bucket; no satellite holds a GitHub credential | Accepted |
| [0008](0008-manifest-data-format-hub-renders-cv.md) | The manifest gains a `data` format; the hub keeps rendering the CV | Accepted |
| [0009](0009-manifest-version-lands-optional-first.md) | `manifest_version` lands optional, and becomes required later | Accepted |
| [0010](0010-withdrawal-semantics.md) | Withdrawal semantics — the manifest is the authority, and a private withdrawal must actually stop serving | Accepted |
| [0011](0011-two-srcdirs-not-a-visibility-filter.md) | The private build is a second `srcDir`, not a visibility filter | Accepted |
| [0012](0012-dev-staging-in-a-separate-project.md) | Dev-staging lives in a separate GCP project | Accepted |
| [0013](0013-unauthenticated-client-telemetry-endpoint.md) | The gate exposes an unauthenticated client-telemetry endpoint | Accepted |
| [0014](0014-satellites-call-the-publish-contract-at-a-moving-v1-tag.md) | Satellites call the publish contract at a moving `v1` tag | Accepted |
| [0015](0015-branding-no-portrait-band-and-mark-rule.md) | Branding — no portrait, maroon band as a token, no VT mark without permission | Accepted |
| [0016](0016-private-by-default-publish-allowlist.md) | Private by default — the hub's publish allowlist is the authority | Accepted |
| [0017](0017-shares-serve-the-item-document.md) | Share links serve the item's document under an item-scoped `_doc/` namespace | Accepted |
| [0018](0018-gate-firestore-share-role-is-project-wide.md) | The gate's share store uses a project-wide Firestore role | Accepted |
| [0019](0019-satellite-roster-and-source-keys.md) | Satellite roster and source keys — kgis #3, agentic-kg-research #4, construction-ai #5 | Accepted |
| [0020](0020-pages-retirement-with-redirect-stubs.md) | Retire the full-site Pages deployment, keeping redirect stubs | Accepted |
| [0021](0021-annotations-private-item-notes.md) | Annotations are member-private, item-anchored notes routed by intent (amended on D20) | Accepted |
| [0022](0022-annotation-export-transport.md) | Annotation export transport — the gate commits to a `notes` branch (D18; acceptance flip is a follow-up) | Proposed |
| [0023](0023-rabbit-holes-blog-content-and-feeds.md) | Rabbit Holes — the blog content model, feeds and subscription (D21) | Accepted |
| [0024](0024-cv-consolidation-per-variant-visibility.md) | One CV section — five public documents, six variants, per-variant visibility (D22) | Accepted |
| [0025](0025-roles-groups-private-access.md) | Private access is role/group based, owner-managed in Firestore, and enforced per item (D24) | Accepted |
| [0026](0026-project-sections-inline-private-content.md) | Private projects are site sections, with sanitised inline content (D25) | Accepted |
| [0027](0027-private-calendar.md) | A private calendar for active work and submission deadlines (D26) | Accepted |
| [0028](0028-pulled-pages-sources.md) | Pull public Pages sources into the private build (D28-B) | Accepted |
| [0029](0029-one-navigation-owner-admin-share-recipient.md) | One navigation, owner administration, and the share-recipient view (D32) | Accepted |
| [0030](0030-project-relationships-and-private-roster.md) | Project relationships (parent and related) and a private satellite roster | Accepted |
| [0031](0031-member-invitation-emails.md) | Member invitation emails — owner-triggered, status-only audit, Gmail sender | Accepted |

## Lifecycle

1. Proposed
2. Accepted
3. Superseded
4. Deprecated

Each row's Status cell must match the first word of the corresponding
file's `Status:` line; the `adr-index` governance check enforces this.

Which ADR changes are semantic and which status flips are administrative,
and the required form of an administrative status flip: agentic-governance
`llm/governance/architecture-governance.md` §ADR Process and
`llm/governance/l0-fast-track.md` §L0 Path Allowlist.

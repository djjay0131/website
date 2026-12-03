# The gate: its runtime identity, its Cloud Run service, and the identity that
# deploys it (design doc §6, §8; ADR-0004; SEAM-1, SEAM-6).
#
# Three identities appear in this phase and they must not be confused:
#   hub-deploy   (deploy.tf)  -- builds and deploys the SITE; syncs dist-private.
#   hub-gate     (here)       -- what the gate RUNS AS. Reads private objects and
#                                Firestore. Holds no key; never deploys anything.
#   gate-deploy  (here)       -- what gate.yml AUTHENTICATES AS to push an image
#                                and roll out a revision. Never reads a private
#                                object.
# Keeping them apart is the point: a compromised deploy pipeline cannot read
# private content, and a compromised gate cannot change what runs.

locals {
  # Fixed, not a variable. firebase.json's rewrites name this service literally
  # (design doc §8), and Hosting rejects a configuration naming a service that
  # does not exist (issue #10 K2). A variable here would let the two drift into
  # exactly that failure, which breaks the PUBLIC site's deploy, not just the
  # private area.
  gate_service_name = "hub-gate"
  # THE CSRF ACCEPTED-ORIGIN SET (gate handoff gate-wave-0-fixes.md; issue #54).
  #
  # The gate's CSRF check used to compare Origin against Host and
  # X-Forwarded-Host -- every value in the comparison supplied by the request,
  # so it proved nothing and three forged spellings were demonstrated over real
  # HTTP. Its replacement compares Origin against a frozenset built at startup
  # from GATE_ALLOWED_ORIGINS, and there is NO header fallback: unset means
  # /session/end refuses every request, loudly (ERROR event=misconfigured at
  # boot, reason=no_allowed_origins_configured on each refusal). The variable is
  # load-bearing, not optional, and routing it is infra's half of that fix.
  #
  # BOTH origins, because ADR-0004 puts the invoker at allUsers: the same code
  # must be correct on the site domain AND on the service's own *.run.app URL.
  # One without the other passes one transport's tests and refuses every real
  # sign-out on the other.
  #
  # CONSTRUCTED FROM THE PROJECT NUMBER, NOT FROM .uri. The obvious spelling,
  # google_cloud_run_v2_service.gate.uri, is a SELF-REFERENCE: the service's own
  # env block cannot read the service's own computed URL, and Terraform refuses
  # the configuration. check_private_bucket_config.py asserts that this file
  # never reaches for it.
  #
  # var.redirect_domains is deliberately excluded: those hosts answer a 301 to
  # var.domain, so a browser never has one as its origin when it POSTs. If that
  # ever changes they must be added.
  #
  # VERIFY AFTER THE FIRST APPLY rather than assuming. If this service predates
  # Cloud Run's current URL scheme its host may be the older
  # <service>-<hash>-<regioncode>.a.run.app spelling -- and this project has
  # BOTH spellings live (the Wave 0 live probe reached the gate on
  # hub-gate-<hash>-ue.a.run.app as well as on the project-number form). The
  # gate prints the set it parsed verbatim in its boot line, so one look
  # confirms it: terraform output -raw gate_allowed_origins_check_command.
  # var.gate_extra_allowed_origins exists for exactly that case.
  gate_allowed_origins = join(",", concat([
    "https://${var.domain}",
    "https://${local.gate_service_name}-${data.google_project.hub.number}.${var.region}.run.app",
  ], var.gate_extra_allowed_origins))
}

# ---------------------------------------------------------------------------
# THE GATE'S RUNTIME IDENTITY (contract D2).
#
# It holds NO KEY. It runs as this service account on Cloud Run and obtains
# credentials from the metadata server (§12.2, ADR-0007 decision 3). There is no
# key resource anywhere in this module, and there must never be one.
#
# ROLES GRANTED, each with what needs it:
#
# 1. privateObjectReader on the PRIVATE BUCKET (private-bucket.tf,
#    private-roles.tf) -- exactly storage.objects.get, so /p/** can stream one
#    object by name. Not objectViewer: that adds storage.objects.list, and
#    private object names are private material.
#
# 2. roles/datastore.user (project) -- READ AND WRITE over the Firestore
#    database. The member allowlist (§6) needs the read; the share store
#    (Phase 4, SEAM-S5) needs the write.
#
#    RE-WIDENED 2026-10-03, for Phase 4 sharing, and deliberately. SD-3
#    (2026-09-17) had narrowed this from datastore.user to datastore.viewer
#    precisely so the write capability would not be held before a phase needed
#    it, and recorded "Phase 4 changes this line when Phase 4 needs it,
#    reviewed at that time." This is that change: the gate mints, lists and
#    revokes shares/{token} (SEAM-S1, SEAM-S5).
#
#    WHY datastore.user AND NOT A COLLECTION-SCOPED GRANT. Firestore data
#    roles are project-level; IAM has no "shares/ only" spelling, so the grant
#    that reaches shares/ necessarily reaches members/ as well. What keeps the
#    gate from writing the allowlist is therefore not IAM but the collection
#    discipline: FirestoreShareStore is the one share writer and targets
#    shares/{token}, and the deny-all released rules (firestore.tf) bind every
#    client SDK. SEAM-S5 records that as the control. (The Admin SDK bypasses
#    those rules, so the rules are not what constrains the gate either; the
#    class is.)
#
#    datastore.user INCLUDES DELETE, which the store does not use, and that is
#    accepted rather than implied. The store needs create/get/update/list; its
#    DELETE /share/{token} sets revoked: true (SEAM-S2) and never deletes a
#    document. No predefined role holds only those four verbs, and the
#    custom-role alternative is rejected for the same reason the read-only
#    custom role was: neither stream can confirm from a primary source the
#    exact permission set the Python Admin SDK needs, and a role too narrow to
#    connect fails closed by breaking the private area. A custom role would
#    also gain no scoping -- Firestore custom roles are project-level too. So
#    the delete permission is named and accepted, not hidden.
#
#    It is NOT roles/datastore.owner, which adds index and database
#    administration, import/export, and the ability to delete the allowlist
#    wholesale.
#
#    NOTE the scope: Firestore data roles are project-level. There is one
#    database in this project, so "project-level" and "this database" coincide
#    today; if a second database is ever added, this grant reaches it.
#
# 3. google_project_iam_custom_role.gate_session_minter (project), holding
#    exactly firebaseauth.users.createSession and firebaseauth.users.get. See
#    gate-auth-role.tf for the permission-by-permission reasoning and the
#    primary-source check behind it.
#
#    THIS REPLACED roles/firebaseauth.admin (Chief Reviewer N-1), which was the
#    widest grant in Phase 3: full read/write over Authentication, including
#    deleting users, rewriting the sign-in configuration, and reading the
#    password hash config. The gate does none of those.
#
#    ONE CORRECTION TO WHAT THIS COMMENT USED TO SAY, because it was wrong in a
#    way that would have produced a role too narrow to work. It claimed
#    "verifying an ID token and verifying a session cookie need NO IAM at all:
#    both are signature checks against Google's public certificates, done
#    offline", and concluded the grant existed solely for the mint step. The
#    signature check is indeed offline -- but BOTH verify paths in
#    gate/app/auth.py run with check_revoked=True (GATE_CHECK_REVOKED defaults
#    to True in gate/app/config.py), and a revocation check is NOT offline: the
#    Admin SDK fetches the user record to compare tokensValidAfterTime, which
#    needs firebaseauth.users.get. A custom role holding createSession alone --
#    exactly what the old comment proposed -- would mint cookies successfully
#    and then fail on every subsequent request that verified one.
#
# DELIBERATELY NOT GRANTED (the deploy.tf precedent -- state the omissions):
# - Any role on the CONTENT bucket. The gate never reads satellite sources; it
#   reads the rendered private output only. sources/phd-milestones/ is out of its
#   reach entirely.
# - roles/storage.objectViewer anywhere. It carries storage.objects.list.
# - roles/artifactregistry.reader. The image is pulled by the Cloud Run Service
#   Agent, not by the revision's identity, and the repository is in this project.
# - roles/logging.logWriter. Cloud Run captures a container's stdout and stderr
#   without the runtime identity holding any logging role. A logWriter grant
#   would only be needed if the gate called the Logging API directly, which §6's
#   "keep it small enough to read in one sitting" argues against anyway.
# - roles/run.invoker. The gate is invoked; it invokes nothing.
# - roles/iam.serviceAccountTokenCreator on itself. That is needed to SIGN
#   blobs -- createCustomToken -- which this gate does not do. Session cookies
#   are minted by the Identity Toolkit service, not signed locally.
# - roles/secretmanager.*, with ONE exception: notes-sync.tf grants
#   `secretmanager.secretAccessor` on the single `notes-export-app-key` secret
#   (ADR-0022, D18). There is no other secret, and no project-level secret role.
# ---------------------------------------------------------------------------
resource "google_service_account" "hub_gate" {
  project      = var.project_id
  account_id   = local.gate_service_name
  display_name = "Hub gate (Cloud Run runtime)"
  description  = "Runtime identity of the ${local.gate_service_name} Cloud Run service. Reads objects of the private bucket by name and the Firestore member allowlist. Has no keys and no access to the content bucket."

  depends_on = [google_project_service.phase1]
}

# The grant described at point 2 above. The role changed 2026-10-03 (Phase 4
# sharing): datastore.user, so the gate can write shares/{token}. See the
# comment block at the head of this file for why a collection-scoped grant is
# not expressible and why the delete permission is accepted.
#
# WAVE 6 (annotations; ADR-0021 decision 4). This same project-wide grant also
# reaches `annotations/{id}` -- the second store the gate writes, after
# `shares/{token}` -- exactly as it reaches shares/: Firestore data roles are
# project-level and no collection-scoped spelling exists, so NO second binding
# is added. A second google_project_iam_member for the same member+role is not a
# narrower grant; it is the same grant, which the API reports as already present
# and Terraform shows as a needless plan change. The control is the collection
# discipline (one writer class per collection; deny-all released rules), exactly
# as SEAM-S5 records for shares.
#
# NO EXPORT CREDENTIAL IS ADDED HERE. The cross-repository export transport is
# ADR-0022, still Proposed, and a hard stop (§9/§7): this wave creates no GitHub
# App, PAT, WIF provider, service account or IAM binding for export. v1 ships
# only the credential-free renderer (site/scripts/export-notes.mjs), which writes
# local files and contacts no remote.
resource "google_project_iam_member" "hub_gate_firestore" {
  project = var.project_id
  role    = "roles/datastore.user"
  member  = google_service_account.hub_gate.member
}

# Narrowed from roles/firebaseauth.admin (N-1). The resource name is
# deliberately NOT "hub_gate_auth_admin" any more: the old name would keep
# describing a grant that no longer exists, and a rename makes the change
# visible in the plan as a create + destroy of the binding rather than an
# in-place role swap nobody reads.
resource "google_project_iam_member" "hub_gate_session_minter" {
  project = var.project_id
  role    = google_project_iam_custom_role.gate_session_minter.name
  member  = google_service_account.hub_gate.member
}

# ---------------------------------------------------------------------------
# THE CLOUD RUN SERVICE (contract D3; ADR-0004 decision 1; SEAM-6 step 1).
#
# WHY TERRAFORM CREATES IT AT ALL, given the image does not exist yet.
# SEAM-6 orders the phase: infra first, then the gate image is built and
# deployed, then firebase.json gains the rewrites. If the workflow created the
# service, then the invoker policy, the runtime identity, scaling and ingress --
# every security-relevant property -- would live in a workflow file instead of in
# reviewed Terraform, and the invoker binding below would have nothing to attach
# to. So the service is created here with a PLACEHOLDER image, and gate.yml
# replaces only the image.
#
# THE DIVISION OF OWNERSHIP, which the gate stream must respect:
#   Terraform owns: the service's identity, scaling, ingress, env vars and IAM.
#   gate.yml owns:  the image, and nothing else.
# `gcloud run deploy --image ...` preserves the rest, so the two do not fight.
# A deploy that passes --set-env-vars or --service-account would fight Terraform
# and is a defect, not a workaround.
#
# Until the first real deploy, the *.run.app URL serves Google's sample "hello"
# container. That is harmless -- it reads nothing and holds no grant -- but it is
# publicly reachable, so firebase.json must still not point at it (SEAM-6, and
# the site stream's constraint) until the gate is actually deployed.
# ---------------------------------------------------------------------------
resource "google_cloud_run_v2_service" "gate" {
  project  = var.project_id
  name     = local.gate_service_name
  location = var.region

  description = "The private-area gate (ADR-0004). Authorisation is application-level: the invoker is allUsers deliberately."

  # INGRESS_TRAFFIC_ALL, deliberately, and it is not laziness.
  # ADR-0004 records that the invoker is allUsers because authentication is at
  # the application level, and that "Every check must hold on direct requests".
  # An internal-only ingress would ALSO break Firebase Hosting rewrites, which
  # reach the service over the public internet -- so tightening this would take
  # the public site's /p/** path down while changing nothing about
  # authorisation, which lives in the gate's code and its session check.
  ingress = "INGRESS_TRAFFIC_ALL"

  # false, because the guard is in the wrong place for this resource. The
  # provider defaults this to true, which makes any destroy of the service fail
  # -- including a deliberate, reviewed rollback (README §Phase 3 rollback),
  # where removing the gate is the recovery action. What must not be destroyed is
  # the DATA: the private bucket (force_destroy = false, versioning, soft delete)
  # and the Firestore allowlist (delete protection). The service is stateless and
  # is re-created by one apply plus one image deploy, so protecting it would cost
  # a rollback path and protect nothing.
  deletion_protection = false

  template {
    # The gate runs as its own least-privilege identity. Without this line Cloud
    # Run uses the project's DEFAULT compute service account, which holds
    # roles/editor on the project -- read/write access to the private bucket,
    # Firestore, and everything else. That default is the single most dangerous
    # omission available in this file.
    service_account = google_service_account.hub_gate.email

    scaling {
      # min 0: the service scales to zero and costs nothing at rest (§6, §8).
      # ADR-0004 accepts the ~1s cold start that follows.
      min_instance_count = 0
      # max 3 (orchestration brief §4 Phase 3), so a burst of traffic to a public
      # URL cannot scale into the $5 budget. The gate serves a handful of
      # documents to a handful of members.
      max_instance_count = var.gate_max_instance_count
    }

    containers {
      # A PLACEHOLDER until gate.yml pushes the real image; see ignore_changes
      # below. Google's public sample container, which serves a static page and
      # reads nothing.
      image = var.gate_image

      resources {
        limits = {
          cpu    = "1"
          memory = "512Mi"
        }

        # CPU is allocated only during requests, which is what makes min-instances
        # 0 actually free. The provider requires this to be explicit once a
        # resources block exists: "if 'resources' is set, this field must be
        # explicitly set to true to preserve the default behavior".
        cpu_idle = true
      }

      # GATE_-prefixed, and that prefix is load-bearing. app/config.py reads
      # GATE_PRIVATE_BUCKET and raises ValueError when it is empty, so a bare
      # PRIVATE_BUCKET here makes the container fail at startup -- the revision
      # never becomes healthy, and nothing in either stream's tests catches it
      # because neither runs the other's code. Found at integration, 2026-09-17.
      env {
        name  = "GATE_PRIVATE_BUCKET"
        value = google_storage_bucket.private.name
      }

      env {
        name  = "GOOGLE_CLOUD_PROJECT"
        value = var.project_id
      }

      # The accepted-origin set for the CSRF check. See local.gate_allowed_origins
      # above for why it is constructed rather than read from the service's uri,
      # and why it must name both transports.
      env {
        name  = "GATE_ALLOWED_ORIGINS"
        value = local.gate_allowed_origins
      }

      # Notes-sync (ADR-0022, D18). Dormant by default: GATE_NOTES_EXPORT_ENABLED
      # is "0" until the owner completes the two hard stops. The App id,
      # installation id and routing are identifiers/config, not secrets; the App
      # PRIVATE KEY is read from Secret Manager at runtime and never appears here.
      env {
        name  = "GATE_NOTES_EXPORT_ENABLED"
        value = var.notes_export_enabled ? "1" : "0"
      }

      env {
        name  = "GATE_NOTES_APP_ID"
        value = var.notes_export_app_id
      }

      env {
        name  = "GATE_NOTES_INSTALLATION_ID"
        value = var.notes_export_installation_id
      }

      env {
        name  = "GATE_NOTES_SECRET_NAME"
        value = "notes-export-app-key"
      }

      env {
        name  = "GATE_NOTES_ROUTING"
        value = local.notes_routing_json
      }

      # Invitations (D34 / ADR-0031). Dormant by default: GATE_INVITE_ENABLED is
      # "0" and GATE_INVITE_FROM is empty until the owner completes the credential
      # hard stop. The OAuth client id/secret/refresh token live in Secret Manager;
      # the gate identity's secretAccessor binding is deliberately NOT added here
      # because that is the D34 hard stop (new IAM). Enabling before the binding
      # exists fails closed: the sender records `failed` and the member remains.
      env {
        name  = "GATE_INVITE_ENABLED"
        value = var.invite_enabled ? "1" : "0"
      }

      env {
        name  = "GATE_INVITE_FROM"
        value = var.invite_from
      }

      env {
        name  = "GATE_INVITE_FROM_NAME"
        value = var.invite_from_name
      }

      env {
        name  = "GATE_INVITE_SECRET_NAME"
        value = var.invite_secret_name
      }
    }
  }

  lifecycle {
    ignore_changes = [
      # gate.yml owns the image. Without this, every apply after a deploy would
      # roll the service back to the placeholder -- a Terraform apply silently
      # un-deploying the gate.
      template[0].containers[0].image,
      # `gcloud run deploy` stamps these on the service it touches. They carry no
      # meaning for this configuration and would otherwise show as perpetual
      # drift, training the reader to ignore diffs on this resource.
      client,
      client_version,
    ]
  }

  depends_on = [google_project_service.phase3]
}

# THE INVOKER IS allUsers, AND THAT IS THE DESIGN (ADR-0004).
#
# Do not "fix" this. It is not an oversight and it is not a weakening:
# authentication and authorisation are application-level (§8), and every check
# the gate makes must hold on a direct *.run.app request as well as through
# Hosting. Making the invoker anything narrower would push authorisation into
# Cloud Run IAM, which cannot express "is this email on the allowlist", and would
# break Hosting rewrites, which arrive unauthenticated.
#
# The roadmap makes the consequence an acceptance criterion in its own right:
# signed-out and non-member requests sent straight to the *.run.app URL must be
# refused exactly as they are through Hosting.
resource "google_cloud_run_v2_service_iam_member" "gate_invoker_all_users" {
  project  = var.project_id
  location = google_cloud_run_v2_service.gate.location
  name     = google_cloud_run_v2_service.gate.name
  role     = "roles/run.invoker"
  member   = "allUsers"
}

# Firebase Hosting must be able to READ this service to deploy a rewrite that names
# it. When it writes a Hosting version whose config contains a `run` rewrite, it
# resolves the service as the DEPLOYING identity -- hub-deploy -- and a missing
# run.services.get fails the whole deploy, including the public site, with a 403
# naming namespaces/<project number>/services/hub-gate. Checkpoint 4 hit exactly
# that: firebase-deploy was the only failing job, /p/ stayed 404, and the sign-in
# page stayed unconfigured, while everything else went green.
#
# Scoped to THIS SERVICE rather than roles/run.viewer at project level. Hosting
# needs to read one service; a project-level grant would let the deploy identity
# enumerate and read every Cloud Run service the project ever runs, which is a
# wider blast radius than the problem warrants (deploy.tf states the same rule for
# every other grant this identity holds).
#
# It is a READ role: run.viewer cannot deploy, update or invoke. Invocation is
# allUsers by design (ADR-0004), and deployment belongs to gate-deploy.
resource "google_cloud_run_v2_service_iam_member" "hub_deploy_run_viewer" {
  project  = var.project_id
  location = google_cloud_run_v2_service.gate.location
  name     = google_cloud_run_v2_service.gate.name
  role     = "roles/run.viewer"
  member   = google_service_account.hub_deploy.member
}

# ---------------------------------------------------------------------------
# THE GATE'S DEPLOY IDENTITY (what .github/workflows/gate.yml authenticates as).
#
# A SEPARATE identity from hub-deploy, which is the decision worth stating.
# Reusing hub-deploy would have been less Terraform, and would have meant the
# identity that deploys the public SITE could also roll out gate revisions -- and
# conversely that a compromised gate pipeline could deploy the site. They are
# different blast radii, so they are different accounts. Neither can read a
# private object.
#
# ROLES, each on the NARROWEST resource that works, never on the project:
#
# 1. roles/artifactregistry.writer on THE GATE REPOSITORY (registry.tf).
#    "Read and write artifacts" -- what pushing an image requires. Scoped to the
#    one repository, so it cannot write to any other.
# 2. roles/run.developer on THE hub-gate SERVICE. Cloud Run documents the
#    deployer's requirement as "Cloud Run Developer (roles/run.developer) on the
#    Cloud Run service". Scoped to this service, so this identity cannot create
#    or alter any other Cloud Run service in the project.
# 3. roles/iam.serviceAccountUser on THE GATE'S RUNTIME SA ONLY. Deploying a
#    revision that runs as hub-gate means acting as it: "Service Account User
#    (roles/iam.serviceAccountUser) on the service identity". Granted on that one
#    service account -- NOT at project level, which would let this identity run
#    workloads as ANY service account in the project, including hub-deploy.
#
# DELIBERATELY NOT GRANTED:
# - roles/run.admin. It includes setIamPolicy on services, so this identity
#   could change the invoker policy -- the one control ADR-0004 rests on.
#   Deploying a revision does not need it.
# - Anything on the private bucket or Firestore. A deploy pipeline has no
#   business reading private content or the allowlist.
# - roles/artifactregistry.reader separately: writer includes read, and the
#   pull at deploy time is done by the Cloud Run Service Agent in any case.
# ---------------------------------------------------------------------------
resource "google_service_account" "gate_deploy" {
  project      = var.project_id
  account_id   = "gate-deploy"
  display_name = "Gate deploy (GitHub Actions)"
  description  = "Builds and deploys the ${local.gate_service_name} image from ${var.github_repository} main via Workload Identity Federation. Has no keys and cannot read private content."

  depends_on = [google_project_service.phase1]
}

resource "google_artifact_registry_repository_iam_member" "gate_deploy_writer" {
  project    = var.project_id
  location   = google_artifact_registry_repository.gate.location
  repository = google_artifact_registry_repository.gate.name
  role       = "roles/artifactregistry.writer"
  member     = google_service_account.gate_deploy.member
}

resource "google_cloud_run_v2_service_iam_member" "gate_deploy_developer" {
  project  = var.project_id
  location = google_cloud_run_v2_service.gate.location
  name     = google_cloud_run_v2_service.gate.name
  role     = "roles/run.developer"
  member   = google_service_account.gate_deploy.member
}

resource "google_service_account_iam_member" "gate_deploy_act_as_gate" {
  service_account_id = google_service_account.hub_gate.name
  role               = "roles/iam.serviceAccountUser"
  member             = google_service_account.gate_deploy.member
}

# Lets GitHub Actions runs on main of THIS repository -- and nothing else --
# mint short-lived tokens as the gate deploy identity. Identical in shape to
# hub_deploy_wif_main (deploy.tf) and in the same pool: the gate workflow runs in
# the hub's own repository, so it authenticates through the hub's provider. The
# satellites pool is for satellites and stays untouched (ADR-0007 decision 5).
#
# Pull request runs carry refs/pull/<n>/merge and other branches carry their own
# ref, so neither can deploy the gate.
resource "google_service_account_iam_member" "gate_deploy_wif_main" {
  service_account_id = google_service_account.gate_deploy.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github.name}/attribute.repository_id_ref/${var.github_repository_id}/${local.deploy_ref}"
}

variable "project_id" {
  description = "ID of the existing GCP project the owner created for the hub (design doc §10 Q2; intended id cusati-hub). Terraform reads it; it never creates it."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{4,28}[a-z0-9]$", var.project_id))
    error_message = "project_id must be a valid GCP project ID: 6-30 characters, lowercase letters, digits and hyphens, starting with a letter."
  }
}

variable "region" {
  description = "Default region for regional resources. Phase 1 creates no regional resource; this is the region later phases use (design doc §8)."
  type        = string
  default     = "us-east1"
}

# Hub hostnames (ADR-0006). The apex cusati.us and www.cusati.us are reserved for
# a family site outside this project, and the zone's apex carries Google
# Workspace mail. The validations below keep both out of the hub's Terraform.
variable "domain" {
  description = "The canonical hub host, bound to the default Firebase Hosting site (ADR-0006: jason.cusati.us). Never the apex cusati.us or www.cusati.us, which are reserved for a family site."
  type        = string
  default     = "jason.cusati.us"

  validation {
    condition     = !contains(["cusati.us", "www.cusati.us"], lower(trimsuffix(var.domain, ".")))
    error_message = "domain must not be cusati.us or www.cusati.us: the apex and www are reserved for a family site (ADR-0006)."
  }
}

variable "redirect_domains" {
  description = "Hostnames connected to the same Hosting site that answer with a 301 redirect to var.domain (ADR-0006: research.cusati.us). Connected rather than a bare CNAME, because Hosting issues certificates only for connected hostnames. Never the apex or www."
  type        = list(string)
  default     = ["research.cusati.us"]

  validation {
    condition     = !contains([for d in var.redirect_domains : lower(trimsuffix(d, "."))], lower(trimsuffix(var.domain, ".")))
    error_message = "redirect_domains must not contain var.domain: the canonical host cannot redirect to itself."
  }

  validation {
    condition     = alltrue([for d in var.redirect_domains : !contains(["cusati.us", "www.cusati.us"], lower(trimsuffix(d, ".")))])
    error_message = "redirect_domains must not contain cusati.us or www.cusati.us: the apex and www are reserved for a family site (ADR-0006)."
  }

  validation {
    condition     = length(distinct(var.redirect_domains)) == length(var.redirect_domains)
    error_message = "redirect_domains must not list a hostname twice."
  }
}

variable "billing_account" {
  description = "Cloud Billing account ID that pays for the project, in the form XXXXXX-XXXXXX-XXXXXX. Used only to attach the $5 budget. Supply it in a git-ignored terraform.tfvars; never commit it."
  type        = string
  sensitive   = true

  validation {
    condition     = can(regex("^[0-9A-Fa-f]{6}-[0-9A-Fa-f]{6}-[0-9A-Fa-f]{6}$", var.billing_account))
    error_message = "billing_account must look like XXXXXX-XXXXXX-XXXXXX (hexadecimal groups)."
  }
}

variable "github_repository" {
  description = "The one GitHub repository (owner/name) allowed to authenticate through the Workload Identity provider."
  type        = string
  default     = "djjay0131/website"
}

# The two immutable IDs below are public values, read from the GitHub REST API
# (GET /repos/djjay0131/website -> .id and .owner.id). They are variables, not
# literals, so the module can be pointed at a fork or a re-created repository
# without editing code. Google recommends binding to them because names can be
# re-registered by someone else after a rename or deletion; the numeric IDs
# cannot be reused.
variable "github_repository_id" {
  description = "Immutable numeric ID of github_repository (the OIDC token's repository_id claim)."
  type        = string
  default     = "1212933399"

  validation {
    condition     = can(regex("^[0-9]+$", var.github_repository_id))
    error_message = "github_repository_id must be the numeric repository ID."
  }
}

variable "github_repository_owner_id" {
  description = "Immutable numeric ID of the owner of github_repository (the OIDC token's repository_owner_id claim)."
  type        = string
  default     = "5666389"

  validation {
    condition     = can(regex("^[0-9]+$", var.github_repository_owner_id))
    error_message = "github_repository_owner_id must be the numeric owner ID."
  }
}

variable "hosting_site_id" {
  description = "ID of the default Firebase Hosting site. Null means the project ID, which is what Firebase uses for a project's default site. Site IDs are globally unique; override only if the project ID is already taken as a site ID."
  type        = string
  default     = null
}

# ---------------------------------------------------------------------------
# Phase 2 (issue #16): the content bucket and the satellites that publish to it.
# ---------------------------------------------------------------------------

variable "content_bucket_name" {
  description = "Name of the content bucket satellites publish to (SEAM-2). Null means <project_id>-content. Bucket names are globally unique across all of Cloud Storage, so this is a variable rather than a literal; override only if the default stem is already taken."
  type        = string
  default     = null

  validation {
    # Cloud Storage bucket naming: 3-63 characters, lowercase letters, digits,
    # hyphens, underscores and dots, starting and ending alphanumeric. Names
    # containing a dot have extra rules (domain verification), so they are
    # rejected here rather than half-supported.
    condition     = var.content_bucket_name == null || can(regex("^[a-z0-9][a-z0-9_-]{1,61}[a-z0-9]$", var.content_bucket_name))
    error_message = "content_bucket_name must be 3-63 characters of lowercase letters, digits, hyphens or underscores, starting and ending with a letter or digit, and must not contain a dot."
  }

  validation {
    condition     = var.content_bucket_name == null || !can(regex("^goog|google", coalesce(var.content_bucket_name, "x")))
    error_message = "content_bucket_name must not begin with \"goog\" or contain \"google\": Cloud Storage reserves those names."
  }
}

# The satellites that may publish, keyed by SOURCE NAME. The key is the same
# string in three places: the manifest's "source" field, the bucket prefix
# sources/<source>/, and the IAM condition bound to that prefix (SEAM-2,
# SEAM-3). Adding a satellite in a later phase is one entry here.
#
# The two numeric IDs per satellite are public values read from the GitHub REST
# API (GET /repos/<owner>/<name> -> .id and .owner.id). Google recommends
# binding to them because a name can be re-registered by someone else after a
# rename or deletion, while the numeric IDs cannot be reused (see wif.tf).
#
# default_branch is the ONLY ref whose runs may publish. For cv that is master,
# not main: cv is a public repository whose default branch is master (ADR-0008
# decision 6, correcting design doc §2).
#
# Phase 3 (issue #24) added phd-milestones here AND NOWHERE ELSE. That is the
# whole point of the for_each design in satellites.tf: the second satellite cost
# one map entry, and no resource block in satellites.tf changed by a character.
# Note its default_branch is main, while cv's is master -- which is exactly why
# the field is per entry rather than a module-wide constant.
#
# phd-milestones is PRIVATE (SEAM-7) and publishes items whose visibility is
# private. Nothing in this map says so, and nothing here should: the identity and
# the prefix boundary are identical for a public and a private satellite. What
# differs is the manifest each publishes, and what the hub's two-output build
# then does with it (ADR-0005). The boundary that keeps phd-milestones' object
# names out of cv's reach is the same one that has always been here -- no
# storage.objects.list, and a prefix-conditioned binding (satellite-role.tf).
variable "satellites" {
  description = "Satellite repositories allowed to publish to the content bucket, keyed by source name. Each gets a keyless service account, its own WIF provider in the satellites pool, and a write grant restricted to gs://<content bucket>/sources/<key>/."
  type = map(object({
    repository          = string # owner/name, matched by the provider condition
    repository_id       = string # immutable numeric repository ID
    repository_owner_id = string # immutable numeric owner ID
    default_branch      = string # the only branch whose runs may publish
  }))

  default = {
    cv = {
      repository          = "djjay0131/cv"
      repository_id       = "1211056144"
      repository_owner_id = "5666389"
      default_branch      = "master"
    }
    phd-milestones = {
      repository          = "djjay0131/phd-milestones"
      repository_id       = "1373915518"
      repository_owner_id = "5666389"
      default_branch      = "main"
    }
    # Satellite 3 (D10, 2026-09-25). PUBLIC repository, public item: its MkDocs
    # site lands at /projects/kgis/kgis-docs/. Public or private changes nothing
    # about the prefix boundary -- the grant is the same custom role with the same
    # startsWith condition, which is the point of the for_each design.
    #
    # Both ids read from the GitHub REST API on 2026-09-25, not copied from a
    # brief: a wrong repository_id makes the provider condition unsatisfiable and
    # the satellite can never authenticate, which looks like a credentials problem
    # and is not one.
    kgis = {
      repository          = "djjay0131/agentic-kgis"
      repository_id       = "1295802912"
      repository_owner_id = "5666389"
      default_branch      = "main"
    }
    # Satellite 4 (D10, 2026-10-01). PRIVATE repository, PRIVATE item: its Quarto
    # site is served only in the private build, behind the gate, and never on the
    # public path. The grant is the same custom role with the same startsWith
    # condition; the private/public distinction lives in the manifest's
    # visibility and the hub's render, not in the satellite's IAM.
    #
    # Both ids read from the GitHub REST API on 2026-10-01, not copied from a
    # brief. Confirmed private: true at that time.
    agentic-kg-research = {
      repository          = "djjay0131/agentic-kg-research"
      repository_id       = "1384242888"
      repository_owner_id = "5666389"
      default_branch      = "main"
    }
    # Satellite 5 (D10, 2026-10-03). PUBLIC repository (private: false read
    # live), PRIVATE items: the proposal PDF and its generated landing page are
    # declared visibility: private and are not added to the publish allowlist in
    # this wave (SEAM-C4), so they render in the private build only. The grant is
    # again the same custom role with the same startsWith condition; the
    # private/public distinction lives in the manifest's visibility, not in the
    # satellite's IAM.
    #
    # The key is construction-ai, NOT the repository name: the SA is named
    # publish-<key> and a service-account ID is at most 30 characters, while
    # publish-construction-ai-proposal would be 32 (SEAM-C1). Precedent: kgis for
    # agentic-kgis. default_branch is master, not main.
    #
    # Both ids read from the GitHub REST API on 2026-10-03, not copied from a
    # brief; the same read returned default_branch master.
    construction-ai = {
      repository          = "djjay0131/construction-ai-proposal"
      repository_id       = "1134376420"
      repository_owner_id = "5666389"
      default_branch      = "master"
    }
    # Satellite 6 (owner request, 2026-10-13). PRIVATE repository, PRIVATE
    # items: generated views of the SANER 2027 study's design, task pool, plan
    # and timeline. The paper is under DOUBLE-ANONYMOUS review until
    # notification (2026-12-08), so a public page tying the owner's name to the
    # study risks a desk reject: every item is visibility: private, the
    # satellite's own build fails on any non-private item, and nothing is added
    # to site/publish-allowlist.json. As with satellites 4 and 5, the grant is
    # the same custom role with the same startsWith condition; the
    # private/public distinction lives in the manifest's visibility and the
    # allowlist, not in the satellite's IAM.
    #
    # The key is saner2027, NOT the repository name: publish-<key> must fit the
    # 30-character service-account ID limit, and
    # publish-saner2027-governed-agents would be 33 (ADR-0019 decision 2).
    # default_branch is master, not main.
    #
    # Both ids read from the GitHub REST API on 2026-10-13, not copied from a
    # brief; the same read returned default_branch master and private: true.
    saner2027 = {
      repository          = "djjay0131/saner2027-governed-agents"
      repository_id       = "1409006235"
      repository_owner_id = "5666389"
      default_branch      = "master"
    }
    # Satellite 7 (owner request, 2026-11-13). PRIVATE repository, PRIVATE
    # items: the WSESE 2027 workshop paper project (status, method spec, draft).
    # Same reason and same rule as satellite 6: once submitted the paper is under
    # double-anonymous review (submission 2026-11-27, notification 2026-12-11), so
    # every item is visibility: private, the satellite's build fails on any
    # non-private item, and nothing is added to site/publish-allowlist.json.
    #
    # The key is wsese2027, NOT the repository name: publish-<key> must fit the
    # 30-character service-account ID limit, and
    # publish-wsese2027-governed-research would be 35 (ADR-0019 decision 2).
    #
    # Both ids read from the GitHub REST API on 2026-11-13, not copied from a
    # brief; the same read returned default_branch main and private: true.
    wsese2027 = {
      repository          = "djjay0131/wsese2027-governed-research"
      repository_id       = "1456871642"
      repository_owner_id = "5666389"
      default_branch      = "main"
    }
  }

  validation {
    # SEAM-2: <source> matches ^[a-z][a-z0-9-]{0,38}$ and equals the manifest's
    # source. The bucket prefix and the IAM condition are built from this key.
    condition     = alltrue([for source in keys(var.satellites) : can(regex("^[a-z][a-z0-9-]{0,38}$", source))])
    error_message = "Each satellite key is a source name: a lowercase letter followed by up to 38 lowercase letters, digits or hyphens (SEAM-2)."
  }

  validation {
    # The service account is named publish-<source>. A service account ID is
    # 6-30 characters, so the source name may be at most 22.
    condition     = alltrue([for source in keys(var.satellites) : length(source) <= 22])
    error_message = "A satellite key must be at most 22 characters: the service account is named publish-<key> and a service account ID is limited to 30 characters."
  }

  validation {
    # The WIF provider is named github-<source>. A provider ID is 4-32
    # characters, so the source name may be at most 25 -- less binding than the
    # service-account limit above, but checked so a rename cannot slip past.
    condition     = alltrue([for source in keys(var.satellites) : length(source) <= 25])
    error_message = "A satellite key must be at most 25 characters: the workload identity provider is named github-<key> and a provider ID is limited to 32 characters."
  }

  validation {
    condition     = alltrue([for satellite in values(var.satellites) : can(regex("^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", satellite.repository))])
    error_message = "Each satellite's repository must be in owner/name form, for example djjay0131/cv."
  }

  validation {
    condition     = alltrue([for satellite in values(var.satellites) : can(regex("^[0-9]+$", satellite.repository_id)) && can(regex("^[0-9]+$", satellite.repository_owner_id))])
    error_message = "Each satellite's repository_id and repository_owner_id must be the numeric IDs from the GitHub API, not names."
  }

  validation {
    # The branch name is interpolated into a principalSet member as
    # refs/heads/<default_branch>. A leading refs/heads/, a wildcard or a space
    # would silently produce a binding that admits nothing.
    condition     = alltrue([for satellite in values(var.satellites) : can(regex("^[A-Za-z0-9._/-]+$", satellite.default_branch)) && !startswith(satellite.default_branch, "refs/")])
    error_message = "Each satellite's default_branch is a bare branch name such as master or main: no refs/heads/ prefix, no wildcards and no spaces."
  }
}

# ADR-0030 decision 4 (2026-11-13). Satellites whose REPOSITORY NAMES must not
# appear in this public repository -- work under double-anonymous review, where
# a committed repository name could state that the owner has submitted that
# work. Same shape and the same validations as var.satellites; the two maps are
# merged into local.all_satellites, and a key in both is an error. Supplied from
# infra/private-satellites.auto.tfvars on the owner's machine, which .gitignore
# excludes. Their source keys are opaque (qx-*) and carry no venue or topic.
#
# NO DEFAULT, on purpose: a plan run without the roster must fail at input
# rather than plan the destruction of every private satellite's identity.
# Targeted CI runs pass TF_VAR_private_satellites='{}' explicitly.
variable "private_satellites" {
  description = "Satellites whose repository names are kept out of this public repository (ADR-0030). Same shape as var.satellites; merged with it. Supplied from the gitignored infra/private-satellites.auto.tfvars."
  type = map(object({
    repository          = string
    repository_id       = string
    repository_owner_id = string
    default_branch      = string
  }))
  # No default (see above).

  validation {
    # A source key is one name for one prefix, one service account and one
    # provider. merge() would silently let a private entry re-point a committed
    # satellite's identity at another repository, so a shared key FAILS here.
    condition     = length(setintersection(keys(var.satellites), keys(var.private_satellites))) == 0
    error_message = "A satellite key appears in both var.satellites and var.private_satellites (ADR-0030)."
  }

  validation {
    # SEAM-2: <source> matches ^[a-z][a-z0-9-]{0,38}$ and equals the manifest's
    # source. The bucket prefix and the IAM condition are built from this key.
    condition     = alltrue([for source in keys(var.private_satellites) : can(regex("^[a-z][a-z0-9-]{0,38}$", source))])
    error_message = "Each satellite key is a source name: a lowercase letter followed by up to 38 lowercase letters, digits or hyphens (SEAM-2)."
  }

  validation {
    # The service account is named publish-<source>. A service account ID is
    # 6-30 characters, so the source name may be at most 22.
    condition     = alltrue([for source in keys(var.private_satellites) : length(source) <= 22])
    error_message = "A satellite key must be at most 22 characters: the service account is named publish-<key> and a service account ID is limited to 30 characters."
  }

  validation {
    # The WIF provider is named github-<source>. A provider ID is 4-32
    # characters, so the source name may be at most 25 -- less binding than the
    # service-account limit above, but checked so a rename cannot slip past.
    condition     = alltrue([for source in keys(var.private_satellites) : length(source) <= 25])
    error_message = "A satellite key must be at most 25 characters: the workload identity provider is named github-<key> and a provider ID is limited to 32 characters."
  }

  validation {
    condition     = alltrue([for satellite in values(var.private_satellites) : can(regex("^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", satellite.repository))])
    error_message = "Each satellite's repository must be in owner/name form, for example djjay0131/cv."
  }

  validation {
    condition     = alltrue([for satellite in values(var.private_satellites) : can(regex("^[0-9]+$", satellite.repository_id)) && can(regex("^[0-9]+$", satellite.repository_owner_id))])
    error_message = "Each satellite's repository_id and repository_owner_id must be the numeric IDs from the GitHub API, not names."
  }

  validation {
    # The branch name is interpolated into a principalSet member as
    # refs/heads/<default_branch>. A leading refs/heads/, a wildcard or a space
    # would silently produce a binding that admits nothing.
    condition     = alltrue([for satellite in values(var.private_satellites) : can(regex("^[A-Za-z0-9._/-]+$", satellite.default_branch)) && !startswith(satellite.default_branch, "refs/")])
    error_message = "Each satellite's default_branch is a bare branch name such as master or main: no refs/heads/ prefix, no wildcards and no spaces."
  }
}

# ---------------------------------------------------------------------------
# Phase 3 (issue #24): the private bucket, the gate and its supporting services.
# ---------------------------------------------------------------------------

variable "private_bucket_name" {
  description = "Name of the private bucket the gate serves from (SEAM-1). Null means <project_id>-private. Bucket names are globally unique across all of Cloud Storage, so this is a variable rather than a literal; override only if the default stem is already taken."
  type        = string
  default     = null

  validation {
    # Same Cloud Storage naming rules as content_bucket_name: 3-63 characters,
    # lowercase letters, digits, hyphens and underscores, starting and ending
    # alphanumeric. Dots are rejected rather than half-supported, because a name
    # containing a dot requires domain verification.
    condition     = var.private_bucket_name == null || can(regex("^[a-z0-9][a-z0-9_-]{1,61}[a-z0-9]$", var.private_bucket_name))
    error_message = "private_bucket_name must be 3-63 characters of lowercase letters, digits, hyphens or underscores, starting and ending with a letter or digit, and must not contain a dot."
  }

  validation {
    condition     = var.private_bucket_name == null || !can(regex("^goog|google", coalesce(var.private_bucket_name, "x")))
    error_message = "private_bucket_name must not begin with \"goog\" or contain \"google\": Cloud Storage reserves those names."
  }

  validation {
    # The two buckets must not be the same bucket. They have opposite access
    # models -- satellites write to one under prefix conditions, and only the
    # gate reads the other -- so collapsing them would put private rendered
    # output in a bucket every satellite can write to.
    condition     = var.private_bucket_name == null || var.content_bucket_name == null || var.private_bucket_name != var.content_bucket_name
    error_message = "private_bucket_name must differ from content_bucket_name: the content bucket is written by satellites, and the private bucket is read only by the gate."
  }
}

variable "firestore_location" {
  description = "Location of the Firestore database holding the member allowlist. PERMANENT: a database's location cannot be changed after it is created, so changing this later means a new database and a migration. Defaults to the project's region (us-east1), matching the gate and both buckets."
  type        = string
  default     = "us-east1"

  validation {
    # A Firestore location is either a region (us-east1) or a multi-region
    # (nam5, eur3). The shape is checked, not the membership: the valid list
    # changes as Google adds locations, and an invalid one fails loudly at apply
    # rather than silently.
    condition     = can(regex("^[a-z][a-z0-9-]{2,29}$", var.firestore_location))
    error_message = "firestore_location must be a Firestore location id such as us-east1 (regional) or nam5 (multi-region). See https://cloud.google.com/firestore/docs/locations."
  }
}

variable "gate_image" {
  description = "Container image for the hub-gate Cloud Run service. Defaults to Google's public sample container, which is a PLACEHOLDER: .github/workflows/gate.yml pushes the real gate image to Artifact Registry and deploys it, and Terraform ignores changes to this field afterwards (see gate.tf). Terraform creates the service so the invoker policy, runtime identity and scaling live in reviewed code rather than in a workflow."
  type        = string
  default     = "us-docker.pkg.dev/cloudrun/container/hello"

  validation {
    condition     = length(trimspace(var.gate_image)) > 0
    error_message = "gate_image must not be empty: Cloud Run requires an image to create a service."
  }
}

variable "gate_max_instance_count" {
  description = "Maximum Cloud Run instances for the gate (orchestration brief §4 Phase 3: maximum 3). The minimum is fixed at 0 in gate.tf so the service scales to zero and costs nothing at rest (design doc §6, §8). This caps what a burst of traffic to a public *.run.app URL can spend against the $5 budget."
  type        = number
  default     = 3

  validation {
    condition     = var.gate_max_instance_count >= 1 && var.gate_max_instance_count <= 10 && floor(var.gate_max_instance_count) == var.gate_max_instance_count
    error_message = "gate_max_instance_count must be a whole number between 1 and 10. The design calls for 3; a larger cap needs a decision about the budget."
  }
}

variable "ops_email" {
  description = "Where operational alerts go. Not a secret -- it is the owner's own address and appears in the notification channel. Override with TF_VAR_ops_email when handing the deployment to a different operator. The address must click Google's verification link after the first apply, or the channel accepts alerts and silently delivers nothing."
  type        = string
  default     = "djjay@vt.edu"

  validation {
    condition     = can(regex("^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", var.ops_email))
    error_message = "ops_email must be a single email address."
  }
}

variable "ops_sms_number" {
  description = "Optional phone number in E.164 form (for example +15035550123) for the SECOND alert channel, which does not depend on email. Empty (the default) creates no SMS channel at all. Not a secret, but it is personal data: set it with TF_VAR_ops_sms_number or a git-ignored terraform.tfvars rather than committing it. Like the email channel it must be VERIFIED after the first apply -- Google sends a code by SMS and it is entered in the console -- and until then it accepts alerts and delivers nothing. Google's own caveat applies: SMS is not a fully reliable channel type and may be unavailable in some regions, which is why it is a second channel beside email rather than a replacement for it."
  type        = string
  default     = ""

  validation {
    condition     = var.ops_sms_number == "" || can(regex("^\\+[1-9][0-9]{7,14}$", var.ops_sms_number))
    error_message = "ops_sms_number must be empty, or an E.164 number: a leading +, then 8 to 15 digits, with no spaces, dashes or parentheses."
  }
}

# ---------------------------------------------------------------------------
# Wave 0 (#54): the gate's CSRF accepted-origin set.
# ---------------------------------------------------------------------------

variable "gate_extra_allowed_origins" {
  description = "Additional origins the gate's CSRF check accepts, BEYOND the two rendered automatically into GATE_ALLOWED_ORIGINS (the site domain, and the service's project-number *.run.app URL). Empty by default, which is the intended state. The one known candidate is this service's OLDER <service>-<hash>-<regioncode>.a.run.app spelling, which is also live on this project and which Terraform cannot render itself: reading google_cloud_run_v2_service.gate.uri from the service's own env block is a self-reference cycle. Adding an origin WIDENS what may make a state-changing request to the gate, so add one only after confirming the gate actually serves on it (terraform output -raw gate_allowed_origins_check_command)."
  type        = list(string)
  default     = []

  validation {
    condition = alltrue([
      for origin in var.gate_extra_allowed_origins :
      can(regex("^https://[A-Za-z0-9._-]+(:[0-9]{1,5})?$", origin))
    ])
    error_message = "Each entry must be a serialized https origin -- https://host or https://host:port, with no path, trailing slash, query or fragment. The gate drops malformed entries rather than guessing at them."
  }
}

# ---------------------------------------------------------------------------
# Wave 6 notes-sync (ADR-0022, D18): the gate commits annotations to a `notes`
# branch in each destination repository through a GitHub App.
# ---------------------------------------------------------------------------

variable "notes_export_enabled" {
  description = "Turn on the annotation notes-sync (the gate commits to a `notes` branch). FALSE by default: the subsystem is dormant until the owner has created the GitHub App, reported its id and installation id, and created the `notes-export-app-key` secret. Set it true only after those two owner steps; a half-configured gate would fail its sync closed (retry/dead-letter), never silently."
  type        = bool
  default     = false
}

variable "notes_export_app_id" {
  description = "The GitHub App id (owner-reported, from owner step 1). Not a secret. Empty keeps the sync dormant."
  type        = string
  default     = ""
}

variable "notes_export_installation_id" {
  description = "The GitHub App installation id on the two destination repositories (owner-reported, from owner step 1). Not a secret. Empty keeps the sync dormant."
  type        = string
  default     = ""
}

variable "invite_enabled" {
  description = "Send member invitation emails (D34 / ADR-0031). FALSE by default: dormant until the Gmail OAuth secret exists and the gate identity has secretAccessor on it."
  type        = bool
  default     = false
}

variable "invite_from" {
  description = "The authorized Gmail address invitations come from. Empty keeps the sender dormant even when invite_enabled is true."
  type        = string
  default     = ""
}

variable "invite_from_name" {
  description = "Display name on the invitation From header."
  type        = string
  default     = "Jason Cusati"
}

variable "invite_secret_name" {
  description = "Secret Manager secret holding the Gmail OAuth client id, client secret and refresh token. A secret NAME, not a value."
  type        = string
  default     = "gate-invite-gmail"
}

"""Runtime configuration.

Rules (BUILD_PLAN C1):

* The environment is explicit: ``BASIS_ENV`` must be set in the process environment to one
  of ``dev``, ``test``, ``staging``, ``prod``. Nothing is inferred from which other
  variables happen to be present.
* A ``.env`` file is read only when ``BASIS_ENV=dev``. In ``test``, ``staging`` and
  ``prod`` every value comes from the process environment (in the cloud, Secret Manager
  values are injected as environment variables by Cloud Run).
* ``staging`` and ``prod`` refuse to start when a required value is missing.
* Secret values are ``SecretStr`` and connection strings are excluded from ``repr``, so
  printing or logging the settings object does not leak them. Validation errors hide
  their input for the same reason.
* ``GIT_SHA`` is the commit the code was built from: CI passes it to the image, and every
  run records it as its ``workflow_version`` (``runs.workflow_version``), every paid call as
  its ``build_sha``. Unset (or empty) with ``BASIS_ENV=dev``, it is read from the checkout
  the code runs from (:func:`checkout_sha`: ``git rev-parse HEAD``, with ``-dirty`` when
  ``basis/`` has a change that is not committed), so a local stack no longer records
  ``unknown`` (EVAL_REPORT 166); where git cannot say (no checkout, no git) it stays
  ``unknown``. In ``test``, ``staging`` and ``prod`` the value is only what the environment
  gives.
"""

from __future__ import annotations

import os
import re
import subprocess
from decimal import Decimal
from email.utils import parseaddr
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Final, Literal, get_args

from pydantic import (
    AliasChoices,
    Field,
    SecretStr,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from basis.llm.families import (
    CLAUDE_EFFORTS,
    is_claude_model,
    is_reasoning_model,
    refuses_no_effort,
)

Env = Literal["dev", "test", "staging", "prod"]
#: What the build records when nobody said which commit it is.
UNKNOWN_SHA: Final = "unknown"
#: The checkout the running code comes from (``backEnd/``) and its package.
_PACKAGE_DIR: Final = Path(__file__).resolve().parent


@lru_cache(maxsize=1)
def checkout_sha() -> str | None:
    """:func:`sha_of` the ``basis`` package, once per process (a git call at start-up, never
    per request)."""
    return sha_of(_PACKAGE_DIR)


def sha_of(directory: Path) -> str | None:
    """The commit of the checkout ``directory`` is in, ``<sha>-dirty`` when ``directory`` has an
    uncommitted change (staged, unstaged or a new file not ignored), so a version never claims
    a clean commit it is not; None when git cannot say (no git, not a checkout)."""

    def git(*args: str) -> str | None:
        try:
            done = subprocess.run(
                ["git", *args],
                cwd=directory,
                capture_output=True,
                text=True,
                check=True,
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return done.stdout.strip()

    sha = git("rev-parse", "HEAD")
    if not sha or not re.fullmatch("[0-9a-f]{40}([0-9a-f]{24})?", sha):
        return None
    status = git("status", "--porcelain", "--untracked-files=normal", "--", ".")
    if status is None:
        return None
    return f"{sha}-dirty" if status else sha


# A reasoning effort: OpenAI's ``reasoning_effort`` on a reasoning model ("none" and
# "minimal" are OpenAI only), Claude's ``output_config.effort`` on a ``claude-*`` model.
Effort = Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
RateLimitStore = Literal["memory", "postgres"]
_DEPLOYED_ENVS: Final = frozenset({"staging", "prod"})

ENV_VAR: Final = "BASIS_ENV"
DEFAULT_DEV_ENV_FILE: Final = ".env"
VALID_ENVS: Final[tuple[str, ...]] = get_args(Env)
# Per-photo output budgets when VISION_MAX_TOKENS is unset (EVAL_REPORT section 12.1).
VISION_MAX_TOKENS_REASONING: Final = 6000
VISION_MAX_TOKENS_DEFAULT: Final = 1200
# Output budget of the extraction fallback when EXTRACTION_FALLBACK_MAX_TOKENS is unset: an
# OpenAI reasoning model gets what EVAL_REPORT section 17.1 ran it at (it spends output on
# reasoning first), and so does any model when the fallback asks for every missing field
# (EXTRACTION_FALLBACK_SCOPE=missing: dozens of values, section 17.1 ran every model at
# 8000); otherwise the 800 the pipeline always used for the few critical fields.
EXTRACTION_MAX_TOKENS_REASONING: Final = 8000
EXTRACTION_MAX_TOKENS_DEFAULT: Final = 800

# A browser origin as the Origin header carries it: scheme, host, optional port, nothing else.
_ORIGIN: Final = re.compile(r"https?://[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(?::\d{1,5})?")
_LOCAL_ORIGIN: Final = re.compile(r"http://(?:localhost|127\.0\.0\.1)(?::\d{1,5})?")
# APP_URL: an origin with an optional path (the frontend may live under one), nothing after.
_APP_URL: Final = re.compile(
    r"https?://[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(?::\d{1,5})?(?:/[^\s?#]*[^\s?#/])?"
)
_LOCAL_URL: Final = re.compile(r"http://(?:localhost|127\.0\.0\.1)(?::\d{1,5})?(?:/|$)")
# Where the public site's pages are served locally (`python3 -m http.server 8752` in web/site):
# the origins allowed to post the demo form in dev and test when DEMO_REQUEST_ALLOWED_ORIGINS
# is unset.
LOCAL_SITE_ORIGINS: Final = ("http://127.0.0.1:8752", "http://localhost:8752")

# One bare address for ALERT_EMAIL_TO and DEMO_REQUEST_NOTIFY_EMAIL: no display name, no list
# (the relay sends one message).
_EMAIL: Final = re.compile(r"[^@\s,;<>]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?")

_REQUIRED_IN_DEPLOYED: Final = ("database_url", "gcs_bucket", "firebase_project_id")
_REQUIRED: Final[dict[str, tuple[str, ...]]] = {
    "dev": (),
    "test": (),
    "staging": _REQUIRED_IN_DEPLOYED,
    "prod": _REQUIRED_IN_DEPLOYED,
}


class ConfigError(RuntimeError):
    """Configuration is missing or invalid.

    Deliberately not a ``ValueError``: pydantic would wrap a ``ValueError`` raised in a
    validator into a ``ValidationError``; this one propagates with only our message.
    """


def required_in(env: Env) -> tuple[str, ...]:
    """Names of the settings fields that must be set in ``env``."""
    return _REQUIRED[env]


class Settings(BaseSettings):
    """Process configuration. Build it with :func:`load_settings`, not directly."""

    model_config = SettingsConfigDict(
        env_file=None,  # chosen per construction by load_settings()
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        frozen=True,
        hide_input_in_errors=True,
    )

    env: Env = Field(validation_alias=ENV_VAR)
    # The build (module doc): read from the checkout in dev when unset.
    git_sha: str = UNKNOWN_SHA
    log_level: LogLevel = "INFO"
    # LOG_HTTP_REQUESTS (false; EVAL_REPORT 167): the HTTP client libraries' own line for every
    # request (httpx logs each one at INFO: 35,912 of the local worker's 35,927 lines, the
    # provider health checks) is left out; their warnings and errors are kept. true: every
    # request is logged again, at the level LOG_LEVEL allows (basis.obs.logging).
    log_http_requests: bool = False
    database_url: str | None = Field(default=None, repr=False)
    # Connections held per process (SQLAlchemy pool_size; max_overflow is always 0).
    db_pool_size: int = Field(default=5, ge=1, le=100)
    # Cloud SQL instance connection name ("project:region:instance"). When set, the
    # engine connects through the Cloud SQL Python Connector instead of database_url.
    cloud_sql_instance: str | None = None
    temporal_address: str = "localhost:7233"
    temporal_namespace: str = "default"
    temporal_api_key: SecretStr | None = None
    temporal_task_queue: str = "basis-studies"
    temporal_worker_versioning: bool = False
    temporal_deployment_name: str = "basis-worker"
    temporal_build_id: str | None = None  # defaults to git_sha when unset
    photo_concurrency: int = Field(default=5, ge=1, le=32)
    review_reminder_days: int = Field(default=7, ge=1)
    review_deadline_days: int = Field(default=30, ge=1)
    # How long a firm invitation can be accepted (basis.db.repositories.invitation).
    invitation_ttl_days: int = Field(default=14, ge=1, le=90)
    # Whether a signed-in user may create a firm with POST /v1/orgs (docs/api/FIRMS.md section
    # 1). Off by default: Basis sets each firm up (python -m basis.admin create-firm invites
    # its owner), and the firm's admin invites its engineers (Bryan, 2026-11-06). EVAL_REPORT 94.
    firm_self_serve: bool = False
    # A first sign-in whose verified email a firm member already has joins that member's
    # user instead of creating a second user (basis.db.repositories.user, docs/api/FIRMS.md
    # "One person, one user"). Off by default: a verified email shows who held the address
    # when it was verified, not that it is the same person, so production links a
    # recreated account through the operator (python -m basis.admin link-account).
    # Local stacks turn it on (docker-compose.web.yml), where the Auth emulator loses its
    # accounts on restart. EVAL_REPORT section 93.
    auth_link_verified_email: bool = False
    # Where the app lives for the people we email (docs/api/FIRMS.md): the invitation says
    # "sign in to Basis at APP_URL". scheme://host[:port][/path], no trailing slash; outside
    # dev and test https (or http://localhost). Unset, the email says "sign in to Basis".
    app_url: str | None = None
    # Transactional email (basis.email). "log" (the default) logs the rendered message and
    # sends nothing; "smtp" sends through SMTP_HOST (STARTTLS, or implicit TLS on port 465)
    # as EMAIL_FROM ("Name <address>" or an address), with SMTP_USERNAME/SMTP_PASSWORD when
    # the relay authenticates by credentials. Only the relay sends; the API and the CLI
    # enqueue. A provider's HTTP API is the slot described in basis.email.sender.
    email_provider: Literal["log", "smtp"] = "log"
    email_from: str | None = None
    smtp_host: str | None = None
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    smtp_starttls: bool = True
    # The lowest firm role that may read a study's spend (GET /v1/studies/{id}/spend and
    # /calls, docs/api/SPEND.md): what the firm pays per call is the owner's by default; a
    # lower role gets 403, a non-member 404. "viewer" restores the behaviour before it.
    spend_access_role: Literal["viewer", "engineer", "owner"] = "owner"
    # PUT /v1/studies/{id}/intake without If-Match: accepted (false, the default, for clients
    # that predate the intake's ETag) or 428 Precondition Required (true); a stale If-Match
    # is 412 either way (docs/api/STUDY_RESULT.md).
    intake_require_if_match: bool = False
    # POST .../report/sign by an engineer who has saved no signer details (PUT /v1/me/signer):
    # signed with the `engineer` the request names, as every signing was before (false, the
    # default, while the web app still asks for the details at signing), or refused with 409
    # E.REPORT_SIGNER_DETAILS_MISSING (true: a report is signed only with the signer's own saved
    # details). Saved details are always used when they exist (EVAL_REPORT 91;
    # docs/api/SIGNERS.md).
    report_signer_details_required: bool = False
    study_budget_usd: float = Field(default=25.0, gt=0)
    relay_poll_seconds: float = Field(default=2.0, gt=0)
    gcs_bucket: str | None = None
    firebase_project_id: str | None = None
    rate_limit_reads_per_min: int = Field(default=240, gt=0)
    rate_limit_mutations_per_min: int = Field(default=60, gt=0)
    # Where the per-caller budgets are counted (basis.api.ratelimit, ratelimit_pg): "memory"
    # is one budget per API process, "postgres" one budget per caller across every process
    # (the rate_limit_hits table). Unset: postgres in staging and prod, memory in dev and
    # test; "memory" is refused in staging and prod, where several instances serve the API.
    rate_limit_store: RateLimitStore | None = None
    # Browser origins allowed to call the API (CORS), comma-separated, e.g.
    # "https://cost-seg-basis.web.app,http://localhost:3000". Each is scheme://host[:port]
    # with no path. Empty: no CORS headers, so only same-origin pages and non-browser
    # clients can use the API. Outside dev and test "*" is refused, and so is plain http
    # except for localhost (a local frontend pointed at staging).
    cors_allowed_origins: Annotated[tuple[str, ...], NoDecode] = ()
    # Local stacks without GCS (dev and test only): the API's own base URL as the browser
    # reaches it, e.g. "http://127.0.0.1:8000". Local storage then signs upload URLs on the
    # API's dev upload route (basis.api.local_uploads) so a browser can upload; unset, they
    # are opaque local-upload:// URLs that only tests and scripts can use.
    local_upload_base_url: str | None = None
    # Sentence-embedding model for the evidence corpora (recorded per corpus version).
    # "hash" selects the deterministic test embedder and is refused outside dev and test.
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    # Hybrid retrieval (Retrieval.hybrid -> basis.retrieval.hybrid.hybrid_search): how BM25
    # and vector results are fused, and BM25's weight in "weighted" (max-normalized convex
    # combination; unused by "rrf"). Measured on the 50 retrieval qrels, EVAL_REPORT section
    # 22: RRF (k=60) stays the default. Weighted 0.3 scored 0.019 nDCG@10 higher with
    # unjudged pages counted as misses, but 0.014 lower on condensed lists (unjudged pages
    # removed), so the 50 queries do not show either fusion to be better.
    retrieval_fusion: Literal["rrf", "weighted"] = "rrf"
    retrieval_bm25_weight: float = Field(default=0.5, ge=0.0, le=1.0)
    # The chunk window at ingest (cl100k tokens; basis.retrieval.chunk). A change applies
    # to documents ingested after it; carried-forward documents keep their chunks.
    # EVAL_REPORT section 25: 200/40 (chunks that fit MiniLM's 256 word pieces) and 512-token
    # embedders on 400/80 (e5-small-v2 best, hybrid +0.015 nDCG@10) are inside the noise of
    # the 50 queries, so the defaults stay.
    retrieval_chunk_tokens: int = Field(default=400, ge=50, le=2000)
    retrieval_chunk_overlap: int = Field(default=80, ge=0)
    # What the classifier's search_reference tool and resolve_rule_citations search with:
    # the store's BM25 or Retrieval.hybrid (BM25 + vectors, fused as above). EVAL_REPORT
    # section 25: on the assets eval the two tie (bucket accuracy identical), and through the
    # hybrid 3 of the 77 rules-table citations stop resolving (RRF lets chunks both lists
    # like outrank BM25's exact match), so BM25 stays. Turning hybrid on for the tool should
    # first keep resolve_rule_citations on BM25.
    retrieval_search: Literal["bm25", "hybrid"] = "bm25"

    # ------------------------------------------------------------------ model providers
    # Environment names match the legacy backEnd/.env (agentic/config/settings.py), so an
    # existing .env works unchanged; the newer names are accepted too. Mapping:
    #   OPENAI_API_KEY                       -> openai_api_key
    #   OPENAI_MODEL | TEXT_MODEL            -> text_model   (extraction fallback model)
    #   EXTRACTION_GROUNDED_MODEL            -> extraction_grounded_model (appraisal reading)
    #   VISION_MODEL                         -> vision_model (model for photos)
    #   VISION_SURFACES_MODEL                -> vision_surfaces_model (decomposed surfaces call)
    #   VISION_REASONING_EFFORT              -> vision_reasoning_effort (photos, default low)
    #   VISION_MAX_TOKENS                    -> vision_max_tokens (photo output budget)
    #   AZURE_OPENAI_ENDPOINT / _API_KEY     -> azure_openai_endpoint / azure_openai_api_key
    #   AZURE_OPENAI_API_VERSION             -> azure_openai_api_version (>= 2024-08-01)
    #   AZURE_OPENAI_DEPLOYMENT_NAME         -> azure_openai_deployment_name (default)
    #   AZURE_OPENAI_VISION_DEPLOYMENT       -> azure_openai_vision_deployment
    #   AZURE_OPENAI_NANO_DEPLOYMENT | AZURE_OPENAI_TEXT_DEPLOYMENT
    #                                        -> azure_openai_text_deployment
    #   AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT / _KEY -> azure_document_intelligence_*
    #   LLM_REQUEST_TIMEOUT | LLM_REQUEST_TIMEOUT_SECONDS -> llm_request_timeout_seconds
    #   ANTHROPIC_API_KEY                    -> anthropic_api_key (Claude models, claude-*)
    #   ANTHROPIC_EFFORT                     -> anthropic_effort (thinking depth, default low)
    openai_api_key: SecretStr | None = None
    # The extraction fallback's model and effort: EVAL_REPORT section 17.1's choice,
    # gpt-6-luna at low effort (0.924 of 75 fields, 12/12 critical, the cheapest measured).
    text_model: str = Field(
        default="gpt-6-luna",
        validation_alias=AliasChoices("text_model", "TEXT_MODEL", "OPENAI_MODEL"),
    )
    extraction_reasoning_effort: Effort = "low"
    # The per-photo vision step's production configuration is EVAL_REPORT section 12.1's
    # decision: gpt-6.1-sol, two-call (decomposed) prompts, reasoning effort low, output
    # budget 6000 (Claude Opus 5.5 decomposed is the fallback: VISION_MODEL=claude-opus-5-5).
    vision_model: str = "gpt-6.1-sol"
    # The decomposed step's surfaces-and-room-type call (photo_surfaces) runs on its own
    # model: EVAL_REPORT section 28.1 measured gpt-6-luna equal to gpt-6.1-sol on room type,
    # surface F1 and report rows at an eighteenth of the price (it lists fewer surfaces per
    # photo, with fewer false ones). VISION_MODEL stays the countables call (and the
    # single-call step), so the Opus fallback above needs both settings;
    # VISION_REASONING_EFFORT and VISION_MAX_TOKENS apply to both calls.
    vision_surfaces_model: str = "gpt-6-luna"
    azure_openai_endpoint: str | None = None
    azure_openai_api_key: SecretStr | None = None
    azure_openai_api_version: str = "2024-10-21"
    azure_openai_deployment_name: str | None = None
    azure_openai_vision_deployment: str | None = None
    azure_openai_text_deployment: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "azure_openai_text_deployment",
            "AZURE_OPENAI_TEXT_DEPLOYMENT",
            "AZURE_OPENAI_NANO_DEPLOYMENT",
        ),
    )
    # Claude models (basis.llm.anthropic_provider). A ``claude-*`` request always goes to
    # this provider; ``gpt-*`` and other names go to OpenAI or Azure, whatever the primary.
    anthropic_api_key: SecretStr | None = None
    anthropic_effort: Literal["low", "medium", "high", "xhigh", "max"] = "low"
    # Which configured provider is tried first among those that serve the request's model;
    # the next one is the per-call fallback.
    llm_primary: Literal["azure", "openai", "anthropic"] = "azure"
    llm_request_timeout_seconds: float = Field(
        default=60.0,
        gt=0,
        le=600,
        validation_alias=AliasChoices(
            "llm_request_timeout_seconds", "LLM_REQUEST_TIMEOUT_SECONDS", "LLM_REQUEST_TIMEOUT"
        ),
    )
    # Concurrent model calls per worker process (the provider pool's semaphore).
    llm_concurrency: int = Field(default=4, ge=1, le=64)
    # LLM_LEDGER_ATTEMPTS (true; EVAL_REPORT 168): one llm_calls row for every attempt of a
    # model call, linked by logical_call_id and numbered by call_attempt: an attempt the
    # provider retried or the pool sent to the other host, a failure that reported no usage
    # (a 429, a 5xx, a timeout, a refused request: developer_only, cost 0, shown to Basis
    # developers only) and a call cancelled in flight. Off: one row per call as before 168
    # (an answer, or a failure that reported usage), and the study trace lists each such
    # call's attempts as not recorded. Cost totals are the same either way (section 168.5);
    # what changes is the developers' row count.
    llm_ledger_attempts: bool = True
    # Output budget of each per-photo call. Unset: VISION_MAX_TOKENS_REASONING for an OpenAI
    # reasoning model (it spends the budget on reasoning before the answer; 12.1 ran sol
    # at 6000), else VISION_MAX_TOKENS_DEFAULT (the budget every non-reasoning run used).
    # Read the value in effect through ``vision_output_budget``.
    vision_max_tokens: int | None = Field(default=None, ge=64, le=16384)
    # Reasoning effort of the per-photo calls: OpenAI ``reasoning_effort`` on a reasoning
    # model, the Anthropic effort on a Claude model; ignored by other models. "minimal"
    # is OpenAI only. The study's text calls keep their own (ANTHROPIC_EFFORT, none).
    vision_reasoning_effort: Literal["minimal", "low", "medium", "high", "xhigh", "max"] = "low"
    # The per-photo vision step (basis.vision.analyze): "single" sends one photo_analysis
    # call per photo; "decomposed" sends two narrow calls (photo_countables and
    # photo_surfaces) and merges them (EVAL_REPORT sections 11 and 12.1, the default).
    vision_photo_mode: Literal["single", "decomposed"] = "decomposed"
    # Per-class count fusion (EVAL_REPORT section 15): with "per_class" the decomposed step
    # also sends the countables prompt to VISION_FUSION_MODEL, concurrently, and takes each
    # count class from the source section 15.4 chose (basis.vision.fusion.PER_CLASS_SOURCE).
    # "off" is the two-call step alone. The single-call mode has no countables call, so
    # fusion is inactive there (a deployment pinned to the pre-12.1 configuration keeps it
    # exactly); read the effective value through ``vision_count_fusion_active``.
    vision_count_fusion: Literal["off", "per_class"] = "per_class"
    vision_fusion_model: str = "claude-opus-5-5"
    vision_fusion_reasoning_effort: Effort = "medium"
    # Unset: the family default (see ``extraction_output_budget``). Read the value in effect
    # through ``extraction_output_budget``.
    extraction_fallback_max_tokens: int | None = Field(default=None, ge=64, le=16384)
    # Which appraisal fields the extraction fallback asks the model for (EVAL_REPORT 27):
    # "missing" every catalogue field Azure DI and the regex pass left empty or failed,
    # with the whole document (up to EXTRACTION_FALLBACK_CONTEXT_CHARS) as context, as
    # section 17.1 measured; "critical" only the critical ones, with their sections' pages
    # (before section 27).
    extraction_fallback_scope: Literal["missing", "critical"] = "missing"
    extraction_fallback_context_chars: int = Field(default=60_000, ge=4_000, le=400_000)
    azure_document_intelligence_endpoint: str | None = None
    azure_document_intelligence_key: SecretStr | None = None
    azure_di_timeout_seconds: float = Field(default=180.0, gt=0, le=1800)
    # What one analyzed page costs, for the ledger (EVAL_REPORT section 40): Azure AI
    # Document Intelligence S0 pay-as-you-go, prebuilt-layout, $10 per 1,000 pages
    # (azure.microsoft.com/pricing/details/ai-document-intelligence, checked 2026-10-29; the
    # key-value pairs feature is not a priced add-on). A commitment tier changes it.
    azure_di_usd_per_page: float = Field(default=0.01, ge=0)
    # A critical appraisal field below this confidence sends the extraction to review
    # (S3_SPEC section 4; tuned later by the real-data eval).
    extraction_review_threshold: float = Field(default=0.90, ge=0.0, le=1.0)
    # How an appraisal PDF is read (basis.extraction.pipeline). "grounded" (EVAL_REPORT
    # section 33.5's winner, the default): one structured call on EXTRACTION_GROUNDED_MODEL
    # asks every field for its status, value, page and verbatim quote over Azure DI's page
    # text with labelled selection marks, and the answers are checked mechanically
    # (basis.extraction.grounded; 0.940 of all fields on the 16-document subset, every
    # critical field right, about $0.072 a document on gpt-6.1-sol at effort low). When it
    # cannot run or its call fails (no Azure DI geometry, no provider, a provider error, the
    # budget) the document is read by "pipeline" instead, on the same analysis. "pipeline"
    # (before section 33): Azure DI pairs, the text layer and tables, then one TEXT_MODEL
    # fallback call for what they left (0.825 on the same subset). A UAD 3.6 XML or ZIP
    # upload is read by the XML reader whatever this says.
    extraction_method: Literal["grounded", "pipeline"] = "grounded"
    extraction_grounded_model: str = "gpt-6.1-sol"
    extraction_grounded_reasoning_effort: Effort = "low"
    # The grounded call's output budget: the sweep's 32,000 (about 4,900 output tokens were
    # used at most; an OpenAI reasoning model spends part of it reasoning, and a cut-off
    # answer has no fields). Only the tokens used are billed; the study budget reserves it
    # all before the call (basis.llm.call), about $0.35 on gpt-6.1-sol.
    extraction_grounded_max_tokens: int = Field(default=32000, ge=1024, le=128000)

    # The room step (reconcile_rooms, EVAL_REPORT section 16.5): per room of the revision,
    # one-photo rooms take the per-photo analysis as their inventory (ROOM_SINGLE_PHOTO
    # "per_photo"; "reconcile" sends them the call too), multi-photo rooms one
    # room_inventory/ROOM_PROMPT_VERSION call on ROOM_MODEL at ROOM_REASONING_EFFORT, then a
    # surface_material second look (ROOM_MATERIALS: "sensitive" looks at every wainscoting,
    # wall finish and tile, "disagree" only where the photos disagree, "none" skips it) on
    # the same model. ROOM_RECONCILE=false turns the step off: assets come from the
    # per-photo components, as before section 16.
    room_reconcile: bool = True
    room_prompt_version: str = Field(default="v3", pattern=r"^v[1-9]\d*$")
    # gpt-6-luna reconciles within the noise of Sonnet at about half the room step's cost
    # (EVAL_REPORT 28.2 and 31; the production configuration, luna at the reconciler's 4000
    # token budget with Sonnet keeping the second look, was re-run and matched). Materials
    # stay on ROOM_MATERIALS_MODEL because they decide IRS buckets.
    room_model: str = "gpt-6-luna"
    room_reasoning_effort: Effort = "low"
    room_single_photo: Literal["per_photo", "reconcile"] = "per_photo"
    room_materials: Literal["none", "disagree", "sensitive"] = "sensitive"
    # The material second look's own model and effort (EVAL_REPORT 28.2: a cheaper model
    # reconciles rooms within the noise of Sonnet but reads materials worse, so the two can
    # be set apart). Defaults: the second look as section 16.5 measured it, on Sonnet low.
    room_materials_model: str = "claude-sonnet-5-5"
    room_materials_reasoning_effort: Effort = "low"
    # ROOM_OUTSIDE_MODEL (EVAL_REPORT 121; unset by default, which keeps the room step as it
    # was): the model that reconciles a multi-photo room photographed from outside (a room
    # whose type is exterior or parking), at ROOM_OUTSIDE_REASONING_EFFORT, with every
    # photograph in one call, instead of ROOM_MODEL in slices of ten whose larger count is
    # kept. ONE CALL HOLDS TWENTY PHOTOGRAPHS: an outside room of twenty-one or more is read
    # in slices of at most twenty and the larger slice's count is kept, the rule this
    # setting exists to replace, on this model. Such a room is flagged, with or without the
    # setting (`outside_slices:<n>` on the room and on its counted rows; the catalogue's
    # CHECK_OUTSIDE_ROOM_IN_SLICES);
    # the limit is not raised because no call of more than thirteen was measured. Measured on the
    # client property's thirteen outside photographs as one group with room_inventory/v3 on
    # gpt-6.1-sol at low effort, eleven readings on three per-photo inputs and through the
    # room step (121.7): 23 to 30 windows (the property has 26 to 36; inside in 8 of 11, the
    # misses 4 to 12 % under), 9 to 15 outside lights (8 to 16; 11 of 11), 4 to 7 exterior
    # doors (3 to 5; 8 of 11), at $0.044 a study. The same call on gpt-6-luna counted 12 to 15
    # windows and on claude-sonnet-5-5 14, so the model is the setting, not only the single
    # call. It is not inside the range in every repeat, which is why it is off and not
    # proposed as the default. It acts on outside photographs that are ONE room: the
    # file-name grouping makes one room per outside view unless the study's room_aliases or a
    # merge at the rooms review joins them (121.8: joining them by default is not built).
    # Not measured: a second property, a two-photo outside room, a live study.
    room_outside_model: str | None = None
    room_outside_reasoning_effort: Effort = "low"
    # How analyze_photo puts a photo in a room (EVAL_REPORT 23.3 and 27): "filename" groups
    # by the file name's room (basis.vision.rooms.group_photos, after the study's
    # room_aliases) and uses the model's room identity only for a name that says nothing
    # (IMG_1234.JPG); "model" always uses the model's room identity (before section 27).
    room_grouping: Literal["filename", "model"] = "filename"
    # Measured but off (EVAL_REPORT 26.10, to be confirmed on a second client package):
    # ROOM_STEP_MODE=room_call gives every interior room (a room whose voted type is not
    # exterior, parking or mechanical: basis.vision.room_step.room_path) one
    # room_photos_inventory/v2 call with all its photos on ROOM_CALL_MODEL at
    # ROOM_CALL_REASONING_EFFORT, instead of the reconciliation call over per-photo lists
    # (section 26.6: room count MAE 0.236 against 0.350); exterior, site and mechanical
    # rooms keep the "reconcile" path (the ROOM_* settings above, 26.7).
    room_step_mode: Literal["reconcile", "room_call"] = "reconcile"
    room_call_model: str = "claude-opus-5-5"
    room_call_reasoning_effort: Effort = "high"
    # MATERIALS_SECOND_LOOK=surface_crops (EVAL_REPORT 26.3, measured but off): the wall,
    # floor and ceiling masks of Mask2Former (SURFACE_SEGMENTER: "local" runs the measured
    # Swin-L ADE20K panoptic checkpoint in the worker on the CPU; "replicate" a community
    # Swin-S ADE20K semantic deployment, not measured), one surface_crop_material/v1 call
    # per surface on SURFACE_CROP_MODEL, and the room's wall finish, wainscoting, tile and
    # ceiling finish take the crops' majority answer where a crop answered; elsewhere the
    # per-photo material stands (material hit 0.79 against 0.64). "per_photo" is today's.
    materials_second_look: Literal["per_photo", "surface_crops"] = "per_photo"
    surface_crop_model: str = "claude-sonnet-5-5"
    surface_crop_reasoning_effort: Effort = "low"
    surface_segmenter: Literal["local", "replicate"] = "local"
    surface_segmenter_replicate_version: str = "95798aa39f0e174abceaa1235f757574c7c19feae0967602e1a0f1c2d7f816b1"  # pragma: allowlist secret  # noqa: E501

    # Classification and pricing (process_assets, S3_SPEC section 5). The residual
    # classifier is a tool loop: EVAL_REPORT section 17.2/17.3 chose claude-sonnet-5-5 at
    # low effort. An OpenAI reasoning model can run it on Chat Completions only at
    # CLASSIFY_REASONING_EFFORT=none (gpt-6.1-sol not at all); see _check_models.
    classify_model: str = "claude-sonnet-5-5"
    classify_reasoning_effort: Effort = "low"
    classify_concurrency: int = Field(default=4, ge=1, le=32)
    # residential_rental (27.5-year building) or nonresidential (39-year building). Only
    # for a study with no intake (started before the intake was required, EVAL_REPORT 37):
    # the intake's property_use decides the class of every study that has one.
    property_class: Literal["residential_rental", "nonresidential"] = "residential_rental"
    # The fallback cost year (the study's placed-in-service year applies first). The
    # Historical Cost Index (basis.domain.cost_indices) starts in 1970; a year after the
    # latest published index is priced at that index and flagged (COST_INDICES.md 4).
    cost_year: int = Field(default=2026, ge=1970, le=2100)
    cost_location_factor: float = Field(default=1.0, gt=0, le=3)
    # Where the takeoff's areas come from (basis.domain.measurements; EVAL_REPORT section
    # 35). appraisal: room areas from the appraisal's GLA, basement and garage fields,
    # roof/siding/gutter/landscaping from the footprint and site area, the typical areas
    # only where a field is missing; typical: the legacy typical area per room type for
    # every room and no property-level quantities (the behaviour before section 35).
    takeoff_areas: Literal["appraisal", "typical"] = "appraisal"
    # Whether the appraisal's building sketch is read (basis.extraction.sketch;
    # SKETCH_READER.md; EVAL_REPORT section 96). on: the extraction writes the sketch's
    # area calculation table as `sketch` fields (living area, ground floor, garage, patio,
    # each with its page), and the takeoff uses the ground floor as the footprint and the
    # sketch's garage and patio when the sketch's living area is within
    # TAKEOFF_SKETCH_GLA_TOLERANCE of the printed GLA; outside it the takeoff is today's,
    # with the reason on the roof, siding, gutter and landscaping rows, and the appraisal is
    # flagged at its gate (the gla_vs_sketch reason) so the engineer corrects the
    # figure that is wrong. off (the default:
    # section 96 measured one property, whose sketch and GLA disagree): no sketch field is
    # written or read. The tolerance is a fraction of the GLA, default 0.01 (the three public
    # sample reports of section 96 agree to the square foot; the client's differ by 12.5 %).
    takeoff_sketch: Literal["off", "on"] = "off"
    takeoff_sketch_gla_tolerance: float = Field(default=0.01, ge=0, le=1)
    # Whether the sketch's outline is read from the appraisal PDF's own line work
    # (basis.extraction.sketch_outline; SKETCH_READER.md section 6; EVAL_REPORT section
    # 100). on, with TAKEOFF_SKETCH=on: on each sketch page the extraction closes the solid
    # strokes into loops, believes a loop only when its area and the dimensions of the
    # table's calculation both reproduce a verified row at one scale per page, and writes
    # `sketch.ground_perimeter_ft` (first floor and attached garage as one outline) and
    # `sketch.upper_perimeter_ft`, which the roof and the siding then use in place of the
    # 1.5:1 rectangle. A scanned or image sketch, a loop that does not match, or an
    # attachment the drawing does not show writes nothing, and the reason is kept in the
    # extraction's raw["sketch"]["outline"]. off (the default: section 100 read one client
    # PDF from one sketching tool; every other stored sketch is an image): the PDF's line
    # work is not opened. It gates the reader only: a perimeter an earlier extraction wrote
    # stays in that revision's fields and is used while TAKEOFF_SKETCH is on. Without
    # TAKEOFF_SKETCH=on it does nothing.
    takeoff_sketch_outline: Literal["off", "on"] = "off"
    # Where the cost year and location factor come from. study: the year of the intake's
    # placed_in_service_date and the factor (basis.domain.costs.REGIONAL_COST_FACTORS) of
    # the intake's state, else the appraisal's effective-date year and subject.state, each
    # falling back to the setting with the reason on the cost row; setting: COST_YEAR and
    # COST_LOCATION_FACTOR for every study.
    cost_index: Literal["study", "setting"] = "study"
    # The engineer's unit-cost table (basis.domain.cost_table: JSON, licensed data, never
    # in the repository); unset: only the six legacy rows price (EVAL_REPORT 27, item 6).
    cost_table_path: str | None = None
    # The cost index store (COST_INDICES.md sections 9-12; basis.costs). Every study
    # prices with the store's current values (the released 2020 books seeded, the firm's
    # manual entries, fetched values), a cost year nobody has loaded is priced at the
    # latest loaded index and flagged (cost:YEAR_INDEX_MISSING). COST_INDEX_FETCH on (the
    # default in dev, staging and prod; Bryan's decision 2026-11-02, EVAL_REPORT 77): the
    # refresh job asks the enabled network fetchers too, and a study whose cost year the
    # store lacks asks them before it prices (process_assets); off (the default in test, so
    # no test reaches the network): only the offline sources (the released book; an import
    # file). COST_INDEX_SOURCES: the fetchers the refresh
    # job asks, in order, and the order a year's value is preferred in when several
    # sources hold it (a manual entry always comes first; a value converted from another
    # series never outranks a published one). Known: rsmeans_2020_book (the released
    # file, offline), rsmeans_public (Gordian's free quarterly pages of the same index:
    # the public source, network), rsmeans_api (a stub without a subscription).
    cost_index_fetch: Literal["off", "on"] | None = None
    cost_index_sources: str = "rsmeans_2020_book,rsmeans_public"
    cost_index_fetch_timeout_s: float = Field(default=30.0, gt=0, le=300)
    # RSMeans Data Online (a subscription): the fetcher is unavailable without both.
    rsmeans_api_url: str | None = None
    rsmeans_api_key: SecretStr | None = None
    # The structure model (docs/review_2026-10-15/STRUCTURE_MODEL.md): on writes one
    # concealed row per building system from the appraisal's cost approach (or the RSMeans
    # square-foot model) carved against the itemized assets, depreciates the schedule and
    # reconciles it to the basis; off leaves the schedule to the photographs (the behaviour
    # before 2026-10-30) and the result allocates by the uniform factor, flagged.
    structure_step: Literal["on", "off"] = "on"
    # Where the building's replacement cost new comes from (STRUCTURE_MODEL.md section 7,
    # EVAL_REPORT 44.3): square_foot (the RSMeans Residential 2020 model sized by the facing
    # page's matrix; the sweep's pick), appraisal_total (the appraisal's printed total cost
    # new; the runner-up) or appraisal_parts (the sum of its parts). Without a living area
    # the appraisal's figure is used whatever the setting; without either there is no RCN.
    structure_rcn_source: Literal["square_foot", "appraisal_total", "appraisal_parts"] = (
        "square_foot"
    )
    # The reconciliation-gap fixes (STRUCTURE_MODEL.md sections 8-9, EVAL_REPORT 49), each
    # measured alone and together by evals.structure_sweep. STRUCTURE_MODIFICATIONS on: the
    # square-foot model adds its facing page's modifications and alternatives for the baths,
    # heating and cooling the appraisal reports (RSMeans' step 2: "Add or subtract the
    # modifications, adjustments, and alternatives"); off: the base model as priced before.
    structure_modifications: Literal["on", "off"] = "on"
    # STRUCTURE_SPECIALTIES_RESIDUAL building: the model's Specialties less the itemized
    # cabinets, counters, sinks and water heaters is written as a building row and counted
    # in the RCN (ATG ch. 3 C.4(1)-(2)); report: reported only (the behaviour before).
    structure_specialties_residual: Literal["building", "report"] = "building"
    # STRUCTURE_OVERHEAD_ALLOCATION pro_rata: a row inside the square-foot model carries the
    # model's general contractor's overhead and profit pro rata (item 10 over components
    # 1-9; ATG ch. 4 C.11(2)), so the concealed residuals no longer absorb it; none: no
    # markup (the behaviour before). Rows outside the model never take it (C.11(3)).
    structure_overhead_allocation: Literal["pro_rata", "none"] = "pro_rata"
    # COST_BASIS installed: every row at the cost line's "Total Incl O&P" (the installing
    # contractor's overhead and profit, the basis of the square-foot components); a row
    # without that column by RSMeans' conversion (material +10 %, labor +72 %, equipment
    # +10 %); bare: material + labor + equipment (the behaviour before 2026-10-31).
    cost_basis: Literal["installed", "bare"] = "installed"
    # COST_MATERIALS (EVAL_REPORT 117): what pricing does with a component's material where
    # the cost table lists the materials its rows are for (basis.domain.cost_table).
    # strict: the row that lists the material prices it; a material that was not identified
    # takes the label's row, flagged cost:MATERIAL_ASSUMED; an identified material the table
    # has no row for is left unpriced (cost:MATERIAL_ROW_MISSING, a blocker), because another
    # material's price is a substitute value. flag: as strict, but that last case is priced on
    # the label's row and flagged cost:MATERIAL_MISMATCH. label: the label's row prices every
    # material (the behaviour before section 117). Section 117 measured the three on seven
    # recorded exports: strict withholds 1 to 4 rows a study (0.3 to 0.7 % of the itemized
    # dollars) that flag would price on another material's line, and both bring the class
    # shares closer to the engineer's report than label on six of the seven.
    cost_materials: Literal["strict", "flag", "label"] = "strict"

    # Object localization (basis.vision.localize): SAM 3 on Replicate, for trials only
    # (production self-hosts it; VISION_DETECTION_RESEARCH.md section 4). The community
    # model is addressed by version id: it is not served at /v1/models/<owner>/<name>.
    replicate_api_token: SecretStr | None = None
    sam3_replicate_version: str = "1bf97763d5dfd3a1584adca913a8ef4b43c684fca97e04e39e4c50a3a5e09650"  # pragma: allowlist secret  # noqa: E501
    # Concurrent SAM 3 predictions, per worker process (the localizer's semaphore) and per
    # study (the workflow's localization slots). EVAL_REPORT section 30, 52 photos at once on
    # Replicate: 3, 6 and 12 all take 55 to 63 s (the account's create rate limit is the
    # bound), 3 with the fewest 429s; 1 takes 76 s.
    localizer_concurrency: int = Field(default=3, ge=1, le=32)
    # A self-hosted SAM 3 Cog server instead of Replicate (SAM3_HOSTING.md): its base URL,
    # and its credentials: a static bearer token, or a Google ID token minted from the
    # worker's service account (Cloud Run with authentication). Billed per instance second
    # (Cloud Run us-east4: one L4, 4 vCPU, 16 GiB, no zonal redundancy).
    localizer_url: str | None = None
    localizer_token: SecretStr | None = None
    localizer_google_auth: bool = False
    localizer_usd_per_second: float = Field(default=0.0002907, gt=0)
    # AI-drafted site-item outlines on a top-down view (basis.vision.site_items, EVAL_REPORT
    # 106). SITE_DRAFTS off (the default): nothing is drafted; on: draft_if_enabled outlines
    # each prompted item (an engineer's box or click, or a vision model's box) with SAM 3 and
    # returns lon/lat drafts with drawn_by model:sam3@site-v1 and verified false. Nothing in
    # the pipeline calls it yet (AI_MEASUREMENT_PLAN section 7 step 6), so on changes no study.
    # SITE_DRAFT_MAX_PIXEL_M: the coarsest view drafted on (0.16 m, the registry's sharp class;
    # 106.3 measured 7.8 and 8.4 cm usable and the 0.6 m federal view not: E.SITE_VIEW_TOO_COARSE).
    # SITE_DRAFT_CAPTURE_SCALE: a factor on a property capture's recorded pixel size. 106.2
    # measured Google's straight-down ground pixel 1.018 times the recorded one (SD 0.025, 8
    # parcels; EVAL 103 suspected 1.027); 1.0, the default, leaves it as recorded, because on
    # those parcels the correction moved the drafts' bias (-8.6 to -4.7 %) but not their error.
    # The measure tool's "Draft it" (POST .../property/site-drafts, EVAL_REPORT 111) runs this
    # on the engineer's box while SITE_DRAFTS=on (409 site-drafts-off otherwise).
    # SITE_DRAFTS_PER_MIN (6): drafts one person may ask for in a minute, each a paid SAM 3
    # call (about $0.001 to $0.01 a view: 106.6 and 111), besides the mutation limit.
    # SITE_DRAFT_TIMEOUT_S (30): the call's bound, OBJECT_PROMPT_TIMEOUT_S's default (the
    # same SAM 3 box prompt from a route, EVAL_REPORT 40); a call that does not answer in time
    # is refused with E.SITE_SEGMENTER_FAILED and the engineer traces by hand.
    # SITE_DRAFT_RESERVE_USD (0.05): what the study's budget must have left (STUDY_BUDGET_USD
    # less the recorded spend) before a call is made; 409 budget-exhausted below it. Fifty
    # times 111's single draft, so one draft never takes a study over its budget.
    site_drafts: Literal["off", "on"] = "off"
    site_draft_max_pixel_m: float = Field(default=0.16, gt=0, le=5)
    site_draft_capture_scale: float = Field(default=1.0, gt=0.8, lt=1.2)
    site_drafts_per_min: int = Field(default=6, ge=1, le=120)
    site_draft_timeout_s: float = Field(default=30.0, gt=0, le=120)
    site_draft_reserve_usd: float = Field(default=0.05, gt=0, le=5)
    # The rooms review opens once the photos are analyzed and the room step is done, with
    # SAM 3 still localizing in the background (EVAL_REPORT 30); true waits for it first.
    rooms_gate_waits_for_localization: bool = False
    # An engineer's box at the rooms review that matches no stored instance is sent to the
    # same localizer from the API (POST .../objects) while the engineer waits: the call is
    # bounded by this many seconds, after which the box is stored without an outline.
    object_prompt_timeout_s: float = Field(default=30.0, gt=0, le=120)

    # Internal system health (GET /v1/ops/health, docs/api/OPS_HEALTH.md). OPS_OPERATOR_UIDS:
    # the Firebase uids of the platform operators allowed to read it, comma-separated; empty
    # (the default) refuses everyone. A firm role never grants it. The worker and the relay
    # write a heartbeat row every OPS_HEARTBEAT_SECONDS; the worker asks each configured
    # provider's free metadata endpoint (a model or account lookup, never inference) every
    # OPS_PROVIDER_PROBE_SECONDS (0: never). OPS_PROBE_LOCALIZER asks a self-hosted SAM 3
    # server's /health-check too: off by default, because on Cloud Run the request starts a
    # GPU instance billed per second.
    ops_operator_uids: Annotated[tuple[str, ...], NoDecode] = ()
    ops_heartbeat_seconds: float = Field(default=15.0, ge=1, le=300)
    ops_provider_probe_seconds: float = Field(default=60.0, ge=0, le=3600)
    ops_probe_localizer: bool = False
    # Evaluation run records (GET /v1/ops/eval-runs, docs/api/EVAL_RUNS.md, EVAL_REPORT 74):
    # BASIS_EVAL_DATA_DIR, the private evaluation data directory the harness writes its run
    # directories under (the same variable `evals.*` reads). Unset, the default on every
    # deployed host, the routes answer 404 `eval-data-unavailable`; nothing is listed as if
    # there were no runs. Never a directory inside the repository.
    eval_data_dir: Path | None = Field(
        default=None, validation_alias=AliasChoices("eval_data_dir", "BASIS_EVAL_DATA_DIR")
    )

    # Operator alerts (basis.notify, docs/api/RETENTION_AND_ALERTS.md). ALERT_EMAIL_TO: the one
    # address the relay emails when a study fails or a service's heartbeat goes stale; unset,
    # the rendered alert goes to the relay's log at WARNING (E.ALERT_NO_RECIPIENT). The relay
    # checks the heartbeats every ALERT_CHECK_SECONDS and calls a service stale once its
    # newest heartbeat is older than ALERT_HEARTBEAT_STALE_SECONDS (5 min: well above the
    # 45 s GET /v1/ops/health uses to call it "down", so a deploy's restart does not page).
    alert_email_to: str | None = None
    alert_heartbeat_stale_seconds: float = Field(default=300.0, ge=60, le=86400)
    alert_check_seconds: float = Field(default=60.0, ge=5, le=3600)

    # Browser error capture (POST /v1/client-errors, docs/api/CLIENT_ERRORS.md). The records
    # are operational data about the application (not client files), kept
    # CLIENT_ERRORS_RETENTION_DAYS (180: long enough to diagnose a bug a firm reports a
    # quarter late) and deleted by `python -m basis.retention purge-client-errors`
    # (EVAL_REPORT section 65).
    client_errors_retention_days: int = Field(default=180, ge=1, le=3650)

    # Demo requests from the public site's "Book a demo" form (POST /v1/demo-requests,
    # docs/api/DEMO_REQUESTS.md, EVAL_REPORT section 95).
    # DEMO_REQUEST_NOTIFY_EMAIL: the one address the relay emails each new request to
    # (user@domain, no name part); unset (the default: no address is written into the code),
    # requests are stored and listed at GET /v1/ops/demo-requests but nobody is emailed
    # (E.DEMO_REQUEST_NO_RECIPIENT on the relay).
    # DEMO_REQUEST_ALLOWED_ORIGINS: the site's browser origins allowed to post the form (CORS
    # on that one route), comma-separated, with the CORS_ALLOWED_ORIGINS rules; the
    # CORS_ALLOWED_ORIGINS are allowed there too. Unset: the local static server
    # (LOCAL_SITE_ORIGINS, http://127.0.0.1:8752 and http://localhost:8752) in dev and test,
    # nothing in staging and prod, where it must name the site's https origin (empty is unset).
    # DEMO_REQUESTS_PER_HOUR: requests per client address per hour (10: a person sends one or
    # two; an office behind one address a few). Behind a proxy that hides the client address
    # (uvicorn without --proxy-headers) every visitor shares one budget: raise it, or run
    # with --proxy-headers. DEMO_REQUESTS_RETENTION_DAYS: requests are a visitor's contact
    # details, deleted by `python -m basis.retention purge-demo-requests` after this many
    # days (365: a sales cycle and a returning firm, no longer).
    demo_request_notify_email: str | None = None
    demo_request_allowed_origins: Annotated[tuple[str, ...] | None, NoDecode] = None
    demo_requests_per_hour: int = Field(default=10, ge=1, le=10_000)
    demo_requests_retention_days: int = Field(default=365, ge=1, le=3650)

    # Engineer overrides (docs/api/OVERRIDES.md, EVAL_REPORT section 90), both reported by
    # GET /v1/capabilities so the app offers only what the API accepts. OBJECT_EXCLUSION:
    # an engineer may mark a photo's detected object Not counted (PATCH .../objects/{id})
    # at the components review; false answers that route 409 object-exclusion-off.
    # UNIT_COST_OVERRIDE: `asset` and `component` corrections may carry `unit_cost` and
    # `unit_cost_source` (the engineer's unit price, which replaces the cost table's on the
    # next revision with the table's price kept in the cost trail); false refuses them at
    # the decision route (422), the behaviour before section 90. Section 90 turned both on:
    # each keeps the model's or the table's value beside the engineer's, with who, when and
    # why. Turn UNIT_COST_OVERRIDE on only once every worker runs section 90's release (an
    # older worker refuses the rejection's corrections; docs/api/OVERRIDES.md section 7).
    # Overrides already recorded keep pricing when it is turned off: they are the
    # engineer's decisions, not this setting's.
    object_exclusion: bool = True
    unit_cost_override: bool = True
    # The engineer's traced measurement (docs/api/OVERRIDES.md section 4, EVAL_REPORT 97;
    # basis.domain.traced). TRACED_MEASUREMENT: an `asset` correction may carry
    # `measurement`, a shape traced on an image whose quantity the server computes and keeps
    # with the shape, the image, its date and pixel size, the scale and an expected error
    # (reported by GET /v1/capabilities as `traced_measurement`); false refuses it at the
    # decision and draft routes (422), the behaviour before section 97. Deploy the worker
    # first, as for UNIT_COST_OVERRIDE: an older worker refuses `measurement` as an unknown
    # field. MEASURE_IMAGE_AFTER_SERVICE_DAYS: a traced image captured more than this many
    # days after the intake's placed-in-service date is flagged `measure:IMAGE_AFTER_SERVICE`
    # (365: a year of grace for a purchase closed before the image's flight; not measured,
    # the maintainer's call). MEASURE_ERROR_FLAG_PCT: a traced quantity whose expected error
    # is above this percentage is flagged `measure:COARSE` (10: the worst case the
    # independent studies of REMOTE_INSPECTION_AND_MEASUREMENT.md section 5 report for
    # today's hand method, Google Earth, on a driveway-sized area). Both are review flags,
    # never refusals, and neither changes a quantity.
    # MEASURE_RAISED_PLANE (false; EVAL_REPORT 129.4): a lon/lat `measurement` traced on a
    # property capture's straight-down view may carry `raised` (the height of the traced
    # thing above the ground and the camera's height above it): a roof edge `h` above the
    # ground seen from `D` reads long by D / (D - h) on the ground scale, so its lengths are
    # multiplied by (D - h) / D and its areas by the square (section 128.1: one roof edge
    # +5.2 % and +1.1 % as traced, -0.2 % and +0.5 % corrected; one house). Reported by
    # GET /v1/capabilities as `raised_measure`; false refuses such a body (422).
    traced_measurement: bool = True
    measure_raised_plane: bool = False
    measure_image_after_service_days: int = Field(default=365, ge=0, le=36_500)
    measure_error_flag_pct: float = Field(default=10.0, gt=0, le=1000)
    # AI-drafted measurements in the priced path (EVAL_REPORT 110; basis.domain.measure_drafts),
    # each priced at once as a draft (`takeoff.inputs.draft`, review reason
    # `measure:DRAFT_UNVERIFIED`) that the engineer verifies in the measure tool.
    # MEASURE_DRAFTS_EXTERIOR (unset since EVAL_REPORT 162, false until then): the roof, siding
    # and gutter rows from the building shell a gather stored (GEO_SHELL) around the confirmed
    # pin instead of the GLA rectangle; where no shell can be drafted from, the row keeps
    # today's formula and says why. Unset: for every study that has asked for a public records
    # gather (a `geo_gathers` row in any state), and for no other, so a study nobody gathered
    # for is priced exactly as before and a deployment without gathers (PUBLIC_GEO off) changes
    # nothing. The study's own record decides, not a second setting, because the worker prices
    # the rows and the API starts the gathers: two settings on two processes could disagree
    # without a sign. true: every study, so one never gathered for says so on its three rows.
    # false: none (`draft_inputs.exterior_on`). Walls x
    # main eave less today's 15 % openings, the roof outline x its planes' slope, the eave edges
    # (section 105: wall face 32.5 -> 6.4 % mean absolute error, gutter 49 -> 6 %; the footprint
    # stays the appraisal's). MEASURE_DRAFTS_INTERIOR (true since
    # EVAL_REPORT 194; false until then): one vision call per kitchen,
    # bedroom, bathroom or living room with photos (`measure_rooms`, patch measure-drafts-v1)
    # sizes its floor, wall, trim, countertop and cabinet rows (section 107: wall area 25 -> 12 %,
    # countertop 313 -> 21 %, cabinet run 270 -> 29 %, $0.009 a room); set it on the API, which
    # starts the workflow, and on the worker. MEASURE_INTERIOR_MODEL (claude-sonnet-5-5),
    # MEASURE_INTERIOR_REASONING_EFFORT (low) and MEASURE_INTERIOR_MAX_TOKENS (1200): section
    # 107's chosen setup (the cheapest within one call's noise of the best on every room
    # quantity but the ceiling), with the prompt measure_interior_reference/v1.
    # MEASURE_DRAFT_VERIFY_USD (250): an unverified draft whose exposure, its measured expected
    # error times its priced total, is above this many dollars holds the report (`blockers`
    # `measure:draft_unverified`) until the engineer verifies or edits it. Section 110.4 chose
    # it on the two replayed client exports: it holds 8 of 20 and 6 of 13 drafts, which carry
    # 85 and 86 % of the drafts' exposure (the smallest round threshold holding at least 80 % of
    # it with at most half the drafts; one property: the maintainer's to confirm).
    # MEASURE_DRAFTS_CARRY (true; EVAL_REPORT 116): a room is drafted once per study. A reopen
    # or a restart is a new execution, and measure_rooms once asked the model about every room
    # again: the same photos came back with other numbers (live run 8: 5 of 28 unverified
    # drafts changed after a reopen, one by 29 %). A room of the same type with the same photos,
    # at today's MEASURE_INTERIOR_MODEL and prompt version, takes the latest earlier draft with
    # no call. false: every execution asks again, as before.
    # MEASURE_DRAFTS_CUT_ROOF (refuse; EVAL_REPORT 131.2): what a shell whose roof comes within 1 m
    # of the edge of the area read drafts. Its walls were never drafted; its roof and gutter rows
    # were, from a roof the area may have cut or that runs into its neighbours'. refuse: they are
    # not, and the rows keep today's formula with the reason (`draft_not_used`). On section 130's
    # 199 houses 9 shells are at the edge and all 9 drafts are wrong by the picture (4 buildings
    # larger than the area, 4 roofs joined to their neighbours', 1 tree): refuse takes the drafts a
    # reader called wrong from 22 to 13 and changes no draft the reader called right. Turned on
    # 2026-12-15; draft is the behaviour before it.
    # MEASURE_DRAFTS_SIZE_CHECK (refuse; EVAL_REPORT 133): compare the drafted roof's plan area
    # with the building footprint on record at the pin, stored by the gather (GEO_STRUCTURE).
    # Under half or over twice it, no roof, siding or gutter row is drafted from the shell
    # and each says why (`draft_not_used`); inside the range each drafted row carries the
    # comparison (`size_check`), and with no footprint on record the drafts stand and say
    # they were not checked. The footprint's own area is off by 13 % on average and 44 % at
    # worst (130.3), so the range is not its error. On section 130's 199 houses, through the
    # product's reader and this code: drafts a reader called wrong 13 to 2, drafts read as
    # following the roof 135 to 134, unsettled 12 to 7, houses drafted 160 to 143. off: no
    # comparison, the drafts as before.
    # MEASURE_DRAFTS_WALL_HEIGHT (reread; EVAL_REPORT 135): which wall height the siding is
    # drafted on. One read of the main eave hangs on a handful of points on about one house in
    # ten (leaving out 1 % of the points moved it over 10 % on 15 of 145 drafted houses, over
    # 20 % on 7). reread: the median of the gather's re-reads of it (GEO_SHELL_HEIGHT_READS),
    # written on the row (`wall_height`); where fewer than 85 % of the re-reads are within 10 %
    # of their median no siding is drafted and the row keeps today's formula with the reason
    # (`draft_not_used`). On the same test 7 of the 145 houses lose the siding draft and of the
    # 138 kept 1 moves over 10 % and none over 20 %; on the six measured houses the mean error
    # of the wall height goes from 2.3 to 2.0 %. A shell stored without re-reads drafts on its
    # one read and says so. eave: the one read, as before.
    # MEASURE_DRAFTS_STORIES_CHECK (off; EVAL_REPORT 207): compare the wall height a siding row
    # is drafted on with the storeys the appraisal prints (improvements.stories), the second
    # source for that height. The lidar reads a wall height as one storey under 5 m and two
    # under 8 m (the shell's own stories_estimate). flag: where that is fewer whole storeys
    # than the appraisal's, the siding row is drafted and priced as before and carries the
    # review reason measure:DRAFT_UNDER_STORIES; every drafted siding row carries the
    # comparison (inputs.stories_check), or that the appraisal gives no storeys. Measured
    # against a county's own dwelling records: of 27 houses on record as two storeys, 5 are
    # drafted on a one-storey wall height (3.3 to 4.0 m) and marked; the roof planes mark 4 of
    # those 5 too (GEO_SHELL_UPPER_ROOF: their roofs start at 6.0 to 7.0 m), and the fifth may
    # have its upper storey in the roof. None of the 22 read at 5.3 m or more is marked, nor
    # any of the 4 two-storey houses whose wall height agrees with a drawing. Any line from
    # 4.1 to 5.25 m marks the same five. The study house that showed the case (two storeys in
    # the appraisal, read at 3.03 m) is marked. A one-storey house is never marked; a split
    # level has no storey count to compare. off: no comparison, every row as before.
    # MEASURE_DRAFTS_SHAPE_CHECK (flag since EVAL_REPORT 194; EVAL_REPORT 173): compare the
    # drafted roof's outline with the building footprint on record at the pin in shape and
    # place, beyond the size check's area. The footprint is moved onto the roof by up to 4 m
    # (it is drawn from imagery and sits off the building), and under 0.6 of the area the two
    # cover together shared, the roof disagrees. flag: the roof, siding and gutter rows are
    # drafted and priced as before and each
    # is marked for the engineer (`measure:DRAFT_SHAPE_DIFFERS`, the reason on `shape_check`).
    # refuse: none is drafted and each waits for the engineer with the reason, as a size-check
    # refusal does. With no footprint on record the drafts stand and say they were not checked.
    # On the 170 coverage roofs drafted today it marks 11 (33 rows): 3 of the 7 read wrong on
    # the pictures (roofs that are not the one at the pin), 1 read as fitting and 7 unclear; no
    # rule tried caught the strips and lobes without marking a fifth of the roofs that fit.
    # With the squared outline it marks 10 of 171 (30 rows): 2 of the 7 wrong, 2 that fit, 6
    # unclear (section 194). off: nothing compared, the rows byte for byte as before.
    # MEASURE_DRAFTS_EARTH (off; EVAL_REPORT 176): where the study has no lidar shell, draft the
    # roof, siding and gutter rows from the aerial 3D surface's heights the capture read round
    # the pin (CAPTURE_EARTH_SURFACE; basis.geo.earth_surface): the raised surface under the pin
    # traced to the roof's outline, a flat, gable or hip roof fitted to its heights for the eave
    # and the pitch. no_lidar: only where the newest gather found no lidar at the address;
    # no_shell: also where the lidar could not be read or no shell was stored. A lidar shell
    # always wins: a study that has one drafts from it exactly as before. Each row says it came
    # from the aerial surface (`drawn_by` model:earth-surface@v1) and carries the expected error
    # section 176 measured; a part the surface cannot measure waits for the engineer with the
    # reason. Needs MEASURE_DRAFTS_EXTERIOR on (or unset with a gather asked). off: as before.
    measure_drafts_earth: Literal["off", "no_lidar", "no_shell"] = "off"
    # MEASURE_DRAFTS_OVERHEAD_CHECK (off; EVAL_REPORT 175): compare the drafted roof's outline with
    # the roof outline the gather's own straight-down picture shows at the pin. When on, the
    # gather outlines the roof at the pin on its current public view with the worker's local
    # Mask2Former (its building segments, the part under the pin; no paid call; a view coarser
    # than 0.16 m a pixel is not read) and stores it beside the shell (`lidar.overhead`).
    # Where more than 20 % of the drafted roof lies where the picture shows no roof (a
    # neighbour's strip, a lobe into a tree), the roof disagrees. flag: the rows are drafted and
    # priced as before and each is marked (`measure:DRAFT_OVERHEAD_DIFFERS`, the reason on
    # `overhead_check`); refuse: none is drafted and each waits for the engineer with the
    # reason. No outline (no sharp picture, no roof at the pin in it, a gather made with the
    # setting off): the drafts stand and say they were not checked. See EVAL_REPORT 175 for what
    # it caught and missed on the coverage houses. off: no outline made, nothing compared, the
    # rows and the gather's record byte for byte as before. Off until Bryan decides.
    # MEASURE_DRAFTS_OVERHEAD_SEGMENTER (mask2former; EVAL_REPORT 188): what outlines the roof
    # at the pin when MEASURE_DRAFTS_OVERHEAD_CHECK is on. mask2former: the local model above,
    # as before. sam3: SAM 3 asked for "building" (a paid call, about $0.0004 a gather, through
    # the localizer's REPLICATE_API_TOKEN or LOCALIZER_URL, a row in the study's llm_calls
    # with its cost and seconds, charged to STUDY_BUDGET_USD): the instance at the pin, so a
    # neighbour's touching roof stays out of it; it reads the federal 0.6 m picture too, and
    # flags a draft more than 30 % of which lies outside it (the line section 188 chose on its
    # development houses). A call that fails or the budget refuses is no outline with the
    # reason: the drafts stand unchecked and say why. Section 188: on the held-out houses it
    # caught no strip house at 30 % (h171 lies 26 % outside), so it stays mask2former.
    measure_drafts_overhead_segmenter: Literal["mask2former", "sam3"] = "mask2former"
    measure_drafts_exterior: bool | None = None
    measure_drafts_cut_roof: Literal["draft", "refuse"] = "refuse"
    measure_drafts_size_check: Literal["off", "refuse"] = "refuse"
    measure_drafts_wall_height: Literal["eave", "reread"] = "reread"
    measure_drafts_shape_check: Literal["off", "flag", "refuse"] = "flag"
    measure_drafts_overhead_check: Literal["off", "flag", "refuse"] = "off"
    measure_drafts_stories_check: Literal["off", "flag"] = "off"
    measure_drafts_interior: bool = True
    measure_drafts_carry: bool = True
    measure_interior_model: str = "claude-sonnet-5-5"
    measure_interior_reasoning_effort: Effort = "low"
    measure_interior_max_tokens: int = Field(default=1200, ge=256, le=8000)
    measure_draft_verify_usd: float = Field(default=250.0, ge=0, le=1_000_000)
    # MEASURE_FORMULA_FALLBACK (false; EVAL_REPORT 169, Bryan 2026-12-16): what the roof,
    # siding, gutter and landscaping rows get when no measurement exists (no lidar draft: no
    # lidar at the address, no gather, or the draft refused; nothing measures the lawn).
    # false: nothing. The row is written unpriced and waits for the engineer (`input:roof_area`,
    # `input:siding_area`, `input:gutter_length`, `input:landscaping_area`, one row per
    # quantity, the others of the label measured with it), the result's `blockers` name it and
    # the report is withheld until the engineer traces or types it at the assets review; each
    # of these rows says where its quantity came from (`measure_source`, `measure_source_text`).
    # The formulas from the appraisal's living area and stories measured 17 to 32 % low on the
    # wall height (section 145.5), 32.5 % on the wall face and 49 % on the gutters (105, 151.1).
    # true: the formulas fill the gap and price the row, as before (kept for comparison). A row
    # a measurement exists for (a lidar draft, the engineer's) is the same either way.
    measure_formula_fallback: bool = False
    # CORRECTIONS_STAND (EVAL_REPORT 114): an engineer's asset correction (a class, a typed or
    # traced quantity, a verified draft) applies to every later revision of the row until the
    # engineer changes or resets it. Off: it applies to the one revision its rejection builds,
    # as before the setting (a second rejection then forgets the first's corrections).
    corrections_stand: bool = True
    # ROW_ORDER (stable; EVAL_REPORT 118): the order a revision's rows are built and listed in.
    # Every revision copies its rooms and components under new ids, and a tie in a sort was
    # broken by the id: two signed revisions of live run 8 with the same content differed in
    # 19 rows (which row carried a quantity measured once, which of two equal rows got the
    # allocation's last cent, the order of equal lines). stable: a tie is broken by the
    # photographs the row was seen in, what it says and the root of its carried_from chain,
    # the id last; each row process_assets builds records that root (takeoffs.inputs.lineage)
    # and every reader orders by it. The carry of a shared quantity goes first to a row the
    # engineer decided something about (a quantity, a class, a unit price, an age, a removal),
    # then to the row that carried in the revision before, then by that order. A revision
    # built before the setting has no such record and is read in its old order (a copy of it
    # made by a reopen at the assets review in the order of the assets it copies), so nothing
    # exported or signed moves. id: the order before the setting, and nothing recorded.
    row_order: Literal["stable", "id"] = "stable"
    # SITE_ITEMS (EVAL_REPORT 119, basis.domain.site_items): what Basis does with a site label
    # that several photo groups show. ``suggest`` (the default): nothing is folded; a second
    # driveway, parking lot, sidewalk, fence, patio, pad, deck, porch or retaining wall row is
    # flagged as probably the same item as the first, and the engineer merges (same_item_as) or
    # declines (own_item). A study's rows and dollars are what they were before the setting.
    # ``once``: a driveway, parking lot, sidewalk or fence is one item per property (one row
    # carries the measurement, picked as ROW_ORDER picks the row of a shared quantity; the
    # others are written at quantity 0, each fold flagged on both rows); the other five labels
    # are suggested. ``per_group``: every row alone, no flag.
    # On seven runs of the client property ``once`` leaves 21 driveway, fence and sidewalk
    # rows where the others leave 69, with no row folded onto another line of the engineer's
    # schedule, and 14 of its 48 folds merge two different things by a physical reading of the
    # photographs (119.3). ``once`` writes those at $0.00 with nothing waiting, and the app
    # has no screen yet that shows a folded row or splits one, so the default is ``suggest``
    # until it has (119.8; web/FRONTEND_BACKLOG.md 29). A row holding anything an engineer set
    # is never folded or suggested; the engineer's own same_item_as and own_item are applied
    # whatever the setting.
    site_items: Literal["per_group", "suggest", "once"] = "suggest"
    # COUNTED_ITEMS (EVAL_REPORT 123, basis.domain.counted_items): what Basis does with a
    # window, an exterior door or a garage door seen from both sides of the wall, and with
    # outside equipment seen in two outside groups. ``once`` (the default): an opening with a
    # row inside and a row outside is one item per property, counted on the side whose rows
    # count more (outside on a tie). One row carries that count (the row that carried in the
    # revision before, else the largest of the counted side that no engineer decided
    # anything about); every other row nobody decided is written at quantity 0 naming it,
    # each fold flagged on both rows. A row the engineer decided anything about (a quantity,
    # a class, a unit price, an age, a removal, its material) stands apart on its own count
    # and the carrying row holds the rest, said in its formula and flagged. Equipment is only
    # suggested. ``suggest``: nothing is folded; the uncounted side's rows are suggested.
    # ``per_group``: every row priced on its own count, as before the setting.
    # On seven runs of the client property the seven labels measured were priced 3.0 to 8.4 %
    # of the study's cost total beyond the property's count under ``per_group``, 1.0 to 3.2 %
    # under ``once`` and 0.2 to 1.6 % under ``suggest`` if every suggestion were confirmed
    # (123.3); which default is Bryan's (123.8). Folding equipment by itself merged two
    # different items in 8 of 22 cases, so it is not offered.
    counted_items: Literal["per_group", "suggest", "once"] = "once"
    # COUNTED_SIDES (EVAL_REPORT 191, basis.domain.opening_sides): with COUNTED_ITEMS=once, how
    # a window, exterior door or garage door is counted from outside. ``off`` (the default):
    # the outside groups' counts added, as section 123 counts them. ``max``: by side of the
    # building, the largest count of any one photo of each side (a photo's own count, its
    # per-photo rows; the side its group's name says, basis.geo.photo_walls.view_of), the sides
    # added; outside rows alone are one opening too. A photo in a group named for no side (a
    # meter, a parking lot) adds nothing and is named on the row (site:COUNT_UNTIED_VIEWS),
    # and a side no photo shows is named, never filled (measure:SIDE_NOT_PHOTOGRAPHED). The
    # rule stands aside (the groups added, as before, the reason recorded) where no group is
    # named for a side, names mix front/left and compass words, a group named for no side
    # shows more than the sides together, the sides' photos show none where the groups count
    # some, or an engineer decided anything about an outside row of the label. On the client
    # study's eleven stored readings, windows were exact for the property in 9 of 11 (the
    # groups added: 0 of 7 recorded runs, 6 over on average); on the HABS walls, 43 of 56
    # sides exact and 21 of 21 photographed twice or more (191.3). Off by default: one client
    # house and one HABS house with a side photographed twice; Bryan's to turn on (191.8).
    counted_sides: Literal["off", "max"] = "off"
    # COUNTED_SIDES_TIE (EVAL_REPORT 192, basis.vision.view_tie): with COUNTED_SIDES=max, what
    # is done with an outside photo whose group is named for no side (a parking lot, a meter)
    # and shows an opening. ``off`` (the default): nothing; its count is not added and the row
    # says so (site:COUNT_UNTIED_VIEWS). ``image_match``: it is matched against the photos of
    # the groups named for a side by local features (RootSIFT, mutual ratio-test matches, the
    # inliers of one homography by MAGSAC++, counted when they cover 2 % of the photo) and tied
    # to a side when that side's photos reach 14 inliers and no other side's do; for each label
    # it shows it then counts toward that side's largest count, recorded tied_by image_match
    # with its score and the photo it matched, and the row says so (site:COUNT_VIEW_TIED).
    # Two sides at the threshold (a corner view) or none: not tied, flagged as before. On 13
    # development photos (two HABS houses) and the client study's 13 outside photos held out:
    # no wrong tie inside a house or in 39 trials across houses; the client's parking-lot
    # photo tied to the left side (18 inliers), every other photo refused (192.4). Off by
    # default: two houses chose the threshold, its safe range is narrow (13 to 15), and
    # learned features were not compared (no weights on the machine); Bryan's to turn on.
    counted_sides_tie: Literal["off", "image_match"] = "off"

    # Property pictures (docs/review_2026-10-15/PROPERTY_CAPTURE.md, docs/api/PROPERTY_CAPTURE.md,
    # EVAL_REPORT section 98): a separate worker (`python -m basis.capture`) opens the property in
    # a headless browser and stores dated views of it. PROPERTY_CAPTURE: the API accepts
    # captures (true since EVAL_REPORT 194; false: 409 capture-off, and GET /v1/capabilities
    # says false). A deployment that does not run that worker sets it false, or a capture
    # waits for a worker that never comes.
    # CAPTURE_TASK_QUEUE: the capture workflow's own task queue, so a study worker never runs
    # it. Gentleness (section 98; not measured against the site, chosen to stay far below a
    # person's own use): one capture at a time across every worker (a lease in Postgres),
    # CAPTURE_SPACING_MIN_S..MAX_S seconds at random between two navigations (8..20),
    # CAPTURE_LOADS_PER_HOUR (6) and CAPTURE_LOADS_PER_DAY (30) page loads, and
    # CAPTURE_MOVES_PER_HOUR (120) camera moves (a move changes the page's address without a
    # load). A block signal opens the breaker for CAPTURE_BREAKER_MINUTES (60), doubled for
    # each consecutive trip up to CAPTURE_BREAKER_MAX_HOURS (24); a capture waits for the
    # breaker or the caps at most CAPTURE_MAX_WAIT_HOURS (48) before it gives up.
    # CAPTURE_PAGE_TIMEOUT_S (60) bounds one load; CAPTURE_SETTLE_S (12) is the wait for the
    # imagery to stream after a load or a move (section 98: 100 % streamed after 12 to 15 s).
    # CAPTURE_PROFILE_DIR: the browser's persistent profile (unset: a fresh one per process).
    # CAPTURE_CHROMIUM_ARGS: comma-separated Chromium flags (unset: Metal ANGLE on macOS, the
    # default elsewhere). CAPTURE_RECENT_HOURS (12): a study captured this recently is not
    # captured again unless the pin moved. CAPTURE_SOURCE_TEXT: the provenance line stored
    # with every view and shown to the engineer; it must not name the imagery provider
    # (AGENTS.md), and what it says is Bryan's decision (PROPERTY_CAPTURE.md section 6).
    # CAPTURE_STREET_SOURCE_TEXT: the same line for a street-level view, which is not aerial
    # imagery (the live walkthrough of 2026-11-24 found the street picture labelled "Aerial").
    # EVAL_REPORT section 99 (history, imagery dates, leaf-off, street level, clean views):
    # CAPTURE_HISTORY (true): after today's views, walk the straight-down view's dated
    # history with the viewer's "Older images" arrow (one camera move a date, no page load)
    # and keep the newest date, every date within CAPTURE_HISTORY_WINDOW_DAYS (730: the
    # property's dates came 0.3 to 4 years apart, median 2.2, so two years either side of
    # the placed-in-service date catches about one date each side) of the study's
    # placed-in-service date (else the appraisal's effective date), and the leaf-off dates,
    # up to CAPTURE_HISTORY_MAX_VIEWS (6: the probe property's plan kept 3 to 5 dates for
    # every placed-in-service year tried, and a view is about 1.5 MB); CAPTURE_HISTORY_MAX_STEPS
    # (40) bounds the walk (the probe property has 13 dates). CAPTURE_STREET_VIEW (false):
    # try one street-level picture of the front (one more page load); section 99 found the
    # service refuses a headless browser (lookup 500, tiles 403) and 99.1 that it renders in
    # a headed one, so it needs CAPTURE_HEADLESS=false. CAPTURE_STREET_LOOKUP (false; EVAL_REPORT
    # 145.7): keep the answer to the page's own lookup of that panorama (its position, elevation,
    # date and depth map, about 365 KB; no request of ours) beside the picture as
    # `street-front.lookup.json`. Section 145.5 found a height read on the picture within 2 to 5 %
    # of the drawings with the depth map's camera height, and 7 to 16 % off with a fixed one; off
    # until a measurement uses it. EVAL_REPORT 183: with it on, the lookup's own record of where
    # the camera stood (within 6 mm of the page address's on all 18 panoramas of section 145)
    # and the year and month the panorama was taken go on the street view (`imagery_date`
    # "YYYY-MM"), so the side facing the street (GEO_PHOTO_WALLS, section 180) carries its
    # month. CAPTURE_HEADLESS (true): run the browser without a window; false opens a real
    # window (on a server, under the virtual display the capture image starts with
    # `xvfb-run`; 99.1).
    # CAPTURE_CLEAN_VIEWS (true): render the viewport CAPTURE_FRAME_MARGIN_PX (170)
    # taller above and below and store the band between, free of the viewer's interface,
    # with every range lengthened so the stored view keeps section 98's ground pixel size
    # (false: section 98's uncropped 1440 x 900 views). CAPTURE_TESSERACT: the text reader
    # that reads the imagery date off the status bar (unset: `tesseract` on the path; none:
    # the date stays null with the reason). CAPTURE_VIEWER_ORIGIN: where the viewer is
    # (the real one by default; the block tests point it at a local server).
    # CAPTURE_TERRAIN_ALTITUDE (true, turned on 2026-12-15; EVAL_REPORT 129.3): after the search,
    # read the terrain's height under the pin with the viewer's own measure tool and look at that
    # height instead of the altitude the search left in the address. Section 128.1: the search's
    # altitude sat a median 3.66 m above the viewer's terrain (0.05 to 12.03 m, 16 captures), so the
    # recorded pixel size read ground lengths a median 2.2 % short; with the target on the terrain
    # the pixel arithmetic and the viewer's ruler agree to +0.06 % (SD 0.24 %). Two more camera
    # moves a capture (the straight-down view and the tool, 5 s), no page load; read live, headless,
    # on one house (section 129.3). A reading that is absent or cannot be the ground there leaves a
    # note (`E.CAPTURE_TERRAIN_UNREAD`) and the capture goes on with the search's altitude.
    # CAPTURE_PIN_CHECK (move; EVAL_REPORT 140): after the search places a pin from the typed
    # address, ask which building that address names near the point (the national address
    # points, then the building footprints' recorded addresses; basis.geo.pin_check) and store
    # the answer on the pin. move: a check that tied the address to a building the point is not
    # on puts the pin on that building before the views are taken; record: store the answer
    # and leave the point; off: no check (the path before section 140). Section 140.5: from
    # street-range pins (Census) the product drafted the right house 6 times in 115 and another
    # building 24 times; from the check's points 58 and 2 (the building's own centre: 66 of
    # 124 and 1). Nothing ties a building by the pin alone: with no record the check refuses
    # and the pin stays where the search put it, unconfirmed, for the engineer to place.
    # CAPTURE_PIN_PARCEL (true since EVAL_REPORT 194; EVAL_REPORT 174): a third record for
    # the placement check. Where the two records refused for want of one
    # (GEO_PIN_NO_ADDRESS_POINT, GEO_PIN_OFF_BUILDING), the state's open parcel layer is asked
    # for the one lot within 200 m whose site address is the typed one, and the one building
    # on record standing on it ties the address
    # (basis.geo.pin_parcel). Two lots or two buildings on the lot tie nothing (no guess by
    # size). On section 140's 39 refusals (400 houses) it tied 3, each the house, and none
    # wrong; 16 were in states with no open layer carrying site addresses, 16 lots held several
    # buildings (the largest would have been another building 8 times) and 4 had no lot
    # carrying the address. 20 checks that named the house were unchanged. On this section's 30
    # typed addresses it tied none of the 7 refusals. On: it fixes few (3 of 39, all in
    # Florida) and named no wrong building. Section 177: the lot's site address also matches
    # without its street direction ("52 MARKET ST" for "52 N Market St") or as a range
    # ("351-353"), recorded as parcel.match; it tied 1 more public house in the layer probe
    # (nc1) and no more refusals (the same 3 of 41 in section 140's set).
    # CAPTURE_PIN_GEOCODER (true since EVAL_REPORT 194; EVAL_REPORT 177): a second source for
    # the placement check.
    # Where the records refused for want of one (028, 030; never where two records disagree),
    # the free US Census Geocoder is asked for the typed line (the line only, 15 s budget; a
    # failure is recorded and the capture goes on) and the same records are read again round
    # its point (basis.geo.pin_geocode). Its point never ties a building: it is interpolated
    # along a street range, the lowest match level. A match in another state or ZIP is not
    # used; two places that disagree refuse (029). On section 140's 41 refusals it tied 3,
    # each the house (two of them where the first pin was 23 and 84 km off); on the 30 typed
    # addresses 1 of 7 (h005, 3.1 km off, confirmed live); none was another building and 146
    # checks that named a building were unchanged (it is never asked there). On: 4 of 48
    # refusals fixed is small and none was wrong; the check's reads round a second point cost one
    # request to the geocoder (about 1 s) and one to three to the records.
    # CAPTURE_PIN_DWELLING (true since EVAL_REPORT 194; EVAL_REPORT 182): the dwelling among
    # several buildings on record carrying the typed address. Where the placement check
    # refused because two or more footprints near the pin carry it (028, 030; never 029, never
    # over a building a record named), the footprints recording the typed house number are
    # read once more round them
    # and the largest is named when it is at least 3.5 times the next (basis.geo.pin_dwelling);
    # buildings over 214 m apart are two places. Measured on 16 refused houses and 31 houses
    # whose address point said which building, each labelled from the overhead picture: 4 of 23
    # refused checks the tier was asked on tied (2 houses), 4 of 22 held-out houses, none
    # wrong; at 2.75 times or less a barn or shop was named (2.3 and 2.9 times the house), so
    # 3.5 keeps a fifth above the largest such barn (3.0 also named none, with 4 % to spare).
    # USA Structures' occupancy fields tell no building of a lot apart, and the building nearest
    # the typed street caught no wrong one. On: 4 more refusals fixed out of 48, none wrong; one
    # more footprint request per refusal it answers (a median 0.55 s, at most 1.25 s, live).
    property_capture: bool = True
    capture_task_queue: str = "basis-capture"
    capture_spacing_min_s: float = Field(default=8.0, ge=0, le=600)
    capture_spacing_max_s: float = Field(default=20.0, ge=0, le=600)
    capture_loads_per_hour: int = Field(default=6, ge=1, le=1000)
    capture_loads_per_day: int = Field(default=30, ge=1, le=10_000)
    capture_moves_per_hour: int = Field(default=120, ge=1, le=10_000)
    capture_breaker_minutes: float = Field(default=60.0, gt=0, le=10_080)
    capture_breaker_max_hours: float = Field(default=24.0, gt=0, le=720)
    capture_max_wait_hours: float = Field(default=48.0, gt=0, le=720)
    capture_page_timeout_s: float = Field(default=60.0, gt=0, le=600)
    capture_settle_s: float = Field(default=12.0, ge=0, le=300)
    capture_profile_dir: str | None = None
    capture_chromium_args: Annotated[tuple[str, ...] | None, NoDecode] = None
    capture_recent_hours: float = Field(default=12.0, ge=0, le=720)
    capture_source_text: str = Field(
        default="Aerial imagery viewed online; date as the imagery shows it",
        min_length=1,
        max_length=200,
    )
    capture_street_source_text: str = Field(
        default="Street-level imagery viewed online; date as the imagery shows it",
        min_length=1,
        max_length=200,
    )
    capture_history: bool = True
    capture_history_window_days: int = Field(default=730, ge=0, le=36_500)
    capture_history_max_views: int = Field(default=6, ge=0, le=60)
    capture_history_max_steps: int = Field(default=40, ge=1, le=200)
    capture_street_view: bool = False
    capture_street_lookup: bool = False
    capture_headless: bool = True
    capture_terrain_altitude: bool = True
    capture_pin_check: Literal["off", "record", "move"] = "move"
    capture_pin_parcel: bool = True
    # CAPTURE_EARTH_SURFACE (false; EVAL_REPORT 176): after the views, one more camera move
    # straight down at 120 m over the footprint on record at the pin (else the pin), and the
    # pointer moved over a 51 x 51 grid 0.6 m apart round it (grown by 3 m bands where the
    # building runs to its edge, out to 21 m) while the status bar's height of the surface
    # under the pointer is kept (basis.capture.surface): the heights on the capture
    # (property_captures.surface, migration 0047) for MEASURE_DRAFTS_EARTH. About 6.5 minutes
    # of a capture's browser; no page load, no click. Needs the text reader (CAPTURE_TESSERACT).
    # The measure tool's elevation profile was tried first and reads the terrain, not the roof
    # (29 of 30 houses). false: as before.
    capture_earth_surface: bool = False
    capture_pin_geocoder: bool = True
    capture_pin_dwelling: bool = True
    capture_clean_views: bool = True
    capture_frame_margin_px: int = Field(default=170, ge=0, le=600)
    capture_tesseract: str | None = None
    capture_viewer_origin: str = Field(
        default="https://earth.google.com", pattern=r"^https?://[^/\s]+$"
    )
    # The street-level viewer on the Property page (docs/api/PROPERTY_CAPTURE.md section
    # "Looking around", EVAL_REPORT section 126): the engineer walks the street in the official
    # street-level viewer embedded in the page, beside a linked satellite map, and saves the
    # views that matter. Nothing is downloaded or stored but the panorama's id and the
    # engineer's direction and note (the provider's terms allow caching the id; section 126).
    # STREET_VIEW_PANEL (false): offer it (`GET /v1/capabilities` says `street_view`); it also
    # needs STREET_VIEW_BROWSER_KEY, the browser key the page loads the viewer with. A browser
    # key is public by design (it is in every page that uses it): restrict it to the app's
    # origins by HTTP referrer and to the two APIs it needs (section 126 has the steps).
    # Every panorama the engineer opens is a billed load beyond the provider's free monthly
    # allowance (section 126). STREET_VIEW_MAX_SAVED (20): saved views per study.
    # STREET_VIEW_VISITOR_RULE (id_shape; EVAL_REPORT 145.3): how a visitor's photo sphere is told
    # from the service's street imagery, here (a save is 422) and in the capture worker (no
    # coverage). id_shape: an id that is not the service's 22 URL-safe base-64 characters, or one
    # that starts with a known visitor prefix (all 185 distinct panoramas of the service's own
    # that the lookups returned for 209 houses had the shape, and none of the 9 visitors' did;
    # visitor ids were 28 to 44 long, and one, CIABIhAl..., had passed the prefix list as a
    # HABS house's street picture, section 103). prefixes: the prefixes only.
    street_view_panel: bool = False
    street_view_browser_key: SecretStr | None = None
    street_view_max_saved: int = Field(default=20, ge=1, le=200)
    street_view_visitor_rule: Literal["prefixes", "id_shape"] = "id_shape"
    # Public geographic sources (docs/api/PUBLIC_GEO.md, PROPERTY_CAPTURE.md section 10,
    # EVAL_REPORT section 101): a worker of its own (`python -m basis.geo`) gathers government
    # imagery (the best current view and one per year), the state's open parcel layer and the
    # federal lidar around the pin. PUBLIC_GEO: the API takes gathers and the capture route
    # starts one beside each capture (true since EVAL_REPORT 194; false: 409 geo-off, which a
    # deployment without that worker sets). GEO_TASK_QUEUE: its own
    # task queue. GEO_EXTENT_M (160): the side of the square every public view covers on the
    # ground (it holds a lot of a few acres and its street, with room for a misplaced pin).
    # GEO_MAX_IMAGE_PX (2048): a view's pixels a side at most, so a
    # 3-inch source over 160 m is kept at 7.8 cm (2,048 px, about 1 MB as JPEG). GEO_HOST_INTERVAL_S
    # (1.0): the least time between two requests to one host; GEO_REQUEST_TIMEOUT_S (60) and
    # GEO_RETRIES (3) bound one request (section 101: the slowest source answered in 22 s).
    # GEO_HISTORY (true): fetch one view per year too. GEO_LIDAR (true) and GEO_LIDAR_MAX_NODES
    # (64; 14 in the measured gather). GEO_SHELL (true since EVAL_REPORT 162; false is the
    # gather before): also draft the building shell from the
    # same lidar (walls less an 18 in overhang, the main eave, roof planes and pitch, gutters,
    # the wall face; basis.geo.shell) and store it beside the summary, unpriced: section 105
    # measured it against today's formulas on the HABS houses (wall face 32.5 % -> 6.4 % mean
    # absolute error, eave height 19.0 % -> 2.3 %, perimeter 16.0 % -> 5.8 %). It was off until
    # the takeoff read it (MEASURE_DRAFTS_EXTERIOR). It reads the tiles a second time.
    # GEO_FACADE (false): facades measured
    # from a ground photo and the wall's known length (basis.geo.facade: single-view metrology
    # on the wall's and the openings' corners, the photo's field of view); section 109 measured
    # it on corners an engineer placed (gpt-6.1-sol placing them: within 2 points of it):
    # openings 5.2 % mean absolute error against today's flat 15 % share's 17 %, every window
    # and door counted, trim 2.6 %, eave 1.9 %; the net face (2.5 %) is no better than the 15 %
    # share on M1's eave. On (EVAL_REPORT 111): the measure tool's facade mode is offered
    # (GET /v1/capabilities facade_measure) and an asset correction may carry a measurement in
    # space "facade" (basis.domain.traced); off: such a correction is refused (422).
    # GEO_FACADE_NO_LENS (false; EVAL_REPORT 187): with GEO_FACADE, a facade measurement may carry
    # `no_lens: "v1"`: a wall photo with no lens in its file (the client's photos carry no EXIF) is
    # sized by the four corners of a known rectangle (a side the photo shows whole, or length and
    # height typed) or, with one known dimension, near square-on within a bound that holds for every
    # lens up to 50 mm (35 mm equivalent), refused past 5 % (GEO_FACADE_NO_LENS_OBLIQUE), instead of
    # by a focal length solved from its vanishing points, which a level, square-on photo does not
    # have (GEO_FACADE_NO_FOCAL). On the HABS houses, near square-on matched the file's lens on the
    # same placings (net 15.4 % against 15.2 % mean absolute error, 10 placings); four corners sized
    # 10 of the engineer's 13 placings at 1.0 % net, near square-on 3 (the other photos are turned
    # too far and refused); the client study's north side, refused before, was sized. Off by
    # default: one client side only, and its lidar eave is the porch's (section 187.7). Off: such a
    # correction is refused (422) and GET /v1/capabilities facade_no_lens is false.
    # GEO_PHOTO_WALLS (false; EVAL_REPORT 180): GET .../property/public says which side of the
    # lidar shell faces the street (`lidar.shell.street`, from where the property capture's
    # street picture was taken; 6 of 6 labelled houses right, refused at a corner or with no
    # street picture) and, per side, the outside photo groups of the study's current revision
    # whose names say that side ("Property Left Side": the viewer's left facing the front; the
    # client's 5 named side photos 5 of 5 with the front known), so a wall photo is measured
    # against its own side's width and height. Read only: no quantity, price or draft changes.
    # GEO_SITE_TOLERANCE_PCT (5): the parcel and the appraisal's site area agree within this
    # (section 101). GEO_RECENT_HOURS (12): a pin gathered this recently is not gathered again
    # unless asked.
    # GEO_LIDAR_DATUM (nad83, turned on 2026-12-15; EVAL_REPORT 129.1): nad83 places the lidar's
    # building (the summary's outline and the shell) on WGS 84 by the published NAD 83(2011) /
    # ITRF2008 difference at the pin (basis.geo.datum; about a metre in the conterminous states):
    # the tiles carry NAD 83 numbers and every picture is on WGS 84. Section 128.2: the outline's
    # overlap with 33 county roof outlines rose from 0.745 to 0.805 (+0.060, 95 % +-0.011), free. No
    # shape or quantity changes; outside the plate NAD 83(2011) covers nothing moves.
    # GEO_LIDAR_OUTLINE (squared since EVAL_REPORT 194; grid until then): grid traces the 0.5 m
    # cells. alpha (EVAL_REPORT 129.2) draws the roof outline as the alpha
    # shape of the roof's points at 1.5 point spacings (basis.geo.outline) instead of the
    # traced 0.5 m cells: with the datum difference, overlap 0.853 against the grid's 0.805
    # and area error 9 % against 21 % on the same houses (section 128.3). The shell's walls,
    # eaves and gutters follow the outline (the roof's plan and sloped area stay the cells');
    # where the alpha shape cannot be drawn the cells' outline is used. Off because of
    # section 129.2: on six measured houses the long side read better (13.7 to 9.2 % mean
    # abs) but the walls' perimeter and face worse (5.8 to 7.5 %, 6.4 to 11.9 %; neither
    # interval excludes zero): the alpha shape sits half a point spacing inside the roof's
    # edge, and on one house the main eave was read from another edge.
    # fitted (EVAL_REPORT 139) draws squared lines along the cells' boundary, each placed on
    # the outermost roof points beside it (basis.geo.outline.fitted_outline; the cells'
    # outline where no ring can be fitted). Against the grid on the same houses: overlap with
    # 33 county outlines 0.829 against 0.805 (+0.024, 95 % +-0.007; 25 houses better, 1 worse),
    # 11.8 corners against 18.4 (the county's 11.6), 96 % of them right angles against 12 %;
    # on six measured houses the long side 6.9 % mean abs against 13.7 (the one interval that
    # excludes zero), the perimeter 4.8 against 5.8 and the wall face 5.8 against 6.4; with 1 %
    # of the points left out the roof perimeter moves a median 0.32 % against 0.83 %. Off
    # because the walls' gain is inside its interval on six houses and because of section
    # 139.7: a jog of 1 to 1.5 m is drawn in one read and not in another, so 21 of 145 houses
    # move over 5 % between reads against the grid's 10 (over 10 %: 4 against 1).
    # squared (EVAL_REPORT 172) draws the roof as rectangles on cells laid along the
    # building's direction, every edge on the outermost roof points beside it moved out half
    # a point spacing (basis.geo.outline.squared_outline): straight edges, right angles only,
    # the jogs of one cell taken out; refused (the cells' outline kept) under 30 roof points,
    # in two pieces, off the building's cells by over 1 m on average, or where a wall at an
    # angle would be drawn as a staircase. The default: section 193 drafts the same 171 roofs
    # as grid, 34 county roofs' area error 13.5 against 15.3 %, 6 fewer siding rows of 199
    # houses (the wall-height check holds them) and 3 more gutter rows.
    public_geo: bool = True
    geo_task_queue: str = "basis-geo"
    geo_extent_m: float = Field(default=160.0, ge=20, le=1000)
    geo_max_image_px: int = Field(default=2048, ge=256, le=4096)
    geo_host_interval_s: float = Field(default=1.0, ge=0.2, le=60)
    geo_request_timeout_s: float = Field(default=60.0, gt=0, le=600)
    geo_retries: int = Field(default=3, ge=0, le=10)
    geo_history: bool = True
    geo_lidar: bool = True
    geo_lidar_max_nodes: int = Field(default=64, ge=1, le=1000)
    geo_lidar_datum: Literal["off", "nad83"] = "nad83"
    # GEO_SHELL_PIECES (one, turned on 2026-12-15; EVAL_REPORT 131.1): one keeps the shell's roof to
    # one connected piece after the neck split (the piece holding the pin's eroded part). The split
    # gives each cell to the nearest part in a straight line, so stray cells beyond a neighbour can
    # come back with the pin's part; the outline is drawn round one piece only, the southernmost,
    # while the roof's plan, planes and gutters are read from them all. On section 130's 169 drafted
    # shells 4 are in pieces and on 2 the outline is not the roof (one: cells 380 m2, outline 8 m2,
    # the roof row 93 SF); with one, none. The 8 measured houses and 36 county-outline houses are in
    # one piece: the same shell either way. Both mended houses are still wrong for other reasons
    # (trees joined; sparse points).
    # GEO_STRUCTURE (true; EVAL_REPORT 133): with GEO_SHELL, also store the building footprint
    # on record at the pin beside the shell (USA Structures, Oak Ridge National Laboratory
    # and FEMA; one request a gather, 188 of 188 answered in section 133's run): the second
    # source MEASURE_DRAFTS_SIZE_CHECK compares the drafted roof with. Never drafted or
    # priced from (section 105: it loses to the lidar as an outline). A source that fails
    # is an incident and the shell is stored all the same.
    geo_lidar_outline: Literal["grid", "alpha", "fitted", "squared"] = "squared"
    geo_shell: bool = True
    geo_shell_pieces: Literal["all", "one"] = "one"
    # GEO_SHELL_OLD_CLASSES (read; EVAL_REPORT 134.1): read lets the shell's own classification
    # take a roof from the point classes an old project keeps real returns in. Before the LAS
    # 1.4 overlap flag (USGS Lidar Base Specification 1.0, 2012) a swath's overlap points were
    # classed 17 and 18 (the standard class plus 16), today's bridge deck and high noise; a
    # group of 2007 Florida projects keeps off-nadir returns in class 7, today's low noise. A
    # project is read as old from the area's own points: class 17 at 1 % of them or more (171
    # of 172 old projects that use the classes, 0 of 71 modern ones), class 7 at 10 % with
    # under 2 % of it below the ground. On section 130's 188 houses 7 shells change: 2 refused
    # or partial roofs become roofs that follow the footprint on record, 4 gain roof at the
    # swath's edge, 1 gains a tree. off: classes 7, 17 and 18 are never roof, as before.
    # GEO_SHELL_WALL_PLANES (drop; EVAL_REPORT 150): drop leaves a fitted plane steeper than
    # 72.5 degrees out of the roof's planes: it is a wall, a dormer's cheek or the edge of a
    # tree, not roof (3D BAG's roofer classes a plane a wall at that angle before it uses it;
    # building codes put an exterior wall at 60 degrees or more). The roof row is the roof's
    # plan area over the cosine of each plane's slope, so the cells of a plane at 89 degrees
    # counted 57 times. On the 145 roofs drafted from section 130's stored points 9 hold such
    # a plane on 0.7 to 9.8 % of their cells: their roof rows fall 6 to 95 % (one was 27.9
    # times its plan area; the largest is now 1.29 times), 12.7 % of all the roof area drafted
    # goes, and no outline, plan area or siding row changes. Dropping at 60 or 80 degrees
    # instead moves 1 more roof by 1 % or none. keep: every plane is roof, as before.
    # GEO_SHELL_SIDE_GRADES (read; EVAL_REPORT 153): read keeps, beside the shell, the ground
    # at each of the building's four sides against the building's one ground, and the API then
    # gives each side its own wall height. The shell's height is the main eave above the
    # median ground 2 to 15 m around the building; on a sloping lot one wall's height is its
    # eave above the ground at that wall (the codes take grade within 6 ft of the walls; a
    # siding take-off goes elevation by elevation). A side's ground is the median of the
    # ground points 0.5 to 2 m outside the roof outline on that side, and it replaces the
    # building's only where the two are 0.5 m or more apart. Measured: on 7 drawn walls of
    # level lots the rule gives the building's height, unchanged (3.7 %; every side on its own
    # ground would be 5.4 %); on the 4 walls a street picture measured with no lidar ground,
    # 2.6 % against 13.9 % (the two sloped walls: -22 and -28 % become -2 and -3 %). Of 632
    # sides of 158 houses, 91 (14 %) are 0.5 m or more from the building's ground, on 50
    # houses. Nothing priced uses it: the siding row keeps the building's height. off: no
    # side's ground is read, as before.
    # GEO_SHELL_SIDE_GRADE_RULE (line; EVAL_REPORT 200; with GEO_SHELL_SIDE_GRADES): under the
    # squared roof outline (GEO_LIDAR_OUTLINE, the default since section 194) the one house
    # whose sloped wall chose the 0.5 m line reads that side 0.46 m from the building's ground
    # instead of 0.63 m, and its wall is 19 % short again; 17 of 660 sides cross the line
    # between the two outlines. ramp: a side's ground is read 0.5 to 3 m outside the roof
    # outline (a metre deeper) and taken in a share that rises from none at 0.25 m to all of
    # it at 0.5 m, so no side changes by its whole ground at one line; the stored record is
    # marked and the API reads the mark. Measured on 16 walls under the squared outline: the
    # two sloped walls -1.8 and +2.5 % (today's rule -19.2 and +0.1 %), no other wall more
    # than 2.0 points worse, 18 sides of 660 moved over 5 % by the outline against 22; it
    # gives 218 sides their own height where today's rule gives 87, by 0.33 m at the median,
    # and no side of the 58 level houses moves over 0.15 m. The largest change is 1.59 m, at a
    # side where the deeper strip reaches other ground than the 2 m strip. Both sloped walls
    # were seen before the rule was frozen. line: section 153's rule, as before. Nothing priced
    # uses either.
    # GEO_SHELL_KEEP (larger; EVAL_REPORT 154; needs GEO_STRUCTURE): the lidar joins a roof to
    # a neighbour's or to a tree crown that touches it, and the size check then refuses the
    # building (or, under twice the footprint, drafts it too large). larger: a roof whose
    # outline holds over 1.5 times the building footprint on record is read again from the
    # points inside that footprint or within 2 m of it, the footprint first moved (up to 4 m)
    # onto the roof where the move covers a tenth more of it; the second read replaces the
    # first where it finds a building, the shell record keeps what was done
    # (kept_to_footprint), every drafted row says so and the API marks the shell. The footprint
    # is then asked for before the shell, the same one request. Measured: on 188 stored houses
    # 28 are read again; all three rows drafted on 138 before and 155 after, nothing drafted on
    # 43 before and 28 after; of the 25 roofs drafted after, two readers found 13 follow the
    # roof, 12 cannot be told from the picture and none is wrong, where 17 of the 28 first
    # reads were wrong (the two wrong drafts section 138 left both read as right). On 36 houses
    # with a county's roof outline the rule re-reads 10 and their mean area error falls from
    # 45 % to 12 %; on the 6 measured houses it re-reads none. Kept to the footprint on every
    # building the measured houses' walls come out worse (perimeter 5.8 % to 8.1 % with the
    # footprint as drawn), which is why the rule waits for a roof clearly too large. A second
    # read takes 0.12 s. off: the roof as the lidar gives it, as before.
    # GEO_SHELL_KEEP_BY (outline; EVAL_REPORT 201; with GEO_SHELL_KEEP): which area of the
    # first roof GEO_SHELL_KEEP's 1.5 line is put to. outline: the outline drawn, as before.
    # Section 154 measured the line on the grid outline; the squared outline (the default
    # since section 194) holds another area for the same roof (0.96 to 1.08 times the grid
    # outline's on 8 houses in 10, 0.88 to 1.20 at the ends), so a roof near the line is read
    # again under one outline and not under the other: 4 of 224 stored houses. Two are newly
    # kept (h001 loses a low roof 3 by 14 m along one side, 11 % of its roof row; h047 five
    # points), both drafts a reader had found to fit; two of a county's houses are no longer
    # kept and are drawn 14 % and 8 % over the county's outline instead of 2 % and 3 % off
    # it. grid: the area of the roof's own grid outline whichever outline is drawn, which
    # decides as section 154 measured on all 224 (the stored note then carries by=grid and
    # the lidar settings the setting). It passed a rule frozen before the county's houses
    # were read; the two coverage houses were seen first. Thin: four houses. With grid h001's
    # roof row is the squared outline's 2,646 SF against the grid draft's 2,431 and today's
    # 2,160, and its siding row waits for the engineer (the wall-height re-reads do not
    # agree). outline: the stored record, the settings and every row as before.
    # GEO_SHELL_KEEP_LEFT_OUT (off; EVAL_REPORT 202; with GEO_SHELL_KEEP): a warning for the
    # engineer when the second read may have left out a part of this building. The second
    # read keeps the roof points within 2 m of the footprint on record; where that footprint
    # does not show a porch roof, a lean-to, an attached garage or an addition, the part is
    # left out with the neighbour's roof and the tree, and the roof, siding and gutter rows
    # come out short (h001: 11 % of the roof row, section 201). flag: the kept read's stored
    # note also says what was left out (the points, the roof cells, the planes they lay on,
    # their height and extent: kept_to_footprint.left_out) and marks it when the roof cells
    # lost are 10 m2 or more, 8 in 10 of the points left out lay on a roof plane, and they
    # are no more than 35 % of the first roof's points; the three drafted rows then carry
    # the review reason measure:DRAFT_KEPT_LEFT_OUT and a sentence (inputs.kept_left_out).
    # No quantity, price or refusal changes: the rows are the rows they were, marked.
    # Measured on 224 stored houses, 13 candidate rules, the rule frozen before the held-out
    # half was read: of the kept reads with a known answer this one marked 4 of the 6 that
    # left out 10 m2 or more of the building's own roof (h001 among them) and 4 of the 15
    # that did not, and it is the only rule that held two in three and one in three in both
    # halves (at the line in the development half: 3 of 9). "A whole plane dropped" does not
    # separate them (2 of 6 against 7 of 15). Thin: six wrong drafts. off: the note, the
    # lidar settings and every row as before.
    # GEO_SHELL_ROUGH_ROOFS (off; EVAL_REPORT 209): a second read for a house the shell says
    # has no building. Where a project has no building class the shell finds the roof itself:
    # single returns 2 m or more above the ground whose ten neighbours lie within 0.10 m of a
    # plane (lasclassify's default). On some surveys a clear roof's points are rougher than
    # that (0.06 to 0.12 m on five stored houses against 0.02 on 39 others), most of them
    # fail, and the house is refused (GEO_SHELL_NO_BUILDING): the roof, siding and gutter rows
    # wait for the engineer. retry: where the first read finds no building and a building
    # footprint is on record at the pin, the shell is read once more with the limit at 0.15 m
    # (basis.geo.shell.ROUGH_PLANAR_STD_M); if that finds a building it is the shell stored,
    # marked (shell.rough_roof), its wall-height re-reads are made the same way, and each row
    # drafted from it says so (inputs.rough_roof). A shell that found a building is never read
    # again, so every roof drafted today is the same roof (204 of 204 stored records equal).
    # With no footprint on record nothing is read again: the draft step's size check needs it
    # to weigh the roof. Measured on stored points: of 14 houses with no building found, 5
    # are read (each within 0.5 to 2 times its footprint; the shape check agrees on 3 and
    # flags 2); the other 9 stay refused (trees over the roof, no structure in the survey,
    # too few points). The control: 38 tree spots in labelled surveys with the labels taken
    # off and a made-up footprint; of the 23 the first read refuses, the second read drafts 2
    # at 0.15 m (the size check refuses one; the other passes it and the shape check flags
    # it), none at 0.12 m and 4 at 0.20 m. The first read alone already drafts 10 of the 38.
    # About 0.2 s more on a refused house. off: the refusal, the record and the rows as before.
    # GEO_SHELL_UPPER_ROOF (off; EVAL_REPORT 206): a warning for the engineer when a part of
    # the building may be taller than the wall height the siding row uses. That height is the
    # main eave, read from the eave edges of the roof's outline; a taller block whose own
    # eaves are not on the outline (a two-storey block inside a wrap-around porch, or between
    # lower wings with its gable ends on the outline) is not seen by it, and the nine
    # re-reads agree on the lower height. flag: the gather also stores how much of the roof
    # sits on sloped planes (10 degrees or steeper) that start 1.5 m or more above the main
    # eave, and where they start (shell.upper_roof), and marks it from a fifth of the roof's
    # returns; the siding row then carries the review reason measure:DRAFT_UPPER_ROOF and a
    # sentence (inputs.upper_roof). No quantity, price or refusal changes: the row is the row
    # it was, marked. Measured on stored points: the study house that showed it (two storeys
    # in the photographs, drafted at 9.97 ft) is marked; none of the 7 measured houses whose
    # wall height is within 10 % of the drawing is; 5 of 166 stored houses are (3 read as
    # taller, 2 not told apart); and of 34 Fairfax houses read after the rule was written, 7
    # are, each read as taller (a two-storey block beside a one-storey wing or addition, or a
    # split level). A reader's reading of the drawn returns, not a measured wall. A flat
    # taller block (no sloped plane) is not seen. About 0.1 s a gather. off: the stored
    # record, the lidar settings and every row as before.
    # GEO_LIDAR_SUFFIX_YEAR (true; EVAL_REPORT 134.2, 154.8): true dates the project names that
    # end in a letter and two digits (AL_SWCentral_1_B22: 2022) and ranks them by that year, so
    # the newest survey is read first where such a name would rank after every dated one. It
    # was off after section 134: on the 19 of 199 houses it changes, 14 got all three rows
    # against 15, because the denser points join neighbours and trees more often. With
    # GEO_SHELL_KEEP reading those joined roofs again it is 18 against 17, at the same overlap
    # with the footprint on record (0.65 against 0.66), and what it gives is the building as
    # it stands now, five years newer at the median. false: such a project ranks last.
    # GEO_SHELL_HEIGHT_READS (9; EVAL_REPORT 135): with GEO_SHELL, read the shell's wall height
    # that many more times from the same points, each read leaving out 1 % of them and fitting
    # the roof planes with its own seed (the delete-a-group jackknife), and store the heights,
    # their median and how many agree beside the shell (`shell.wall_height`). The shell itself
    # is unchanged. CPU on a thread: nine reads are about 1 s at the median house and 5 s at
    # the worst of 145. 3 and 5 reads were measured and steady fewer houses. 1: one read, no
    # record, as before.
    # GEO_LIDAR_AREA (footprint; EVAL_REPORT 136): the area of lidar read round the pin. fixed:
    # the parcel under the pin plus 10 m, or an 80 m square where no parcel source has one, as
    # before: a building wider than the square is cut and refused. footprint (with GEO_SHELL
    # and GEO_STRUCTURE): where there is no parcel, the footprint on record is asked first and
    # the square grows to hold it plus 10 m, at most 250 m from the pin each way; a footprint
    # already inside is read exactly as before, a parcel's area is never grown (the cut at the
    # lot's edge is what refuses one unit of an attached row), and where the larger read fails
    # (more tiles than GEO_LIDAR_MAX_NODES) the square is read and the record says so
    # (`area_note`). A lot of more tiles than the limit, which was not read at all, is read
    # round its building, inside the lot. Measured on 93 buildings that are not houses: of the
    # 53 past the square a roof is drafted on 3 before and 44 after (median overlap with the
    # footprint 0.91), and the 40 inside it are unchanged; 9 of 58 lots in the states with a
    # parcel layer were over the limit and 8 are drafted. One live gather of a 10,600 m2
    # school: 79 s against 64 s.
    # GEO_LIDAR_FALLBACK (noaa+usgs since EVAL_REPORT 165; noaa from 137): where the federal index
    # has no lidar at the pin (about 7 % of people, most in Oregon, Washington, North Carolina and
    # Maryland), the same area is read from NOAA's Digital Coast surveys (with GEO_SHELL; public,
    # credit requested, no key) and the record names that source. off: no lidar there, as before.
    # Measured on 71 houses with no federal lidar: 49 read, 39 drafted (one reader: 30 fit, 7
    # unclear, 2 wrong), 10 refused, 22 with no survey; a read 11 s at the median. On 22 houses both
    # sources read, the two land 0.14 m apart at the median (most 1.0 m). A survey is found in a
    # bundled index (basis/geo/noaa_ept.json; `python -m basis.geo.noaa --write` rewrites it), so a
    # survey NOAA adds later is not read until it is rewritten.
    # GEO_LIDAR_FALLBACK=noaa+usgs (EVAL_REPORT 155; the default since 165): where NOAA has no
    # survey either, the USGS 3DEP work units at the pin (the 3DEP index service) are read as plain
    # LAZ tiles from USGS's download server, found through The National Map's products API or, where
    # that fails, the work unit's own tile list; UTM or State Plane, metres or feet; decoded on a
    # thread and cut to the area. A tile is 20 to 385 MB and one connection runs at about 120 KB/s
    # (the server's limit a connection), so over one connection a house costs 3 to 53 minutes.
    # GEO_LIDAR_TILE_MAX_MB (400): tiles over it an address are not downloaded
    # (E.GEO_SOURCE_TOO_LARGE). GEO_LIDAR_TILE_DEADLINE_S (600): a read past it stops
    # (E.GEO_SOURCE_TIMEOUT). Either is an incident and the gather goes on with no lidar.
    # Measured on 7 of the 15 houses with a work unit (155.7) and the other 8 (163.6, 165.5).
    # GEO_LIDAR_TILE_CONNECTIONS (8 since EVAL_REPORT 165; 1 to 8; 163): a tile of the third source
    # is read in parts over up to this many connections at once (1: one stream, the request as
    # before). The first request is the plain download; a further connection opens 20 s or more
    # after the one before, for the second half of the largest part still unread, with Range and
    # If-Range, and is used only where the answer is that range of the same file (206,
    # Content-Range, the same ETag); a connection that has read its part frees its place for
    # another; the parts are joined in memory. A refused connection (429 or 503) is asked for again
    # after the Retry-After sent (at most 120 s) or 40 to 60 s, then 80 to 120 s; after three
    # refusals a tile no more are opened and the read goes on over the ones it has. A refusal is an
    # incident (E.GEO_SOURCE_HTTP) with the count; a file that changed is refused
    # (E.GEO_SOURCE_BAD_RESPONSE). Measured through the product's reader at 8: every tile the bytes
    # of one stream; 11 of the 15 houses read inside the 600 s (h102's tile was passed over in 133
    # s, and the three outside were read at 1 only), the largest (385 MB) in 485 s; one refusal in 7
    # houses, asked again 50 s later and accepted; peak memory 0.94 GB at the largest tile. h102's
    # tile states its system in GeoTIFF keys only and is passed over (no points).
    geo_shell_old_classes: Literal["off", "read"] = "read"
    geo_shell_wall_planes: Literal["keep", "drop"] = "drop"
    geo_shell_side_grades: Literal["off", "read"] = "read"
    geo_shell_side_grade_rule: Literal["line", "ramp"] = "line"
    geo_shell_keep: Literal["off", "larger"] = "larger"
    geo_shell_keep_by: Literal["outline", "grid"] = "outline"
    geo_shell_keep_left_out: Literal["off", "flag"] = "off"
    geo_shell_upper_roof: Literal["off", "flag"] = "off"
    geo_shell_rough_roofs: Literal["off", "retry"] = "off"
    geo_lidar_suffix_year: bool = True
    geo_shell_height_reads: int = Field(default=9, ge=1, le=25)
    geo_lidar_area: Literal["fixed", "footprint"] = "footprint"
    geo_lidar_fallback: Literal["off", "noaa", "noaa+usgs"] = "noaa+usgs"
    geo_lidar_tile_max_mb: int = Field(default=400, ge=1, le=5000)
    geo_lidar_tile_deadline_s: float = Field(default=600.0, gt=0, le=1500)
    geo_lidar_tile_connections: int = Field(default=8, ge=1, le=8)
    geo_structure: bool = True
    # GEO_SOURCE_DATES (true; EVAL_REPORT 178): record when each outside source a measurement
    # stands on was captured, how precisely and how it was known: the lidar's days flown, read
    # from the GPS time of the points over the building (no extra download), the 3DEP work
    # unit's published collection dates (one request to the 3DEP index a gather), NOAA's
    # survey dates (packaged noaa_dates.json), the current overhead picture's acquisition date
    # (one image-catalogue request a gather), the footprint on record's picture date. Stored on
    # the gather's lidar record (`captured`, `dates`), its outcomes and the drafted rows; no
    # quantity changes (178.5: every draft of the stored studies hashes the same). A date that
    # cannot be known is stored as unknown with the reason; a source that cannot be asked never
    # fails the gather. false: no request made, the records as before.
    geo_source_dates: bool = True
    geo_facade: bool = False
    geo_facade_no_lens: bool = False
    geo_photo_walls: bool = False
    geo_site_tolerance_pct: float = Field(default=5.0, gt=0, le=100)
    geo_recent_hours: float = Field(default=12.0, ge=0, le=720)

    # STEP_PICTURES (true; EVAL_REPORT 170, the founder's rule of 2026-12-16: "a picture at every
    # single step"): keep, with the study, the original input and a picture of every measuring
    # step's output, each indexed in `step_pictures` and listed by the developer study trace
    # (basis.pictures). The capture keeps each view's full screenshot (the viewer's panels and
    # status bar) beside the clean crop, and a screenshot with the measure tool's line and reading
    # on screen; the gather draws the lidar walk (the pin, the box read, every dot by height, the
    # roof dots, the outline and walls, a side slice, the outline on the photo); a photo's marks
    # are drawn on it when the localizer produces them and whenever an engineer changes them.
    # A picture that cannot be drawn or stored never fails the step: its row says `missing` with
    # the code. Section 170.4 measured the bytes a study adds. false: nothing is drawn or indexed
    # (the files kept before section 170 are kept as they were).
    # STEP_PICTURES_LIDAR_POINTS (true; section 170.4): with STEP_PICTURES, also keep the lidar
    # points the shell was drawn from (compressed, 0.4 to 1.3 MB on four houses), the step's
    # original input; the tiles themselves are not kept.
    step_pictures: bool = True
    step_pictures_lidar_points: bool = True

    @property
    def sketch_tolerance(self) -> Decimal | None:
        """What ``measurements_from_fields`` takes: the GLA tolerance with
        ``TAKEOFF_SKETCH=on``, None (the sketch fields are not read) with off."""
        if self.takeoff_sketch != "on":
            return None
        return Decimal(str(self.takeoff_sketch_gla_tolerance))

    @property
    def sketch_outline(self) -> bool:
        """Whether the extraction reads the sketch's outline from the PDF's line work:
        ``TAKEOFF_SKETCH_OUTLINE=on`` together with ``TAKEOFF_SKETCH=on``."""
        return self.takeoff_sketch == "on" and self.takeoff_sketch_outline == "on"

    @property
    def vision_output_budget(self) -> int:
        """The per-photo calls' output budget: ``VISION_MAX_TOKENS`` when set, else the
        default for the vision model's family."""
        if self.vision_max_tokens is not None:
            return self.vision_max_tokens
        if is_reasoning_model(self.vision_model):
            return VISION_MAX_TOKENS_REASONING
        return VISION_MAX_TOKENS_DEFAULT

    @property
    def vision_surfaces_output_budget(self) -> int:
        """The surfaces call's output budget: ``VISION_MAX_TOKENS`` when set, else the
        default for the surfaces model's family."""
        if self.vision_max_tokens is not None:
            return self.vision_max_tokens
        if is_reasoning_model(self.vision_surfaces_model):
            return VISION_MAX_TOKENS_REASONING
        return VISION_MAX_TOKENS_DEFAULT

    @property
    def vision_count_fusion_active(self) -> bool:
        """Whether the per-photo step fuses counts (``per_class`` and the decomposed mode)."""
        return self.vision_count_fusion != "off" and self.vision_photo_mode == "decomposed"

    @property
    def vision_fusion_output_budget(self) -> int:
        """The fusion countables call's output budget: ``VISION_MAX_TOKENS`` when set, else
        the default for the fusion model's family (Claude: the 1200-token answer budget
        section 14/15 ran Opus at; the provider adds its thinking allowance on top)."""
        if self.vision_max_tokens is not None:
            return self.vision_max_tokens
        if is_reasoning_model(self.vision_fusion_model):
            return VISION_MAX_TOKENS_REASONING
        return VISION_MAX_TOKENS_DEFAULT

    @property
    def cost_index_fetching(self) -> Literal["off", "on"]:
        """``COST_INDEX_FETCH`` when set, else ``on`` (dev, staging, prod) and ``off`` in
        test, so no test reaches the network unless it says so."""
        if self.cost_index_fetch is not None:
            return self.cost_index_fetch
        return "off" if self.env == "test" else "on"

    @property
    def demo_request_origins(self) -> tuple[str, ...]:
        """The origins allowed to post the demo form, besides ``cors_allowed_origins``:
        ``DEMO_REQUEST_ALLOWED_ORIGINS`` when set, else the local static server in dev and
        test and nothing in staging and prod."""
        if self.demo_request_allowed_origins is not None:
            return self.demo_request_allowed_origins
        return LOCAL_SITE_ORIGINS if self.env in ("dev", "test") else ()

    @property
    def rate_limit_backend(self) -> RateLimitStore:
        """``RATE_LIMIT_STORE`` when set, else ``postgres`` in staging and prod (one budget
        per caller across the API's instances), ``memory`` in dev and test."""
        if self.rate_limit_store is not None:
            return self.rate_limit_store
        return "postgres" if self.env in _DEPLOYED_ENVS else "memory"

    @property
    def extraction_output_budget(self) -> int:
        """The extraction fallback's output budget: ``EXTRACTION_FALLBACK_MAX_TOKENS`` when
        set, else the default for the text model's family."""
        if self.extraction_fallback_max_tokens is not None:
            return self.extraction_fallback_max_tokens
        if is_reasoning_model(self.text_model) or self.extraction_fallback_scope == "missing":
            return EXTRACTION_MAX_TOKENS_REASONING
        return EXTRACTION_MAX_TOKENS_DEFAULT

    @field_validator("git_sha", mode="after")
    @classmethod
    def _git_sha_from_checkout(cls, value: str, info: ValidationInfo) -> str:
        if value.strip() not in ("", UNKNOWN_SHA) or info.data.get("env") != "dev":
            return value
        return checkout_sha() or UNKNOWN_SHA

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalize_log_level(cls, value: object) -> object:
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator("cors_allowed_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return tuple(part.strip() for part in value.split(",") if part.strip())
        return value

    @field_validator("capture_chromium_args", mode="before")
    @classmethod
    def _split_chromium_args(cls, value: object) -> object:
        if isinstance(value, str):
            parts = tuple(part.strip() for part in value.split(",") if part.strip())
            return parts or None
        return value

    @field_validator(
        "capture_task_queue",
        "capture_source_text",
        "capture_street_source_text",
        "capture_profile_dir",
        "capture_tesseract",
        "capture_viewer_origin",
        "geo_task_queue",
        mode="before",
    )
    @classmethod
    def _blank_capture_text_is_unset(cls, value: object, info: ValidationInfo) -> object:
        # .env.example ships these empty; empty means the default, as for the other settings.
        if isinstance(value, str) and not value.strip():
            field = cls.model_fields[str(info.field_name)]
            return field.default
        return value

    @field_validator("street_view_browser_key", mode="before")
    @classmethod
    def _street_view_key(cls, value: object) -> object:
        # Empty is unset (.env.example ships it empty). The page puts the key in a script
        # address, so only the characters such keys are made of are accepted.
        raw = value.get_secret_value() if isinstance(value, SecretStr) else value
        if isinstance(raw, str):
            raw = raw.strip()
            if not raw:
                return None
            if not re.fullmatch(r"[A-Za-z0-9_-]{20,200}", raw):
                raise ConfigError(
                    "STREET_VIEW_BROWSER_KEY must be 20 to 200 letters, digits, '-' or '_'"
                )
            return raw
        return value

    @model_validator(mode="after")
    def _check_capture_spacing(self) -> Settings:
        if self.capture_spacing_min_s > self.capture_spacing_max_s:
            raise ConfigError(
                "CAPTURE_SPACING_MIN_S must not exceed CAPTURE_SPACING_MAX_S "
                f"({self.capture_spacing_min_s} > {self.capture_spacing_max_s})"
            )
        if self.capture_loads_per_hour > self.capture_loads_per_day:
            raise ConfigError("CAPTURE_LOADS_PER_HOUR must not exceed CAPTURE_LOADS_PER_DAY")
        return self

    @field_validator("demo_request_allowed_origins", mode="before")
    @classmethod
    def _split_site_origins(cls, value: object) -> object:
        # Empty is unset (the default origins), so the empty line .env.example ships keeps
        # the local site working; there is no way to say "none" in dev, nor a need to.
        if isinstance(value, str):
            parts = tuple(part.strip() for part in value.split(",") if part.strip())
            return parts or None
        return value

    @field_validator("ops_operator_uids", mode="before")
    @classmethod
    def _split_uids(cls, value: object) -> object:
        if isinstance(value, str):
            return tuple(part.strip() for part in value.split(",") if part.strip())
        return value

    @field_validator("alert_email_to", "demo_request_notify_email")
    @classmethod
    def _check_one_email(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is None or not value.strip():
            return None
        value = value.strip()
        if not _EMAIL.fullmatch(value):
            name = (info.field_name or "").upper()
            raise ConfigError(
                f"{name} {value!r} is not one email address (user@domain, no name part)"
            )
        return value

    @field_validator("cors_allowed_origins", "demo_request_allowed_origins")
    @classmethod
    def _check_origins(
        cls, value: tuple[str, ...] | None, info: ValidationInfo
    ) -> tuple[str, ...] | None:
        for origin in value or ():
            if origin != "*" and not _ORIGIN.fullmatch(origin):
                raise ConfigError(
                    f"{(info.field_name or '').upper()} entry {origin!r} is not an origin: use "
                    "scheme://host[:port] with no path or trailing slash"
                )
        return value

    @field_validator("app_url", mode="before")
    @classmethod
    def _strip_app_url(cls, value: object) -> object:
        if isinstance(value, str):
            value = value.strip().rstrip("/")
            return value or None
        return value

    @field_validator("app_url")
    @classmethod
    def _check_app_url(cls, value: str | None) -> str | None:
        if value is not None and not _APP_URL.fullmatch(value):
            raise ConfigError(
                f"APP_URL {value!r} is not a URL: use scheme://host[:port][/path] with no "
                "trailing slash, query or fragment"
            )
        return value

    @field_validator("email_from")
    @classmethod
    def _check_email_from(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        value = value.strip()
        _, address = parseaddr(value)
        if "@" not in address or any(c in value for c in "\r\n"):
            raise ConfigError(
                f"EMAIL_FROM {value!r} is not an address: use 'Name <user@domain>' or 'user@domain'"
            )
        return value

    @model_validator(mode="after")
    def _check_required(self) -> Settings:
        missing = [name for name in required_in(self.env) if not _is_set(getattr(self, name))]
        if missing:
            names = ", ".join(name.upper() for name in missing)
            raise ConfigError(f"{ENV_VAR}={self.env} requires these settings to be set: {names}")
        if self.embedding_model == "hash" and self.env not in ("dev", "test"):
            raise ConfigError(f"EMBEDDING_MODEL=hash is for tests only, not {ENV_VAR}={self.env}")
        if self.rate_limit_store == "memory" and self.env in _DEPLOYED_ENVS:
            raise ConfigError(
                f"RATE_LIMIT_STORE=memory counts per API process, so with several instances "
                f"the published limits do not hold; {ENV_VAR}={self.env} needs postgres "
                "(the default: leave RATE_LIMIT_STORE unset)"
            )
        if self.env not in ("dev", "test"):
            for name, origins in (
                ("CORS_ALLOWED_ORIGINS", self.cors_allowed_origins),
                ("DEMO_REQUEST_ALLOWED_ORIGINS", self.demo_request_allowed_origins or ()),
            ):
                for origin in origins:
                    if origin == "*":
                        raise ConfigError(
                            f"{name}=* is for dev and test only, not {ENV_VAR}="
                            f"{self.env}; list the frontend's origins"
                        )
                    if origin.startswith("http://") and not _LOCAL_ORIGIN.fullmatch(origin):
                        raise ConfigError(
                            f"{name} entry {origin!r} is plain http; outside dev "
                            "and test only https origins and http://localhost are allowed"
                        )
        if self.local_upload_base_url is not None:
            if self.env not in ("dev", "test"):
                raise ConfigError(
                    f"LOCAL_UPLOAD_BASE_URL is for local stacks (dev and test), not "
                    f"{ENV_VAR}={self.env}"
                )
            if not _ORIGIN.fullmatch(self.local_upload_base_url):
                raise ConfigError(
                    f"LOCAL_UPLOAD_BASE_URL {self.local_upload_base_url!r} is not a base URL: "
                    "use scheme://host[:port] with no path or trailing slash"
                )
        if self.app_url is not None and self.env not in ("dev", "test"):
            if self.app_url.startswith("http://") and not _LOCAL_URL.match(self.app_url):
                raise ConfigError(
                    f"APP_URL {self.app_url!r} is plain http; outside dev and test only https "
                    "and http://localhost are allowed"
                )
        if self.email_provider == "smtp":
            missing_mail = [
                name
                for name, value in (("SMTP_HOST", self.smtp_host), ("EMAIL_FROM", self.email_from))
                if not _is_set(value)
            ]
            if missing_mail:
                raise ConfigError(
                    "EMAIL_PROVIDER=smtp requires these settings to be set: "
                    + ", ".join(missing_mail)
                )
        if self.retrieval_chunk_overlap >= self.retrieval_chunk_tokens:
            raise ConfigError(
                f"RETRIEVAL_CHUNK_OVERLAP ({self.retrieval_chunk_overlap}) must be smaller than "
                f"RETRIEVAL_CHUNK_TOKENS ({self.retrieval_chunk_tokens})"
            )
        if (
            self.materials_second_look == "surface_crops"
            and self.surface_segmenter == "replicate"
            and not _is_set(self.replicate_api_token)
        ):
            raise ConfigError(
                "MATERIALS_SECOND_LOOK=surface_crops with SURFACE_SEGMENTER=replicate needs "
                "REPLICATE_API_TOKEN; set it or use SURFACE_SEGMENTER=local"
            )
        self._check_models()
        return self

    def _check_models(self) -> None:
        """Refuse model and effort combinations that would fail on the first call."""
        for name, model, effort in (
            ("VISION_SURFACES", self.vision_surfaces_model, self.vision_reasoning_effort),
            ("VISION_FUSION", self.vision_fusion_model, self.vision_fusion_reasoning_effort),
            ("ROOM", self.room_model, self.room_reasoning_effort),
            ("ROOM_MATERIALS", self.room_materials_model, self.room_materials_reasoning_effort),
            ("ROOM_CALL", self.room_call_model, self.room_call_reasoning_effort),
            *(
                [("ROOM_OUTSIDE", self.room_outside_model, self.room_outside_reasoning_effort)]
                if self.room_outside_model
                else []
            ),
            ("SURFACE_CROP", self.surface_crop_model, self.surface_crop_reasoning_effort),
            (
                "MEASURE_INTERIOR",
                self.measure_interior_model,
                self.measure_interior_reasoning_effort,
            ),
            ("CLASSIFY", self.classify_model, self.classify_reasoning_effort),
            ("EXTRACTION", self.text_model, self.extraction_reasoning_effort),
            (
                "EXTRACTION_GROUNDED",
                self.extraction_grounded_model,
                self.extraction_grounded_reasoning_effort,
            ),
        ):
            if is_claude_model(model) and effort not in CLAUDE_EFFORTS:
                raise ConfigError(
                    f"{name} reasoning effort {effort!r} is not a Claude effort level for "
                    f"{model}; use one of {', '.join(CLAUDE_EFFORTS)}"
                )
        if (
            refuses_no_effort(self.extraction_grounded_model)
            and self.extraction_grounded_reasoning_effort == "none"
        ):
            # EVAL_REPORT section 17.2: gpt-6.1-sol answers 400 to reasoning_effort=none.
            raise ConfigError(
                f"EXTRACTION_GROUNDED_MODEL={self.extraction_grounded_model} refuses "
                "reasoning effort 'none'; set EXTRACTION_GROUNDED_REASONING_EFFORT=low "
                "(EVAL_REPORT section 33.5) or another level"
            )
        if is_reasoning_model(self.classify_model):
            # Chat Completions refuses function tools with a reasoning effort (EVAL_REPORT
            # section 17.2: 400 "Function tools with reasoning_effort are not supported").
            if refuses_no_effort(self.classify_model):
                raise ConfigError(
                    f"CLASSIFY_MODEL={self.classify_model} cannot run the tool-calling "
                    "classifier: it refuses reasoning_effort=none and Chat Completions "
                    "refuses tools with any other effort (needs the Responses API); use a "
                    "claude-* model (default claude-sonnet-5-5)"
                )
            if self.classify_reasoning_effort != "none":
                raise ConfigError(
                    f"CLASSIFY_MODEL={self.classify_model} is an OpenAI reasoning model: "
                    "the tool-calling classifier runs it on Chat Completions, which refuses "
                    f"tools with reasoning_effort={self.classify_reasoning_effort}; set "
                    "CLASSIFY_REASONING_EFFORT=none or use a claude-* model"
                )


def _is_set(value: object) -> bool:
    if value is None:
        return False
    if isinstance(value, SecretStr):
        return bool(value.get_secret_value().strip())
    if isinstance(value, str):
        return bool(value.strip())
    return True


def load_settings(env_file: str | Path = DEFAULT_DEV_ENV_FILE) -> Settings:
    """Build settings from the process environment.

    ``BASIS_ENV`` is read from the process environment first (never from a file) and
    decides whether ``env_file`` is consulted at all: only ``dev`` reads it. Real
    environment variables always take precedence over the file.
    """
    raw = os.environ.get(ENV_VAR)
    if raw is None or not raw.strip():
        raise ConfigError(f"{ENV_VAR} is required and must be one of: {', '.join(VALID_ENVS)}")
    if raw not in VALID_ENVS:
        raise ConfigError(
            f"{ENV_VAR}={raw!r} is not valid; expected one of: {', '.join(VALID_ENVS)}"
        )
    chosen_file = env_file if raw == "dev" else None
    # env is read from the environment through its BASIS_ENV alias.
    return Settings(_env_file=chosen_file)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings, built once."""
    return load_settings()


def reset_settings() -> None:
    """Drop the cached settings so the next :func:`get_settings` re-reads the environment."""
    get_settings.cache_clear()

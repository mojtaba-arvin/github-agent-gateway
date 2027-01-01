"""Versioned, fail-closed contract for the Gateway GitHub App API inbox.

The transport is GitHub Issues; this module contains no credentials or network code.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import math
import json
import re
from typing import Any

from .task import REQUEST_ID_RE, SHA_RE, TaskError, strict_json_loads
from .branch_policy import (
    BranchPolicyError,
    is_target_branch_policy_repository,
    match_target_branch_policy,
)

MARKER = "gateway-request:v1"
BOOTSTRAP_SOURCE_REPOSITORY = "mojtaba-arvin/github-repository-bootstrap"
# GH-021 initial adoption uses immutable Bootstrap v1.2.1; older sources remain Apply-only.
BOOTSTRAP_SOURCE_COMMIT = "b00b2acac7c59a15b074aa71c5a049b4d317ac7b"
BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_V1_0_13_SOURCE_COMMIT = "876d8c1164c120be2a3c0fba8c6c67045ab32bc2"
# Previous immutable Bootstrap v1.0.12 release; Apply-only for already-bound plans.
BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_V1_0_12_SOURCE_COMMIT = "052716a23467266e4e081dc3482a72f58100dde3"
# Previous immutable Bootstrap v0.2.18 release; Apply-only for already-bound plans.
BOOTSTRAP_PREVIOUS_RELEASE_SOURCE_COMMIT = "1b409e11345615b2a363d42bc8df2fd6697b01ea"
# Previous immutable Bootstrap v0.2.19 initial-adoption source; Apply-only for already-bound plans.
BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_SOURCE_COMMIT = "f15d9003f51495a3998a972b7306a77f71852492"
# Previous immutable Bootstrap v0.2.17 release; Apply-only for already-bound plans.
BOOTSTRAP_OLDER_RELEASE_SOURCE_COMMIT = "55603992cf3fcc220fe5971596797dc6523fb47f"
# Previous immutable Bootstrap v0.2.16 release; Apply-only for already-bound plans.
BOOTSTRAP_THIRD_RELEASE_SOURCE_COMMIT = "9c9ee1d4e5d7c2e9502c37b5c2a2d93808f3cc4e"
# Legacy initial-adoption source retained only for an already-bound Apply plan.
BOOTSTRAP_LEGACY_SOURCE_COMMIT = "5a970416f0ad503f5f91aca231ab87ec5e30e6cb"
BOOTSTRAP_INITIAL_ADOPTION_APPLY_SOURCE_COMMITS = frozenset({
    BOOTSTRAP_SOURCE_COMMIT,
    BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_V1_0_13_SOURCE_COMMIT,
    BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_V1_0_12_SOURCE_COMMIT,
    "ff348abf385b83321c51c683806499839613e701",  # Previous Bootstrap v1.0.8; Apply-only for already-bound plans.
    BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_SOURCE_COMMIT,
    BOOTSTRAP_PREVIOUS_RELEASE_SOURCE_COMMIT,
    BOOTSTRAP_OLDER_RELEASE_SOURCE_COMMIT,
    BOOTSTRAP_THIRD_RELEASE_SOURCE_COMMIT,
    BOOTSTRAP_LEGACY_SOURCE_COMMIT,
})
BOOTSTRAP_REPOSITORY_ADMIN_SOURCE_COMMIT = "087fc8e3bea86e2cd3605fe4f1205b13b335b54d"
# Fixed self-adoption engine snapshot: Bootstrap PR #1035 merged the immutable-source-tree VERSION fix.
BOOTSTRAP_SELF_ADOPTION_ENGINE_COMMIT = "222f4cfe13f1a578d95fa112c4ba5ab5efca501a"
# Latest prior immutable Bootstrap v1.2.4 release used as the source for the next self-adoption candidate.
BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT = "5a30badfdba3ed268e0ccee7d67c653dbd9289eb"
# Immutable Bootstrap v1.2.4 release commit; its manifest pins functional source b597471e79557b9aceb4545ac64dc3ffb994e4a2 and Gateway child v0.8.3 at e2735e19014b2be88633d346fc465056b153a3f2. The prior v1.0.15 release remains compatibility-only for already-bound work.
BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT = "5a30badfdba3ed268e0ccee7d67c653dbd9289eb"
BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMITS = frozenset({
    BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,
    "8c2fb383426f0c8123d285a7e80034011f2c8adf",
    "2a4f666e054a3973f2c461c8621ea45b2e12068e",
    "b00b2acac7c59a15b074aa71c5a049b4d317ac7b",
    "b1fe300e15876651e47d5302eb70f2abca2c988c",
    "b4832535dfa02725f0585025fc3cc428d3c0d104",
    "944e2a687ca46dd47eab3f801056e1f9c04024bc",
    "ce28d987559fa8225a08a7e8b2f1f96afce467cb",
    "c1ea065304317d91d117c3d1da6080a5161f1417",
    "75fb12ba67215479cb8a706900b64f2b5318c1fc",
    "9e297a267ea102606bc31cdea201d23c57e8c0a8",  # Previous Bootstrap v1.0.15 release; compatibility-only for already-bound work.
    "20bbb2863a341c8cf78095afef59fff6f3b9f6b7",
    "876d8c1164c120be2a3c0fba8c6c67045ab32bc2",
    "052716a23467266e4e081dc3482a72f58100dde3",
    "ff348abf385b83321c51c683806499839613e701",  # Previous Bootstrap v1.0.8; compatibility-only for already-bound work.
    "f15d9003f51495a3998a972b7306a77f71852492",
    "73cb813f298f8d1a7a72ec80e6c1bf401ac341ff",
    # Previous Bootstrap v1.0.6 immutable release; compatibility-only for already-bound work.
    "8b6f06de5f2eff53c1d1ed139a394e072af20885",
    "7851d6633de8749b8567cd02bcc12e2fa36025fd",
    "92b040156a49e87f9dce5b8cb03bfb64d4ae9659",
    "6cfed00429b8ee662978b7f9fe3f1369268173db",
    "dfafe3aabcf6e17a655f77eae0b8ecfdede77199",
    "4aef0587d5adb5b06a1f2405c0f9f803ea65346d",
    # Previous Bootstrap v0.3.0 immutable release; compatibility-only for already-bound work.
    "1eefd7daca9214dc1599807ba7b4048c9aa5fc3c",
    "6dba46f05c1137346650f5a624454d1c5b3a14c7",
    "5ee42534d48b3a4ce0ded5daf30e669754735dee",
    "41b015994c617fd1921d79c96daf1fc04fef08c6",
    "9c9ee1d4e5d7c2e9502c37b5c2a2d93808f3cc4e",
    "55603992cf3fcc220fe5971596797dc6523fb47f",
    "1b409e11345615b2a363d42bc8df2fd6697b01ea",
    "c8778886fda3d490cb95e9d02bfe25fad79b6031",
    # Previous Bootstrap v0.2.19 immutable release; compatibility-only for already-bound work.
    BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_SOURCE_COMMIT,
    # Previous Bootstrap v0.2.18 immutable release; compatibility-only for already-bound work.
    BOOTSTRAP_PREVIOUS_RELEASE_SOURCE_COMMIT,
    # Previous Bootstrap v0.2.17 immutable release; compatibility-only for already-bound work.
    BOOTSTRAP_OLDER_RELEASE_SOURCE_COMMIT,
    # Previous Bootstrap v0.2.16 immutable release; compatibility-only for already-bound work.
    BOOTSTRAP_THIRD_RELEASE_SOURCE_COMMIT,
    # Previous Bootstrap v0.2.15 release commit; compatibility-only for already-bound work.
    "ce6a95f57bb04c658e725558e0dcfad3318d522d",
    # Previous Bootstrap v0.2.15 functional source snapshot; compatibility-only for already-bound work.
    "069145619687583c7f3bf0143cf6dc9c0007e9d5",
    # Previous Bootstrap v0.2.14 functional source; compatibility-only for already-bound work.
    "b1056ee6f0f9f7af55bd55ea49e5792b4967845e",
    # Previous Bootstrap v0.2.11 immutable stable-release commit; compatibility-only for already-bound work.
    "d6a3224b288fbc5ee1afef74d691b22894589c59",
    "13371ad7e87c9536f518e5b344ea23f3d8a01a6a",
    # Previous Bootstrap v0.2.9 immutable stable-release commit; compatibility-only for already-bound work.
    "a4ce7368e78392e6fb118a5a893864ba653e2762",
    "f915df7610efad69b31a718ff2a5350e41de9617",
    "653aa7f005ee95a56cbf709ace7608cde36ac82a",
    "8d41897a096cb8377b26150914ca40a962114134",
    "2398ec4005e3a87c88fa6e07af683da70174623d",
    "7611a5c81fa3740fc9f0304093738dcd28a6dde4",
    "39b749e51aeef586c893a0ffdf7b48bf69c0f819",
    "855b8b796a7ecb782570266475470bb7037714dc",
    "7cff4fc14c81933641b7f87359b30574382e6f47",
    "84514874908d5c7c8ef37d07a4058dd477c853fe",
    "3a46eef64de7932054916dcfe3acda0c2f6ae392",
    "7bd2cdee2d3b89c762b50ed0cc1c8e611951138f",
    # Previous Bootstrap v0.2.8 immutable stable-release commit; compatibility-only for already-bound work.
    "3e0f4d0ade3872075fd6fc37a27ff02b5dcc9d5e",
    # Previous Bootstrap v0.2.7 immutable stable-release commit; compatibility-only for already-bound work.
    "7004bd60698fdb575a26720dfd09a1871d97d3a5",
    # Previous Bootstrap v0.2.5 immutable release commit; compatibility-only for already-bound work.
    "31d246ebba12330a221ae92edbd27c2a1fa2e53d",
    # Previous Bootstrap v0.2.4 immutable release commit; compatibility-only for already-bound work.
    "76f2b3281fd198b71b26c7bc55b3d3bd3490c86a",
    # Previous Bootstrap v0.2.2 source snapshot; compatibility-only for already-bound work.
    "e395d8b0fc1d78371b4bf6d27788b05575667fe0",
    # Earlier Bootstrap v0.2.1 source snapshot; compatibility-only for already-bound work.
    "e6bae7a2be0bb20ce78536e1da6869564685a3db",
    # Previous Bootstrap 0.2.1 source revisions; compatibility-only for already-bound work.
    "d353cfce18f9e16836dd86541a3119de4c73392a",
    "8d648c91cca290e0b238747093491fce6d87f764",
    # Bootstrap PR #779: current manifest-declared Gateway child path compatibility.
    "e38363c597a69a708dc7bc90bfa69c313297e523",
    # Bootstrap PR #782: RC4-to-RC5 child manifest migration.
    "bff8eb83638b51bce4c0461a912366bf074322fc",
    # Bootstrap PR #793: prior exact final-RC5 consumer template snapshot; compatibility-only.
    "47134b8ad0ead59fcb87e240bb7b8686db746754",
    # Bootstrap 0.2.0-rc.4 candidate; retained as a compatibility-only immutable source.
    "72f917ac2071e26f844f4fe1925f4413095052fc",
    # Bootstrap 0.2.0 stable metadata and RC5 functional snapshots remain compatibility-only.
    "ef7512189ca516b2279925cfe361324f11c33aa6",
    "55535d6d903129dbbea218d9b4f1e005da16bf8f",
    # Previous Bootstrap v0.2.6 immutable stable-release commit; compatibility-only for already-bound work.
    "dd88da09f93df369efea093e99c3cc1a148c1951",
})

# Exact source revisions approved for read-only Preview; never authorize Apply.
BOOTSTRAP_TEMPLATE_PREVIEW_SOURCE_COMMITS = frozenset({
    "7176bfa1abe557fa8dedac64aa273c56201ea761",
})

# These immutable Template Update consumers destructure the complete three-value
# Gateway source contract. Older approved revisions still use the two-value shape.
BOOTSTRAP_TEMPLATE_UPDATE_THREE_VALUE_SOURCE_COMMITS = frozenset({
    BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,
    "7176bfa1abe557fa8dedac64aa273c56201ea761",
    "75fb12ba67215479cb8a706900b64f2b5318c1fc",
    "9e297a267ea102606bc31cdea201d23c57e8c0a8",
    "20bbb2863a341c8cf78095afef59fff6f3b9f6b7",
    "876d8c1164c120be2a3c0fba8c6c67045ab32bc2",
    "052716a23467266e4e081dc3482a72f58100dde3",
    "ff348abf385b83321c51c683806499839613e701",
    "73cb813f298f8d1a7a72ec80e6c1bf401ac341ff",
    "7851d6633de8749b8567cd02bcc12e2fa36025fd",
    "8b6f06de5f2eff53c1d1ed139a394e072af20885",
    "92b040156a49e87f9dce5b8cb03bfb64d4ae9659",
    "6cfed00429b8ee662978b7f9fe3f1369268173db",
    "dfafe3aabcf6e17a655f77eae0b8ecfdede77199",
})


BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS = (
    BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMITS - {BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT}
)


def template_update_idempotency_key(
    target_repository: str,
    source_commit: str,
    destination_base_sha: str,
    plan_digest: str,
    existing_pr_context: dict[str, Any] | None = None,
) -> str:
    payload = {
        "target_repository": target_repository,
        "source_repository": BOOTSTRAP_SOURCE_REPOSITORY,
        "source_commit": source_commit,
        "destination_base_sha": destination_base_sha,
        "plan_digest": plan_digest,
    }
    if existing_pr_context is not None:
        payload["existing_pr_context"] = dict(existing_pr_context)
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return "template-update-v1:" + hashlib.sha256(canonical).hexdigest()


def release_bundle_idempotency_key(repository: str, params: dict[str, Any]) -> str:
    """Bind one release publication to its immutable tag, notes, artifact, and asset manifest."""
    payload = {
        "repository": repository.casefold(),
        "tag_name": params["tag_name"],
        "target_sha": params["target_sha"],
        "body": params["body"],
        "artifact_run_id": params["artifact_run_id"],
        "artifact_name": params["artifact_name"],
        "assets": sorted(
            [
                {
                    "name": item["name"],
                    "content_type": item["content_type"],
                    "artifact_path": item["artifact_path"],
                    "sha256": item["sha256"],
                }
                for item in params["assets"]
            ],
            key=lambda item: item["name"],
        ),
    }
    if "workflow_binding" in params:
        payload["workflow_binding"] = params["workflow_binding"]
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return "release-bundle-v1:" + hashlib.sha256(canonical).hexdigest()


def workflow_dispatch_idempotency_key(request: dict[str, Any]) -> str:
    """Return the canonical semantic identity used by Preview and atomic Apply claims."""
    if not isinstance(request, dict) or request.get("operation") != "workflow.dispatch":
        raise ValueError("workflow.dispatch request is required")
    params = request.get("params")
    target = request.get("target")
    if not isinstance(params, dict) or not isinstance(target, dict):
        raise ValueError("workflow.dispatch target and params must be objects")
    repository = target.get("repository")
    workflow = params.get("workflow")
    ref = params.get("ref")
    inputs = params.get("inputs")
    if not all(isinstance(value, str) and value for value in (repository, workflow, ref)):
        raise ValueError("workflow.dispatch repository, workflow, and ref are required")
    if not isinstance(inputs, dict):
        raise ValueError("workflow.dispatch inputs must be an object")
    explicit = params.get("idempotency_key")
    if isinstance(explicit, str) and explicit:
        return f"workflow.dispatch:explicit:{repository}:{explicit}"
    semantic_request = {
        "target_repository": repository,
        "workflow": workflow,
        "ref": ref,
        "inputs": inputs,
        "request_id_input": params.get("request_id_input"),
        "source_issue_number_input": params.get("source_issue_number_input"),
        "actor_id_input": params.get("actor_id_input"),
        "actor_login_input": params.get("actor_login_input"),
        "installation_id_input": params.get("installation_id_input"),
    }
    canonical = json.dumps(
        semantic_request, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return "workflow.dispatch:derived:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def release_workflow_idempotency_key(repository: str, params: dict[str, Any]) -> str:
    """Bind one end-to-end release to the exact source, workflow, and release metadata."""
    payload = {
        "repository": repository.casefold(),
        "tag_name": params["tag_name"],
        "target_sha": params["target_sha"],
        "tag_message": params["tag_message"],
        "body": params["body"],
        "workflow_path": params["workflow_path"],
        "artifact_name": params["artifact_name"],
    }
    # Preserve pre-existing keys for the default tag input; bind explicit aliases.
    if params.get("tag_input", "tag") != "tag":
        payload["tag_input"] = params["tag_input"]
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return "release-workflow-v1:" + hashlib.sha256(canonical).hexdigest()


def _validate_template_update_existing_pr(value: Any) -> None:
    required = {"pull_request_number", "tracking_issue_number", "head_branch", "head_sha"}
    if not isinstance(value, dict) or set(value) != required:
        raise TaskError("existing_pr must contain exactly pull_request_number, tracking_issue_number, head_branch, and head_sha")
    for field in ("pull_request_number", "tracking_issue_number"):
        if type(value.get(field)) is not int or value[field] <= 0:
            raise TaskError(f"existing_pr.{field} must be a positive integer")
    branch = value.get("head_branch")
    if (
        not isinstance(branch, str)
        or not BRANCH_RE.fullmatch(branch)
        or "//" in branch
        or any(part in {".", ".."} for part in branch.split("/"))
    ):
        raise TaskError("existing_pr.head_branch must be one safe branch name")
    if not isinstance(value.get("head_sha"), str) or not SHA_RE.fullmatch(value["head_sha"]):
        raise TaskError("existing_pr.head_sha must be a full lowercase 40-character SHA")
MAX_BODY_BYTES = 60_000
MAX_PARAM_DEPTH = 8
MAX_GRAPHQL_PAGES = 10
REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")
LABEL_NAME_RE = re.compile(r"^(?=.{1,50}$)[A-Za-z0-9](?:[A-Za-z0-9_.:-]| [A-Za-z0-9_.:-])*$")
BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$")
COLOR_RE = re.compile(r"^[0-9a-fA-F]{6}$")
HEX40_RE = SHA_RE
OBSERVATION_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")

# App permission names map to the inputs accepted by actions/create-github-app-token.
PERMISSION_INPUTS = {
    "actions": "actions",
    "administration": "administration",
    "checks": "checks",
    "contents": "contents",
    "workflows": "workflows",
    "actions_variables": "actions-variables",
    "deployments": "deployments",
    "issues": "issues",
    "metadata": "metadata",
    "organization_projects": "organization-projects",
    "pages": "pages",
    "pull_requests": "pull-requests",
}

@dataclass(frozen=True)
class Operation:
    capability_id: str
    permissions: dict[str, str]
    required: frozenset[str]
    optional: frozenset[str] = frozenset()
    high_risk: bool = False
    graphql: bool = False
    collection: bool = False
    graphql_mutation: bool = False

# The registry is the only public API surface. Callers never submit an HTTP method,
# URL, host, arbitrary GraphQL document, Authorization header, or token.
OPERATIONS: dict[str, Operation] = {
    "bootstrap.adoption": Operation("GH-021", {"administration":"read","contents":"read","issues":"read","pull_requests":"read"}, frozenset({"contract_version","operation","source_commit","profile"}), frozenset({"destination_base_sha","plan_digest","idempotency_key"})),
    "bootstrap.self_adoption": Operation("GH-021", {"contents":"read"}, frozenset({"contract_version","operation","source_commit","candidate_commit"}), frozenset({"destination_base_sha","plan_digest","idempotency_key"})),
    "gateway.instance.qualify": Operation("GH-022", {"metadata":"read"}, frozenset({"instance_config","required_permissions"})),
    "rest.installation.repositories.list": Operation("GH-023", {"metadata":"read"}, frozenset({"owner_id","owner_login","observation_id"})),
    "workflow.dispatch": Operation("GH-001", {"actions":"write","contents":"read"}, frozenset({"workflow","ref","inputs","request_id_input"}), frozenset({"source_issue_number_input","actor_id_input","actor_login_input","installation_id_input","idempotency_key"})),
    "workflow.run.get": Operation("GH-002", {"actions":"read"}, frozenset({"run_id"})),
    "workflow.run.cancel": Operation("GH-002", {"actions":"write"}, frozenset({"run_id"}), high_risk=True),
    "workflow.run.delete_orphaned": Operation("GH-002", {"actions":"write","pull_requests":"read","contents":"read"}, frozenset({"run_id","expected_head_branch","expected_head_sha","source_pull_request_number"}), high_risk=True),
    "rest.labels.list": Operation("GH-003", {"issues":"read"}, frozenset()),
    "rest.request": Operation("GH-003", {}, frozenset({"method", "path"}), frozenset({"query", "body", "expected_policy_sha256", "expected_policy_blob_sha"})),
    "graphql.request": Operation("GH-004", {}, frozenset({"query", "variables", "permissions"}), graphql=True),
    "rest.labels.create": Operation("GH-006", {"issues":"write"}, frozenset({"name","color"}), frozenset({"description"})),
    "rest.labels.update": Operation("GH-006", {"issues":"write"}, frozenset({"name"}), frozenset({"new_name","color","description"})),
    "rest.labels.delete": Operation("GH-006", {"issues":"write"}, frozenset({"name"}), high_risk=True),
    "rest.refs.delete": Operation("GH-005", {"contents":"write","administration":"read","pull_requests":"read","issues":"read","actions":"read"}, frozenset({"ref","expected_sha","expected_default_branch_sha","lifecycle_disposition","lifecycle_evidence"}), frozenset({"confirm_no_linked_issue_work","archive_tag","expected_archive_tag_sha","confirm_unique_content_discard","batch_authorization_issue_number","batch_authorization_sha256","batch_authorization_default_branch","replacement_pr_number","replacement_pr_branch","replacement_pr_head_sha"}), high_risk=True),
    "rest.tags.list": Operation("GH-007", {"contents":"read"}, frozenset()),
    "rest.tags.create": Operation("GH-007", {"contents":"write"}, frozenset({"tag","target_sha","message","idempotency_key"}), frozenset({"tagger_name","tagger_email"}), high_risk=True),
    "rest.tags.delete": Operation("GH-007", {"contents":"write"}, frozenset({"tag","expected_sha"}), high_risk=True),
    "rest.releases.list": Operation("GH-008", {"contents":"read"}, frozenset()),
    "rest.releases.create": Operation("GH-008", {"contents":"write"}, frozenset({"tag_name","name","body","prerelease","idempotency_key"}), frozenset({"draft","target_commitish"}), high_risk=True),
    "rest.releases.create_evidence": Operation("GH-008", {"actions":"read","contents":"write"}, frozenset({"tag_name","target_sha","workflow_path","workflow_run_id","workflow_run_attempt","role","body","idempotency_key"}), frozenset({"preregistration_sha256"}), high_risk=True),
    "rest.releases.update": Operation("GH-008", {"contents":"write"}, frozenset({"release_id"}), frozenset({"name","body","draft","prerelease"}), high_risk=True),
    "rest.releases.publish": Operation("GH-008", {"contents":"write"}, frozenset({"release_id"}), frozenset({"version_file","version_code_file","changelog_file","tag_prefix","tag_suffix"}), high_risk=True),
    "rest.releases.delete": Operation("GH-008", {"contents":"write"}, frozenset({"release_id"}), high_risk=True),
    "rest.releases.asset_upload": Operation("GH-008", {"contents":"write"}, frozenset({"release_id","name","content_type","content_base64"}), high_risk=True),
    "rest.releases.asset_upload_from_artifact": Operation("GH-008", {"actions":"read","contents":"write"}, frozenset({"release_id","name","content_type","artifact_run_id","artifact_name","artifact_path","sha256"}), high_risk=True),
    "rest.releases.publish_bundle": Operation("GH-008", {"actions":"read","contents":"write"}, frozenset({"tag_name","target_sha","body","artifact_run_id","artifact_name","assets","idempotency_key"}), frozenset({"version_file","version_code_file","changelog_file","tag_prefix","tag_suffix","workflow_binding"}), high_risk=True),
    "rest.releases.publish_from_workflow": Operation("GH-008", {"actions":"write","contents":"write"}, frozenset({"tag_name","target_sha","tag_message","body","workflow_path","artifact_name"}), frozenset({"idempotency_key","poll_timeout_seconds","version_file","version_code_file","changelog_file","tag_prefix","tag_suffix","tag_input","retry_of_issue_number"}), high_risk=True),
    "rest.check_runs.list": Operation("GH-009", {"checks":"read"}, frozenset({"sha"})),
    "rest.deployments.list": Operation("GH-010", {"deployments":"read"}, frozenset(), frozenset({"ref","environment","task"})),
    "rest.deployments.create": Operation("GH-010", {"deployments":"write"}, frozenset({"ref","environment","auto_merge","required_contexts"}), frozenset({"task","payload","description","transient_environment","production_environment"}), high_risk=True),
    "rest.deployment_statuses.list": Operation("GH-010", {"deployments":"read"}, frozenset({"deployment_id"})),
    "rest.deployment_statuses.create": Operation("GH-010", {"deployments":"write"}, frozenset({"deployment_id","state"}), frozenset({"description","environment_url","log_url","auto_inactive"}), high_risk=True),
    "rest.deployments.delete": Operation("GH-010", {"deployments":"write"}, frozenset({"deployment_id","expected_sha","expected_environment"}), high_risk=True),
    "rest.deployments.cleanup": Operation("GH-010", {"deployments":"write"}, frozenset({"deployments"}), high_risk=True),
    "rest.repository.metadata.get": Operation("GH-012", {"metadata":"read"}, frozenset()),
    "rest.repository.metadata.update": Operation("GH-012", {"administration":"write"}, frozenset(), frozenset({"description","topics","is_template","homepage"}), high_risk=True),
    "rest.repository.auto_merge.update": Operation("GH-024", {"administration":"write"}, frozenset({"allow_auto_merge"}), frozenset({"delete_branch_on_merge"}), high_risk=True),
    "rest.repository.merge_settings.update": Operation("GH-027", {"administration":"write"}, frozenset(), frozenset({"allow_merge_commit","allow_rebase_merge","allow_squash_merge","delete_branch_on_merge"}), high_risk=True),
    "rest.rate_limit.get": Operation("GH-028", {"metadata":"read"}, frozenset()),
    "rest.pull_requests.auto_merge.enable": Operation("GH-029", {"contents":"write","pull_requests":"write"}, frozenset({"pull_number","expected_head_sha","merge_method"}), high_risk=True),
    "rest.repository.default_branch.update": Operation("GH-026", {"administration":"write"}, frozenset({"expected_current_default_branch","default_branch","expected_target_sha"}), high_risk=True),
    "repository.process_pause.get": Operation("GH-025", {"actions_variables":"read"}, frozenset()),
    "repository.process_pause.set": Operation("GH-025", {"actions_variables":"write"}, frozenset({"value"}), high_risk=True),
    "rest.environments.list": Operation("GH-019", {"actions":"read"}, frozenset()),
    "rest.environments.get": Operation("GH-019", {"actions":"read"}, frozenset({"environment_name"})),
    "rest.environments.create": Operation("GH-019", {"actions":"read","administration":"write"}, frozenset({"environment_name","wait_timer","prevent_self_review","reviewers","deployment_branch_policy","branch_policies","can_admins_bypass"}), high_risk=True),
    "rest.environments.update": Operation("GH-019", {"actions":"read","administration":"write"}, frozenset({"environment_name","expected_updated_at","expected_config_sha256","expected_branch_policies","wait_timer","prevent_self_review","reviewers","deployment_branch_policy","branch_policies","can_admins_bypass"}), high_risk=True),
    "rest.environments.delete": Operation("GH-019", {"actions":"read","administration":"write","deployments":"read","contents":"read"}, frozenset({"environment_name","expected_updated_at","expected_config_sha256","confirm_delete_protection_rules","confirm_delete_environment_secrets"}), high_risk=True),
    "rest.rulesets.list": Operation("GH-013", {"administration":"read"}, frozenset()),
    "rest.rulesets.get": Operation("GH-013", {"administration":"read"}, frozenset({"ruleset_id"})),
    "rest.branch_protection.get": Operation("GH-013", {"administration":"read"}, frozenset({"branch"})),
    "rest.rulesets.create": Operation("GH-014", {"administration":"write"}, frozenset({"ruleset"}), high_risk=True),
    "rest.rulesets.update": Operation("GH-014", {"administration":"write"}, frozenset({"ruleset_id","ruleset"}), high_risk=True),
    "rest.rulesets.delete": Operation("GH-014", {"administration":"write"}, frozenset({"ruleset_id"}), high_risk=True),
    "rest.pull_request.review_comment.create": Operation("GH-016", {"pull_requests":"write"}, frozenset({"pull_number","commit_id","path","line","side","body"}), frozenset({"start_line","start_side"})),
    "rest.pull_requests.update_branch": Operation("GH-020", {"pull_requests":"write","contents":"write","workflows":"write"}, frozenset({"pull_number","expected_head_sha"}), high_risk=True),
    "rest.pull_requests.apply_artifact_patch": Operation("GH-020", {"actions":"read","checks":"read","contents":"write","pull_requests":"read"}, frozenset({"pull_number","expected_head_sha","expected_branch","artifact_id","artifact_run_id","artifact_name","expected_source_run_id","patch_sha256","metadata_sha256","allowed_path_prefix"}), high_risk=True),
    "rest.milestones.list": Operation("GH-017", {"issues":"read"}, frozenset()),
    "rest.milestones.create": Operation("GH-017", {"issues":"write"}, frozenset({"title"}), frozenset({"description","due_on","state"})),
    "rest.milestones.update": Operation("GH-017", {"issues":"write"}, frozenset({"milestone_number"}), frozenset({"title","description","due_on","state"}), high_risk=True),
    "rest.milestones.delete": Operation("GH-017", {"issues":"write"}, frozenset({"milestone_number"}), high_risk=True),
    "graphql.projects.list": Operation("GH-018", {"organization_projects":"read"}, frozenset({"organization"}), frozenset({"first","after"}), graphql=True),
    "graphql.projects.fields": Operation("GH-018", {"organization_projects":"read"}, frozenset({"organization","project_number"}), graphql=True),
    "graphql.projects.add_item": Operation("GH-018", {"organization_projects":"write","issues":"read","pull_requests":"read"}, frozenset({"organization","project_number","content_node_id"}), graphql=True, high_risk=True),
    "graphql.projects.update_field": Operation("GH-018", {"organization_projects":"write"}, frozenset({"organization","project_id","item_id","field_id","value"}), graphql=True, high_risk=True),
    "graphql.projects.remove_item": Operation("GH-018", {"organization_projects":"write"}, frozenset({"organization","project_id","item_id"}), graphql=True, high_risk=True),
}


_GENERIC_REST_ENDPOINTS = (
    ("GET", re.compile(r"^/collaborators/[A-Za-z0-9_.-]+/permission$"), {"metadata": "read"}, False, frozenset(), frozenset()),
    ("GET", re.compile(r"^/immutable-releases$"), {"administration": "read"}, False, frozenset(), frozenset()),
    ("GET", re.compile(r"^/actions/permissions/workflow$"), {"administration": "read"}, False, frozenset(), frozenset()),
    ("PUT", re.compile(r"^/actions/permissions/workflow$"), {"administration": "write"}, False, frozenset({"can_approve_pull_request_reviews"}), frozenset({"can_approve_pull_request_reviews"})),
    ("GET", re.compile(r"^/actions/policies$"), {"administration": "write"}, True, frozenset(), frozenset()),
    ("GET", re.compile(r"^/actions/policies/[1-9][0-9]*$"), {"administration": "write"}, False, frozenset(), frozenset()),
    ("POST", re.compile(r"^/actions/policies$"), {"administration": "write"}, False, frozenset({"name", "enforcement", "conditions", "rules"}), frozenset({"name", "enforcement", "conditions", "rules"})),
    ("PUT", re.compile(r"^/actions/policies/[1-9][0-9]*$"), {"administration": "write"}, False, frozenset({"name", "enforcement", "conditions", "rules"}), frozenset({"name", "enforcement", "conditions", "rules"})),
    ("PUT", re.compile(r"^/immutable-releases$"), {"administration": "write"}, False, frozenset(), frozenset()),
    ("GET", re.compile(r"^/labels$"), {"issues": "read"}, True, frozenset(), frozenset()),
    ("POST", re.compile(r"^/labels$"), {"issues": "write"}, False, frozenset({"name", "color", "description"}), frozenset({"name", "color"})),
    ("GET", re.compile(r"^/labels/[A-Za-z0-9_.-]+$"), {"issues": "read"}, False, frozenset(), frozenset()),
    ("PATCH", re.compile(r"^/labels/[A-Za-z0-9_.-]+$"), {"issues": "write"}, False, frozenset({"new_name", "color", "description"}), frozenset()),
    ("DELETE", re.compile(r"^/labels/[A-Za-z0-9_.-]+$"), {"issues": "write"}, False, frozenset(), frozenset()),
    ("GET", re.compile(r"^/issues$"), {"issues": "read"}, True, frozenset(), frozenset()),
    ("POST", re.compile(r"^/issues$"), {"issues": "write"}, False, frozenset({"title", "body", "assignees", "labels", "milestone"}), frozenset({"title"})),
    ("GET", re.compile(r"^/issues/[1-9][0-9]*$"), {"issues": "read"}, False, frozenset(), frozenset()),
    ("POST", re.compile(r"^/git/refs$"), {"contents": "write"}, False, frozenset({"ref", "sha"}), frozenset({"ref", "sha"})),
    ("PATCH", re.compile(r"^/issues/[1-9][0-9]*$"), {"issues": "write"}, False, frozenset({"title", "body", "state", "state_reason", "assignees", "labels", "milestone"}), frozenset()),
    ("GET", re.compile(r"^/releases$"), {"contents": "read"}, True, frozenset(), frozenset()),
    ("POST", re.compile(r"^/releases$"), {"contents": "write"}, False, frozenset({"tag_name", "name", "body", "draft", "prerelease", "target_commitish"}), frozenset({"tag_name", "name"})),
    ("GET", re.compile(r"^/releases/[1-9][0-9]*$"), {"contents": "read"}, False, frozenset(), frozenset()),
    ("PATCH", re.compile(r"^/releases/[1-9][0-9]*$"), {"contents": "write"}, False, frozenset({"name", "body", "draft", "prerelease"}), frozenset()),
    ("DELETE", re.compile(r"^/releases/[1-9][0-9]*$"), {"contents": "write"}, False, frozenset(), frozenset()),
    ("GET", re.compile(r"^/check-suites/[1-9][0-9]*/check-runs$"), {"checks": "read"}, True, frozenset(), frozenset()),
    ("GET", re.compile(r"^/deployments$"), {"deployments": "read"}, True, frozenset(), frozenset()),
    ("POST", re.compile(r"^/pages$"), {"pages": "write", "administration": "write"}, False, frozenset({"build_type"}), frozenset({"build_type"})),
    ("PUT", re.compile(r"^/pages$"), {"pages": "write", "administration": "write"}, False, frozenset({"build_type", "cname", "https_enforced"}), frozenset({"build_type"})),
    ("GET", re.compile(r"^/deployments/[1-9][0-9]*/statuses$"), {"deployments": "read"}, True, frozenset(), frozenset()),
    ("GET", re.compile(r"^/contents/[A-Za-z0-9._~/-]+$"), {"contents": "read"}, False, frozenset(), frozenset()),
    ("PUT", re.compile(r"^/contents/[A-Za-z0-9._~/-]+$"), {"contents": "write"}, False, frozenset({"message", "content", "sha", "branch", "committer", "author"}), frozenset({"message", "content"})),
)


CANONICAL_BRANCH_NAME_RE = re.compile(
    r"(?:feat|fix|test|docs|refactor|perf|ci|build|chore|audit|quality)/issue-[1-9][0-9]*(?:-recovery-[1-9][0-9]*)?"
)


def _is_canonical_branch_name(name: Any) -> bool:
    return isinstance(name, str) and (name == "main" or CANONICAL_BRANCH_NAME_RE.fullmatch(name) is not None)


def _validate_actions_policy_body(body: Any, *, allow_preserve_existing_scope: bool = False) -> None:
    """Validate exact-scope policies or an explicit preserve-existing-scope update."""
    if not isinstance(body, dict) or set(body) != {"name", "enforcement", "conditions", "rules"}:
        raise TaskError("Actions policy body must contain exactly name, enforcement, conditions, and rules")
    name = body.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 100:
        raise TaskError("Actions policy name must be a non-empty string of at most 100 characters")
    if body.get("enforcement") != "active":
        raise TaskError("Gateway only permits active Actions policy enforcement")
    conditions = body.get("conditions")
    preserve_existing_scope = allow_preserve_existing_scope and conditions == {}
    if not preserve_existing_scope:
        if not isinstance(conditions, dict) or set(conditions) != {"workflow_path"}:
            raise TaskError("Actions policy must be scoped only by workflow_path")
        workflow_path = conditions.get("workflow_path")
        if not isinstance(workflow_path, dict) or set(workflow_path) != {"include", "exclude"}:
            raise TaskError("workflow_path must contain include and exclude arrays")
        include, exclude = workflow_path.get("include"), workflow_path.get("exclude")
        exact_path = re.compile(r"^\.github/workflows/[A-Za-z0-9._-]+\.ya?ml$")
        if (not isinstance(include, list) or not include or len(include) > 20
                or any(not isinstance(path, str) or not exact_path.fullmatch(path) for path in include)
                or len(set(include)) != len(include)):
            raise TaskError("workflow_path.include must contain unique exact workflow file paths")
        if (not isinstance(exclude, list) or len(exclude) > 20
                or any(not isinstance(path, str) or not exact_path.fullmatch(path) for path in exclude)
                or len(set(exclude)) != len(exclude)):
            raise TaskError("workflow_path.exclude must contain unique exact workflow file paths")
        if set(include) & set(exclude):
            raise TaskError("workflow_path cannot both include and exclude the same workflow")
    rules = body.get("rules")
    if not isinstance(rules, list) or not 1 <= len(rules) <= 2:
        raise TaskError("Actions policy must contain one or two supported rules")
    seen = set()
    allowed_events = {
        "branch_protection_rule", "check_run", "check_suite", "create", "delete", "deployment",
        "deployment_status", "discussion", "discussion_comment", "fork", "gollum", "image_version",
        "issue_comment", "issues", "label", "merge_group", "milestone", "page_build", "project",
        "project_card", "project_column", "public", "pull_request", "pull_request_review",
        "pull_request_review_comment", "pull_request_target", "push", "registry_package", "release",
        "repository_dispatch", "schedule", "status", "watch", "workflow_call", "workflow_dispatch",
        "workflow_run",
    }
    for rule in rules:
        if not isinstance(rule, dict) or set(rule) != {"type", "parameters"}:
            raise TaskError("each Actions policy rule must contain exactly type and parameters")
        rule_type, parameters = rule.get("type"), rule.get("parameters")
        if not isinstance(rule_type, str):
            raise TaskError("Actions policy rule type must be a string")
        if rule_type in seen:
            raise TaskError("Actions policy cannot contain duplicate rule types")
        seen.add(rule_type)
        if rule_type == "restrict_action_events":
            if (not isinstance(parameters, dict) or set(parameters) != {"allowed_events"}
                    or not isinstance(parameters.get("allowed_events"), list)
                    or not parameters["allowed_events"]
                    or len(parameters["allowed_events"]) > len(allowed_events)
                    or any(not isinstance(event, str) or event not in allowed_events for event in parameters["allowed_events"])
                    or len(set(parameters["allowed_events"])) != len(parameters["allowed_events"])):
                raise TaskError("restrict_action_events requires a unique non-empty allowlist of supported events")
        elif rule_type == "restrict_actions_actors":
            actors = parameters.get("allowed_actors") if isinstance(parameters, dict) else None
            if (not isinstance(parameters, dict) or set(parameters) != {"allowed_actors"}
                    or not isinstance(actors, list) or not actors or len(actors) > 50):
                raise TaskError("restrict_actions_actors requires a bounded non-empty allowed_actors list")
            seen_actors = set()
            for actor in actors:
                if (not isinstance(actor, dict) or set(actor) != {"id", "type"}
                        or type(actor.get("id")) is not int or actor["id"] <= 0
                        or not isinstance(actor.get("type"), str) or actor.get("type") not in {"User", "Bot", "Team", "BusinessTeam", "EnterpriseTeam", "IntegrationInstallation", "App", "RepositoryRole"}):
                    raise TaskError("allowed_actors entries require a positive ID and supported actor type")
                identity = (actor["type"], actor["id"])
                if identity in seen_actors:
                    raise TaskError("allowed_actors cannot contain duplicate identities")
                seen_actors.add(identity)
        else:
            raise TaskError("Actions policy rule type is not supported by Gateway")


def _resolve_generic_rest(params: dict[str, Any], repository: str) -> Operation:
    method = params.get("method")
    path = params.get("path")
    if not isinstance(method, str) or method not in {"GET", "POST", "PATCH", "PUT", "DELETE"}:
        raise TaskError("generic REST method is not supported")
    if (not isinstance(path, str) or len(path) > 1024 or not path.startswith("/")
            or path.startswith("//") or any(x in path for x in ("%", "?", "#", "\\\\"))
            or not re.fullmatch(r"/[A-Za-z0-9._~/-]+", path)
            or "//" in path or any(part in {".", ".."} for part in path.split("/"))
            or path.lower().startswith("/repos/")):
        raise TaskError("generic REST path must be a canonical repository-relative path")
    match = next((entry for entry in _GENERIC_REST_ENDPOINTS
                  if entry[0] == method and entry[1].fullmatch(path)), None)
    if match is None:
        raise TaskError("generic REST endpoint and method are not in the permission catalog")
    _, _, permissions, collection, body_fields, required_body_fields = match
    if method == "PUT" and path.startswith("/contents/.github/workflows/"):
        permissions = {**permissions, "workflows": "write"}
    query = params.get("query", {})
    if not isinstance(query, dict) or len(query) > 20:
        raise TaskError("generic REST query must be a bounded object")
    for key, value in query.items():
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", key):
            raise TaskError("generic REST query contains an invalid key")
        if re.search(r"(secret|token|password|credential|authorization)", key, re.I):
            raise TaskError("generic REST query must not contain credentials")
        values = value if isinstance(value, list) else [value]
        if len(values) > 100 or any(not isinstance(item, (str, int, bool)) for item in values):
            raise TaskError("generic REST query values must be bounded scalar values")
        if key == "per_page" and (len(values) != 1 or not str(values[0]).isdigit() or int(values[0]) > 100):
            raise TaskError("generic REST per_page must be between 1 and 100")
    body = params.get("body")
    if method in {"POST", "PATCH", "PUT"}:
        if body is None:
            if body_fields or required_body_fields:
                raise TaskError("generic REST body is required for this endpoint")
        elif not isinstance(body, dict) or len(body) > 40 or set(body) - body_fields or required_body_fields - set(body):
            raise TaskError("generic REST body has unsupported or missing endpoint fields")
        if body is not None:
            if path == "/actions/permissions/workflow" and method == "PUT" and type(body.get("can_approve_pull_request_reviews")) is not bool:
                raise TaskError("workflow approval permission must be a boolean")
            if path == "/actions/policies" or re.fullmatch(r"/actions/policies/[1-9][0-9]*", path):
                _validate_actions_policy_body(
                    body,
                    allow_preserve_existing_scope=(
                        method == "PUT"
                        and re.fullmatch(r"/actions/policies/[1-9][0-9]*", path) is not None
                        and "expected_policy_sha256" in params
                    ),
                )
            if "expected_policy_sha256" in params:
                if method != "PUT" or not re.fullmatch(r"/actions/policies/[1-9][0-9]*", path):
                    raise TaskError("expected_policy_sha256 is only valid for an Actions policy update")
                if not isinstance(params["expected_policy_sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", params["expected_policy_sha256"]):
                    raise TaskError("expected_policy_sha256 must be a lowercase SHA-256 digest")
            if method in {"POST", "PUT"} and path == "/pages" and body.get("build_type") != "workflow":
                raise TaskError("Pages site creation and source update are limited to build_type=workflow")
            if method == "PUT" and path == "/pages" and "cname" in body:
                cname = body["cname"]
                if cname is not None and (
                    not isinstance(cname, str)
                    or len(cname) > 253
                    or not re.fullmatch(r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}", cname)
                ):
                    raise TaskError("Pages custom domain must be a valid DNS hostname or null")
            if method == "PUT" and path == "/pages" and "https_enforced" in body and type(body["https_enforced"]) is not bool:
                raise TaskError("Pages https_enforced must be a boolean")
            if method == "POST" and path == "/git/refs":
                if (not isinstance(body.get("ref"), str) or not re.fullmatch(r"refs/heads/[A-Za-z0-9._/-]{1,200}", body["ref"])
                        or any(part in {"", ".", ".."} for part in body["ref"].split("/")[2:])
                        or not isinstance(body.get("sha"), str) or not re.fullmatch(r"[0-9a-f]{40}", body["sha"])):
                    raise TaskError("generic REST ref creation is limited to a named branch and a full 40-character commit SHA")
                branch_name = body["ref"][len("refs/heads/"):]
                if is_target_branch_policy_repository(repository):
                    try:
                        match_target_branch_policy(
                            repository, branch_name, params.get("expected_policy_blob_sha")
                        )
                    except BranchPolicyError as exc:
                        raise TaskError(
                            str(exc),
                            stage="request_validation",
                            field="params.expected_policy_blob_sha",
                            code="BRANCH_POLICY_SOURCE_PIN_REQUIRED",
                        ) from exc
                else:
                    if "expected_policy_blob_sha" in params:
                        raise TaskError(
                            "expected_policy_blob_sha is only valid for a registered target-specific branch policy",
                            stage="request_validation",
                            field="params.expected_policy_blob_sha",
                            code="UNSUPPORTED_BRANCH_POLICY_PIN",
                        )
                    if not _is_canonical_branch_name(branch_name):
                        raise TaskError(
                            "branch name is rejected by the canonical issue-linked naming policy",
                            stage="request_validation", field="params.body.ref", code="BRANCH_NAME_POLICY_REJECTED",
                        )
            if any(re.search(r"(secret|token|password|private.?key|credential|authorization)", key, re.I) for key in body):
                raise TaskError("generic REST body must not contain credentials")
            if len(json.dumps(body, ensure_ascii=False).encode("utf-8")) > 48_000:
                raise TaskError("generic REST body exceeds 48 KB")
    elif body is not None:
        raise TaskError("generic REST body is not allowed for this method")
    required = {"method", "path"}
    optional = {"query", "body"}
    if method == "POST" and path == "/git/refs" and is_target_branch_policy_repository(repository):
        required.add("expected_policy_blob_sha")
    if method == "PUT" and re.fullmatch(r"/actions/policies/[1-9][0-9]*", path):
        required.add("expected_policy_sha256")
    return Operation("GH-003", permissions, frozenset(required),
                     frozenset(optional), high_risk=method != "GET", collection=collection)


GRAPHQL_MUTATION_PERMISSION_CATALOG = {
    # Root-field permission requirements are Gateway transport security, not
    # consumer product policy. Unknown mutation roots fail closed until reviewed.
    "createIssue": {"issues": "write"},
    "createPullRequest": {"pull_requests": "write"},
    "createRef": {"contents": "write"},
}


def _resolve_generic_graphql(params: dict[str, Any], repository: str) -> Operation:
    document = params.get("query")
    variables = params.get("variables")
    permissions = params.get("permissions")
    if not isinstance(document, str) or not document.strip() or len(document.encode("utf-8")) > 32_000:
        raise TaskError("GraphQL document must be non-empty and no larger than 32 KB")
    if '"""' in document:
        raise TaskError("GraphQL block strings are not supported by the safe query validator")
    clean = re.sub(r'"(?:\\.|[^"\\])*"|#[^\n]*', " ", document)
    if re.search(r"\b__(?:schema|type)\b", clean):
        raise TaskError("GraphQL introspection is not enabled")
    tokens = re.findall(r"[A-Za-z_][A-Za-z0-9_]*|[0-9]+|[{}()\[\]]|[@$!:,]", clean)
    if len(tokens) > 1600:
        raise TaskError("GraphQL query exceeds the 1,600-token complexity budget")
    brace_depth = paren_depth = bracket_depth = 0
    max_depth = 0
    top_operations: list[str] = []
    root_fields: list[str] = []
    previous = ""
    for token in tokens:
        if brace_depth == 0 and paren_depth == 0 and token in {"query", "mutation", "subscription", "fragment"}:
            top_operations.append(token)
        if token == "{":
            brace_depth += 1
            max_depth = max(max_depth, brace_depth)
        elif token == "}":
            brace_depth -= 1
            if brace_depth < 0:
                raise TaskError("GraphQL query has unbalanced selection braces")
        elif token == "(":
            paren_depth += 1
        elif token == ")":
            paren_depth -= 1
            if paren_depth < 0:
                raise TaskError("GraphQL query has unbalanced argument parentheses")
        elif token == "[":
            bracket_depth += 1
        elif token == "]":
            bracket_depth -= 1
            if bracket_depth < 0:
                raise TaskError("GraphQL query has unbalanced list brackets")
        elif brace_depth == 1 and paren_depth == 0 and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", token) and previous not in {"@", "$"}:
            root_fields.append(token)
        previous = token
    if brace_depth or paren_depth or bracket_depth or max_depth > 12:
        raise TaskError("GraphQL query has unbalanced delimiters or exceeds the selection-depth limit")
    if len(tokens) < 3 or tokens[1] == "{":
        raise TaskError("GraphQL operation must be named")

    is_query = top_operations == ["query"]
    is_mutation = top_operations == ["mutation"]
    if not (is_query or is_mutation):
        raise TaskError("generic GraphQL accepts exactly one named query or mutation operation")

    if not isinstance(variables, dict) or len(variables) > 100:
        raise TaskError("GraphQL variables must be a bounded object")
    def contains_credential_key(value: Any) -> bool:
        if isinstance(value, dict):
            return any(re.search(r"(secret|token|password|private.?key|credential|authorization)", str(key), re.I)
                       or contains_credential_key(item) for key, item in value.items())
        if isinstance(value, list):
            return any(contains_credential_key(item) for item in value)
        return False
    if contains_credential_key(variables):
        raise TaskError("GraphQL variables must not contain credential-like keys")
    if len(json.dumps(variables, ensure_ascii=False).encode("utf-8")) > 32_000:
        raise TaskError("GraphQL variables exceed 32 KB")

    if is_query:
        if not root_fields or "repository" not in root_fields or any(x not in {"repository", "rateLimit"} for x in root_fields):
            raise TaskError("GraphQL query root must be limited to the target repository and optional rateLimit")
        if not re.search(r"\brepository\s*\(\s*owner\s*:\s*\$owner\s*,\s*name\s*:\s*\$name\s*\)", clean):
            raise TaskError("GraphQL query must bind repository(owner: $owner, name: $name)")
        if re.search(r"\b(nodes|edges)\b", clean) and not re.search(r"\b(first|last)\s*:", clean):
            raise TaskError("GraphQL connections must use first or last pagination")
        page_sizes = [int(match.group(1)) for match in re.finditer(r"\b(?:first|last)\s*:\s*(\d+)", clean)]
        if any(size < 1 or size > 100 for size in page_sizes):
            raise TaskError("GraphQL connection page size must be between 1 and 100")
        variable_page_names = re.findall(r"\b(?:first|last)\s*:\s*\$([A-Za-z_][A-Za-z0-9_]*)", clean)
        if len(page_sizes) + len(variable_page_names) > 3:
            raise TaskError("GraphQL query may contain at most three paginated connections")
        resolved_page_sizes = list(page_sizes)
        for variable_page in variable_page_names:
            page_size = variables.get(variable_page)
            if type(page_size) is not int or page_size < 1 or page_size > 100:
                raise TaskError("GraphQL connection page variables must be integers between 1 and 100")
            resolved_page_sizes.append(page_size)
        estimated_nodes = 1
        for page_size in resolved_page_sizes:
            estimated_nodes *= page_size
            if estimated_nodes > 5000:
                raise TaskError("GraphQL estimated connection fan-out exceeds the 5,000-node budget")
        owner, name = repository.split("/", 1)
        if variables.get("owner") != owner or variables.get("name") != name:
            raise TaskError("GraphQL owner/name variables must exactly match target.repository")
        if not isinstance(permissions, dict) or not permissions or len(permissions) > 8:
            raise TaskError("GraphQL query must declare a bounded read-only permission subset")
        for permission, level in permissions.items():
            if permission not in PERMISSION_INPUTS or permission == "organization_projects" or level != "read":
                raise TaskError("GraphQL generic query permissions must be supported repository-scoped read permissions")
        pagination = params.get("pagination")
        optional = frozenset()
        if pagination is not None:
            if not isinstance(pagination, dict) or set(pagination) != {"connection_path", "after_variable", "first_variable", "max_pages"}:
                raise TaskError("GraphQL pagination must declare connection_path, after_variable, first_variable, and max_pages")
            connection_path = pagination.get("connection_path")
            after_variable = pagination.get("after_variable")
            first_variable = pagination.get("first_variable")
            max_pages = pagination.get("max_pages")
            if (not isinstance(connection_path, list) or not 2 <= len(connection_path) <= 8
                    or connection_path[0] != "repository"
                    or any(not isinstance(part, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", part) for part in connection_path)):
                raise TaskError("GraphQL pagination connection_path must identify a repository connection")
            if (not isinstance(after_variable, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", after_variable)
                    or not isinstance(first_variable, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", first_variable)
                    or after_variable == first_variable):
                raise TaskError("GraphQL pagination variable names are invalid")
            if type(max_pages) is not int or max_pages < 1 or max_pages > MAX_GRAPHQL_PAGES:
                raise TaskError(f"GraphQL pagination max_pages must be between 1 and {MAX_GRAPHQL_PAGES}")
            if type(variables.get(first_variable)) is not int or not 1 <= variables[first_variable] <= 100:
                raise TaskError("GraphQL pagination first variable must be an integer between 1 and 100")
            if after_variable not in variables:
                raise TaskError("GraphQL pagination after variable must be present")
            after_value = variables.get(after_variable)
            if after_value is not None and (not isinstance(after_value, str) or len(after_value) > 1024):
                raise TaskError("GraphQL pagination after variable must be null or a bounded cursor string")
            if (not re.search(r"\bfirst\s*:\s*\$" + re.escape(first_variable) + r"\b", clean)
                    or not re.search(r"\bafter\s*:\s*\$" + re.escape(after_variable) + r"\b", clean)):
                raise TaskError("GraphQL query must use the declared first and after variables")
            if not all(re.search(r"\b" + re.escape(part) + r"\b", clean) for part in connection_path):
                raise TaskError("GraphQL query does not contain the declared connection path")
            if not re.search(r"\bpageInfo\b", clean) or not re.search(r"\bhasNextPage\b", clean) or not re.search(r"\bendCursor\b", clean):
                raise TaskError("GraphQL pagination query must select pageInfo.hasNextPage and pageInfo.endCursor")
            optional = frozenset({"pagination"})
        return Operation("GH-004", dict(permissions), frozenset({"query", "variables", "permissions"}),
                         optional=optional, graphql=True)

    # Mutations must carry the immutable GitHub node ID of the exact target
    # repository. The executor compares it with live repository metadata before
    # creating the App token's GraphQL request. Other resource IDs are rejected
    # so a repository-scoped token cannot be used as a confused-deputy proxy.
    if len(root_fields) != 1:
        raise TaskError("GraphQL mutation must select exactly one root mutation field")
    required_permissions = GRAPHQL_MUTATION_PERMISSION_CATALOG.get(root_fields[0])
    if required_permissions is None:
        raise TaskError("GraphQL mutation root is not in the reviewed permission catalog")
    if not re.search(r"\$repositoryId\s*:\s*ID!?", clean) or not re.search(r"\brepositoryId\s*:\s*\$repositoryId\b", clean):
        raise TaskError("GraphQL mutation must declare and bind input.repositoryId to $repositoryId")
    repository_id = variables.get("repositoryId")
    if not isinstance(repository_id, str) or not repository_id or len(repository_id) > 256:
        raise TaskError("GraphQL mutation requires the target repository node ID variable")
    def contains_unscoped_id(value: Any) -> bool:
        if isinstance(value, dict):
            for key, item in value.items():
                normalized = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(key)).lower()
                if normalized.endswith("_id") and normalized not in {"repository_id", "client_mutation_id"}:
                    return True
                if contains_unscoped_id(item):
                    return True
        elif isinstance(value, list):
            return any(contains_unscoped_id(item) for item in value)
        return False
    if contains_unscoped_id({k: v for k, v in variables.items() if k != "repositoryId"}):
        raise TaskError("GraphQL mutation variables must not contain other resource IDs")
    if root_fields[0] == "createRef":
        ref_name = variables.get("name")
        prefix = "refs/heads/"
        if not isinstance(ref_name, str) or not ref_name.startswith(prefix):
            raise TaskError(
                "GraphQL createRef must create a canonical branch ref under refs/heads/",
                stage="request_validation", field="params.variables.name", code="BRANCH_NAME_POLICY_REJECTED",
            )
        if not _is_canonical_branch_name(ref_name[len(prefix):]):
            raise TaskError(
                "branch name is rejected by the canonical issue-linked naming policy",
                stage="request_validation", field="params.variables.name", code="BRANCH_NAME_POLICY_REJECTED",
            )
    if not isinstance(permissions, dict) or permissions != required_permissions:
        raise TaskError(f"GraphQL mutation {root_fields[0]} requires exactly {required_permissions}")
    return Operation("GH-004", dict(required_permissions), frozenset({"query", "variables", "permissions"}),
                     high_risk=True, graphql=True, graphql_mutation=True)

# Capability-to-operation coverage is explicit so a new API family cannot silently
# disappear from the implementation registry.
CAPABILITY_TRANSPORTS = {
    "GH-001": ("workflow.dispatch",),
    "GH-002": ("workflow.run.get", "workflow.run.cancel", "workflow.run.delete_orphaned"),
    "GH-003": ("rest.request",),
    "GH-004": ("graphql.request",),
    "GH-005": ("rest.refs.delete",),
    "GH-006": ("rest.labels.list", "rest.labels.create", "rest.labels.update", "rest.labels.delete"),
    "GH-007": ("rest.tags.list", "rest.tags.create", "rest.tags.delete"),
    "GH-008": tuple(name for name in OPERATIONS if name.startswith("rest.releases.")),
    "GH-009": ("rest.check_runs.list",),
    "GH-010": ("rest.deployments.list", "rest.deployments.create", "rest.deployment_statuses.list", "rest.deployment_statuses.create", "rest.deployments.delete", "rest.deployments.cleanup"),
    "GH-012": ("rest.repository.metadata.get", "rest.repository.metadata.update"),
    "GH-019": ("rest.environments.list", "rest.environments.get", "rest.environments.create", "rest.environments.update", "rest.environments.delete"),
    "GH-013": ("rest.rulesets.list", "rest.rulesets.get", "rest.branch_protection.get"),
    "GH-014": ("rest.rulesets.create", "rest.rulesets.update", "rest.rulesets.delete"),
    "GH-016": ("rest.pull_request.review_comment.create",),
    "GH-017": tuple(name for name in OPERATIONS if name.startswith("rest.milestones.")),
    "GH-018": tuple(name for name in OPERATIONS if name.startswith("graphql.projects.")),
    "GH-020": ("rest.pull_requests.update_branch", "rest.pull_requests.apply_artifact_patch"),
    "GH-021": ("bootstrap.adoption", "bootstrap.self_adoption"),
    "GH-022": ("gateway.instance.qualify",),
    "GH-023": ("rest.installation.repositories.list",),
    "GH-024": ("rest.repository.auto_merge.update",),
    "GH-025": ("repository.process_pause.get", "repository.process_pause.set"),
    "GH-026": ("rest.repository.default_branch.update",),
    "GH-027": ("rest.repository.merge_settings.update",),
    "GH-028": ("rest.rate_limit.get",),
    "GH-029": ("rest.pull_requests.auto_merge.enable",),
}

@dataclass(frozen=True)
class GatewayRequest:
    request_id: str
    operation: str
    repository: str
    params: dict[str, Any]
    spec: Operation

    @property
    def permissions(self) -> dict[str, str]:
        if self.operation in {"bootstrap.adoption", "bootstrap.self_adoption"}:
            return required_permissions_for_request(self)
        return dict(self.spec.permissions)

def _check_json_depth(value: Any, depth: int = 0) -> None:
    if depth > MAX_PARAM_DEPTH:
        raise TaskError("request parameters exceed maximum nesting depth")
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or len(key) > 128:
                raise TaskError("parameter keys must be short strings")
            _check_json_depth(item, depth + 1)
    elif isinstance(value, list):
        if len(value) > 1000:
            raise TaskError("parameter arrays exceed the maximum size")
        for item in value:
            _check_json_depth(item, depth + 1)
    elif isinstance(value, str) and len(value.encode("utf-8")) > 48_000:
        raise TaskError("a string parameter exceeds the maximum size")
    elif not (value is None or isinstance(value, (str, int, float, bool))):
        raise TaskError("unsupported JSON value")

def _valid_git_tag_name(tag: Any) -> bool:
    """Validate a tag name as a Git ref below refs/tags/."""
    if not isinstance(tag, str) or not tag or len(tag.encode("utf-8")) > 255 or tag == "@":
        return False
    if tag.startswith("/") or tag.endswith("/") or "//" in tag or ".." in tag or "@{" in tag:
        return False
    if any(ord(char) <= 0x20 or ord(char) == 0x7f or char in ("~", "^", ":", "?", "*", "[", chr(92)) for char in tag):
        return False
    for component in tag.split("/"):
        if not component or component.startswith(".") or component.endswith("."):
            return False
        if component.lower().endswith(".lock"):
            return False
    return True


def _validate_observation_id(value: Any) -> None:
    """Validate the GH-023 operation identifier without changing other ID contracts."""
    field = "params.observation_id"
    if not isinstance(value, str) or not value:
        raise TaskError(
            "Must be a non-empty string of 1-128 ASCII letters, digits, dot, underscore, colon, or hyphen",
            stage="request_validation", field=field, code="INVALID_IDENTIFIER_FORMAT",
        )
    if OBSERVATION_ID_RE.fullmatch(value):
        return
    unsupported = next((char for char in value if not (char.isascii() and (char.isalnum() or char in "._:-"))), None)
    if unsupported is not None:
        display = "space" if unsupported.isspace() else unsupported
        message = f"Contains unsupported character: {display}"
    else:
        message = "Must contain 1-128 ASCII letters, digits, dot, underscore, colon, or hyphen"
    raise TaskError(message, stage="request_validation", field=field, code="INVALID_IDENTIFIER_FORMAT")



def _validate_openstrategist_preflight_context(raw: Any, request_id: str) -> None:
    if not isinstance(raw, str) or len(raw) > 16_000:
        raise TaskError("OpenStrategist execution context must be a string no larger than 16 KB",
                        stage="request_validation", field="params.inputs.execution_context_json",
                        code="INVALID_FIELD_VALUE")
    try:
        context = json.loads(raw)
    except json.JSONDecodeError:
        raise TaskError("OpenStrategist execution context must be valid JSON",
                        stage="request_validation", field="params.inputs.execution_context_json",
                        code="INVALID_FIELD_VALUE") from None
    required = {
        "proposal_id", "project_id", "workflow", "ref", "workflow_inputs",
        "gateway_request_id", "request_id", "idempotency_key", "source_sha",
        "base_sha", "changed_paths", "input_evidence_ids", "hypothesis_ids",
        "measurement_contracts",
    }
    if not isinstance(context, dict) or set(context) != required:
        raise TaskError("OpenStrategist execution context has an invalid field set",
                        stage="request_validation", field="params.inputs.execution_context_json",
                        code="INVALID_FIELD_VALUE")
    if (
        context.get("workflow") not in {
            ".github/workflows/openstrategist-evidence-processing.yml",
            ".github/workflows/collect-github-evidence.yml",
        }
        or context.get("ref") != "main"
        or context.get("gateway_request_id") != request_id
        or context.get("request_id") != request_id
        or context.get("idempotency_key") != request_id
        or not re.fullmatch(r"decision-proposal:sha256:[0-9a-f]{64}", str(context.get("proposal_id", "")))
        or not re.fullmatch(r"project-[a-z0-9-]{1,96}", str(context.get("project_id", "")))
        or not re.fullmatch(r"[0-9a-f]{40}", str(context.get("source_sha", "")))
        or not re.fullmatch(r"[0-9a-f]{40}", str(context.get("base_sha", "")))
    ):
        raise TaskError("OpenStrategist execution context is not bound to the exact protected workflow and request",
                        stage="request_validation", field="params.inputs.execution_context_json",
                        code="INVALID_FIELD_VALUE")
    workflow_inputs = context.get("workflow_inputs")
    if not isinstance(workflow_inputs, dict) or any(
        not isinstance(key, str) or not isinstance(value, str)
        for key, value in workflow_inputs.items()
    ):
        raise TaskError("OpenStrategist workflow inputs must be string-valued",
                        stage="request_validation", field="params.inputs.execution_context_json",
                        code="INVALID_FIELD_VALUE")
    if context["workflow"] == ".github/workflows/openstrategist-evidence-processing.yml":
        if (
            set(workflow_inputs) != {
                "process_repository_corpus", "persist_ledger",
                "persist_decision_proposals", "verification_nonce",
            }
            or workflow_inputs.get("process_repository_corpus") != "true"
            or workflow_inputs.get("persist_ledger") != "false"
            or workflow_inputs.get("persist_decision_proposals") != "false"
            or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", workflow_inputs.get("verification_nonce", ""))
        ):
            raise TaskError("OpenStrategist preflight may dispatch only the bounded read-only falsification inputs",
                            stage="request_validation", field="params.inputs.execution_context_json",
                            code="INVALID_FIELD_VALUE")
    else:
        if (
            set(workflow_inputs) != {"mapping_path", "max_pages_per_endpoint"}
            or workflow_inputs.get("mapping_path") != "data/projects/collector-map.json"
            or not re.fullmatch(r"(?:[1-9]|10)", workflow_inputs.get("max_pages_per_endpoint", ""))
        ):
            raise TaskError("OpenStrategist preflight may dispatch only the bounded read-only evidence collector inputs",
                            stage="request_validation", field="params.inputs.execution_context_json",
                            code="INVALID_FIELD_VALUE")
    for field, limit in (("changed_paths", 100), ("input_evidence_ids", 100), ("hypothesis_ids", 20),
                         ("measurement_contracts", 10)):
        value = context.get(field)
        if not isinstance(value, list) or not value or len(value) > limit:
            raise TaskError(f"OpenStrategist execution context field {field} is invalid",
                            stage="request_validation", field="params.inputs.execution_context_json",
                            code="INVALID_FIELD_VALUE")
    if any(not isinstance(path, str) or not path or path.startswith("/") or "\\" in path
           or any(part in {"", ".", ".."} for part in path.split("/"))
           for path in context["changed_paths"]):
        raise TaskError("OpenStrategist changed_paths must be safe relative repository paths",
                        stage="request_validation", field="params.inputs.execution_context_json",
                        code="INVALID_FIELD_VALUE")
    if any(not isinstance(value, str) or len(value) > 256 for value in
           context["input_evidence_ids"] + context["hypothesis_ids"]):
        raise TaskError("OpenStrategist evidence and hypothesis IDs must be bounded strings",
                        stage="request_validation", field="params.inputs.execution_context_json",
                        code="INVALID_FIELD_VALUE")
    if any(not isinstance(contract, dict) for contract in context["measurement_contracts"]):
        raise TaskError("OpenStrategist measurement contracts must be JSON objects",
                        stage="request_validation", field="params.inputs.execution_context_json",
                        code="INVALID_FIELD_VALUE")

    def contains_sensitive_material(value: Any) -> bool:
        if isinstance(value, dict):
            for key, item in value.items():
                if re.search(r"(secret|token|password|private.?key|credential)", str(key), re.I):
                    return True
                if contains_sensitive_material(item):
                    return True
        elif isinstance(value, list):
            return any(contains_sensitive_material(item) for item in value)
        elif isinstance(value, str):
            if re.search(r"(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)", value):
                return True
        return False

    if contains_sensitive_material(context):
        raise TaskError("OpenStrategist execution context must not contain credentials or secrets",
                        stage="request_validation", field="params.inputs.execution_context_json",
                        code="INVALID_FIELD_VALUE")


def parse_request(body: str) -> GatewayRequest:
    if not isinstance(body, str) or len(body.encode("utf-8")) > MAX_BODY_BYTES:
        raise TaskError("Gateway request must be text no larger than 60 KB")
    lines = body.splitlines()
    if not lines or lines[0].strip() != MARKER:
        raise TaskError(f"missing exact {MARKER} marker")
    try:
        data = strict_json_loads("\n".join(lines[1:]).strip())
    except (json.JSONDecodeError, TypeError) as exc:
        raise TaskError("request must be valid JSON without duplicate keys") from exc
    if not isinstance(data, dict) or set(data) != {"schema_version","request_id","operation","target","params"}:
        raise TaskError("request must contain exactly schema_version, request_id, operation, target, and params")
    if type(data["schema_version"]) is not int or data["schema_version"] != 1:
        raise TaskError("unsupported schema_version")
    rid, operation = data["request_id"], data["operation"]
    if not isinstance(rid, str) or not REQUEST_ID_RE.fullmatch(rid):
        raise TaskError("invalid request_id")
    if not isinstance(operation, str) or operation not in OPERATIONS:
        raise TaskError("unsupported operation")
    target = data["target"]
    if not isinstance(target, dict) or set(target) != {"repository"}:
        raise TaskError("target must contain exactly one repository field")
    repository = target["repository"]
    if not isinstance(repository, str) or not REPOSITORY_RE.fullmatch(repository):
        raise TaskError("target.repository must be owner/name")
    params = data["params"]
    if not isinstance(params, dict):
        raise TaskError("params must be a JSON object")
    _check_json_depth(params)
    if operation == "workflow.run.delete_orphaned":
        run_id = params.get("run_id")
        if type(run_id) is not int or run_id <= 0:
            raise TaskError("run_id must be a positive integer")
        branch = params.get("expected_head_branch")
        if not isinstance(branch, str) or not _valid_git_tag_name(branch) or branch == "main":
            raise TaskError("expected_head_branch must be a safe non-default Git ref name")
        expected_sha = params.get("expected_head_sha")
        if not isinstance(expected_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", expected_sha):
            raise TaskError("expected_head_sha must be a full lowercase 40-character commit SHA")
        source_pr = params.get("source_pull_request_number")
        if type(source_pr) is not int or source_pr <= 0:
            raise TaskError("source_pull_request_number must be a positive integer")
    if operation == "rest.pull_requests.auto_merge.enable":
        pull_number = params.get("pull_number")
        if type(pull_number) is not int or pull_number <= 0:
            raise TaskError("pull_number must be a positive integer")
        expected_head_sha = params.get("expected_head_sha")
        if not isinstance(expected_head_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", expected_head_sha):
            raise TaskError("expected_head_sha must be a full lowercase 40-character commit SHA")
        merge_method = params.get("merge_method")
        if not isinstance(merge_method, str) or merge_method not in {"merge", "squash", "rebase"}:
            raise TaskError("merge_method must be merge, squash, or rebase")
    if operation == "rest.repository.auto_merge.update":
        if type(params.get("allow_auto_merge")) is not bool:
            raise TaskError("allow_auto_merge must be a boolean")
        if "delete_branch_on_merge" in params and type(params.get("delete_branch_on_merge")) is not bool:
            raise TaskError("delete_branch_on_merge must be a boolean")
    if operation == "rest.repository.merge_settings.update":
        allowed_merge_settings = {"allow_merge_commit","allow_rebase_merge","allow_squash_merge","delete_branch_on_merge"}
        if not params or not set(params).issubset(allowed_merge_settings):
            raise TaskError("merge settings update requires at least one allowlisted setting")
        for field, value in params.items():
            if type(value) is not bool:
                raise TaskError(f"{field} must be a boolean")
    if operation == "rest.repository.default_branch.update":
        for field in ("expected_current_default_branch", "default_branch"):
            branch = params.get(field)
            if (
                not isinstance(branch, str)
                or not BRANCH_RE.fullmatch(branch)
                or branch.startswith("/")
                or branch.startswith("refs/")
                or branch.endswith("/")
                or branch.endswith(".")
                or "//" in branch
                or ".." in branch
                or any(part in {".", ".."} for part in branch.split("/"))
                or any(part.endswith(".") or part.endswith(".lock") for part in branch.split("/"))
            ):
                raise TaskError(f"{field} must be a safe existing Git branch name")
        expected_target_sha = params.get("expected_target_sha")
        if not isinstance(expected_target_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", expected_target_sha):
            raise TaskError("expected_target_sha must be a full lowercase 40-character commit SHA")
    if operation == "repository.process_pause.set" and type(params.get("value")) is not bool:
        raise TaskError("process pause value must be a boolean")
    if operation == "gateway.instance.qualify":
        if set(params) != {"instance_config", "required_permissions"}:
            raise TaskError("Gateway instance qualification accepts only instance_config and required_permissions")
        config = params.get("instance_config")
        config_fields = {
            "schema_version", "gateway_repository", "gateway_repository_id",
            "gateway_app_id", "gateway_ref", "gateway_visibility", "gateway_skill_version",
        }
        if not isinstance(config, dict) or set(config) != config_fields:
            raise TaskError("instance_config must contain the complete versioned Gateway identity fields")
        if type(config.get("schema_version")) is not int or config["schema_version"] != 1:
            raise TaskError("unsupported Gateway instance configuration version")
        if not isinstance(config.get("gateway_repository"), str) or not REPOSITORY_RE.fullmatch(config["gateway_repository"]):
            raise TaskError("gateway_repository must be an explicit owner/repository locator")
        for key in ("gateway_repository_id", "gateway_app_id"):
            if type(config.get(key)) is not int or config[key] <= 0:
                raise TaskError(f"{key} must be a positive numeric GitHub identity")
        if not isinstance(config.get("gateway_ref"), str) or not SHA_RE.fullmatch(config["gateway_ref"]):
            raise TaskError("gateway_ref must be a full lowercase 40-character commit SHA")
        if config.get("gateway_visibility") not in {"public", "private", "internal"}:
            raise TaskError("gateway_visibility must be public, private, or internal")
        if not isinstance(config.get("gateway_skill_version"), str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9.-]+)?", config["gateway_skill_version"]):
            raise TaskError("gateway_skill_version must be an explicit semantic version")
        required = params.get("required_permissions")
        if not isinstance(required, dict) or not required or len(required) > len(PERMISSION_INPUTS):
            raise TaskError("required_permissions must be a non-empty bounded permission map")
        for permission, access in required.items():
            if permission not in PERMISSION_INPUTS or permission == "metadata" or access not in {"read", "write"}:
                raise TaskError("required_permissions contains an unsupported permission or access level")
    if operation == "bootstrap.adoption":
        if type(params.get("contract_version")) is not int or params["contract_version"] != 1:
            raise TaskError("unsupported Bootstrap adoption contract version")
        mode = params.get("operation")
        if mode in {"template_update_preview", "template_update_apply"}:
            allowed_source_commits = BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMITS
            if mode == "template_update_preview":
                allowed_source_commits = (
                    BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMITS | BOOTSTRAP_TEMPLATE_PREVIEW_SOURCE_COMMITS
                )
            if params.get("source_commit") not in allowed_source_commits:
                raise TaskError("source_commit must match the Gateway-approved immutable Template Update source revision for this mode")
            existing_pr = params.get("existing_pr")
            if existing_pr is not None:
                _validate_template_update_existing_pr(existing_pr)
            if (
                mode == "template_update_preview"
                and params["source_commit"] in BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS
                and existing_pr is None
            ):
                raise TaskError(
                    "compatibility-only Template Update sources require an exact existing_pr binding; "
                    "new Preview requests without an existing PR must use the stable primary source"
                )
            if mode == "template_update_preview":
                allowed = {"contract_version", "operation", "source_commit"}
                if set(params) not in (allowed, allowed | {"existing_pr"}):
                    raise TaskError("Template Update Preview accepts only its contract fields and optional existing_pr binding")
            else:
                required = {"contract_version", "operation", "source_commit", "destination_base_sha", "plan_digest", "idempotency_key"}
                allowed = {frozenset(required), frozenset(required | {"existing_pr"}),
                           frozenset(required | {"retry_of_issue_number"}),
                           frozenset(required | {"existing_pr", "retry_of_issue_number"})}
                if frozenset(params) not in allowed:
                    raise TaskError("Template Update Apply requires the exact Preview base SHA, plan digest, idempotency key, and optional existing_pr or retry predecessor binding")
                retry_of_issue_number = params.get("retry_of_issue_number")
                if retry_of_issue_number is not None and (type(retry_of_issue_number) is not int or retry_of_issue_number <= 0):
                    raise TaskError("retry_of_issue_number must be a positive predecessor Issue number")
                if not isinstance(params.get("destination_base_sha"), str) or not re.fullmatch(r"[0-9a-f]{40}", params["destination_base_sha"]):
                    raise TaskError("destination_base_sha must be a full lowercase 40-character SHA")
                if not isinstance(params.get("plan_digest"), str) or not re.fullmatch(r"[0-9a-f]{64}", params["plan_digest"]):
                    raise TaskError("plan_digest must be a full lowercase SHA-256 digest")
                expected_key = template_update_idempotency_key(
                    repository, params["source_commit"], params["destination_base_sha"],
                    params["plan_digest"], existing_pr,
                )
                if params.get("idempotency_key") != expected_key:
                    raise TaskError("idempotency_key does not match the exact target/source/base/digest/existing-PR payload")
        elif mode == "repository_admin_record":
            allowed = {"contract_version", "operation", "source_commit", "merged_pr_number", "merge_sha",
                       "destination_base_sha", "audit_issue_number", "audit_request_id", "audit_idempotency_key",
                       "idempotency_key", "tracking_issue_number", "gh024_issue_number", "authorization_issue_number"}
            required = allowed - {"tracking_issue_number", "gh024_issue_number", "authorization_issue_number"}
            if set(params) - allowed or required - set(params):
                raise TaskError("Repository administration record requires the exact source, target base, merged PR, and terminal audit binding")
            if params.get("source_commit") != BOOTSTRAP_REPOSITORY_ADMIN_SOURCE_COMMIT:
                raise TaskError("source_commit must match the Gateway-approved immutable Bootstrap evidence-recorder revision")
            for field in ("merge_sha", "destination_base_sha"):
                if not isinstance(params.get(field), str) or not re.fullmatch(r"[0-9a-f]{40}", params[field]):
                    raise TaskError(f"{field} must be a full lowercase 40-character SHA")
            for field in ("merged_pr_number", "audit_issue_number"):
                if type(params.get(field)) is not int or params[field] <= 0:
                    raise TaskError(f"{field} must be a positive integer")
            if "tracking_issue_number" in params and (type(params["tracking_issue_number"]) is not int or params["tracking_issue_number"] <= 0):
                raise TaskError("tracking_issue_number must be a positive integer")
            gh024_fields = {"gh024_issue_number", "authorization_issue_number"}
            if bool(gh024_fields & set(params)) and not gh024_fields.issubset(params):
                raise TaskError("GH-024 evidence requires both its request Issue and explicit authorization Issue")
            if gh024_fields.issubset(params):
                if any(type(params[field]) is not int or params[field] <= 0 for field in gh024_fields):
                    raise TaskError("GH-024 request and authorization Issue numbers must be positive integers")
                if params["gh024_issue_number"] != params["authorization_issue_number"]:
                    raise TaskError("the GH-024 request Issue must itself be the explicit administrator authorization Issue")
            if not isinstance(params.get("audit_request_id"), str) or not REQUEST_ID_RE.fullmatch(params["audit_request_id"]):
                raise TaskError("audit_request_id must be a valid Gateway request ID")
            if not isinstance(params.get("audit_idempotency_key"), str) or not re.fullmatch(r"[0-9a-f]{64}", params["audit_idempotency_key"]):
                raise TaskError("audit_idempotency_key must be a full lowercase SHA-256 digest")
            expected_record_key = "repository-admin-record-v1:" + hashlib.sha256(
                (repository.casefold() + "|" + params["merge_sha"] + "|" + params["audit_idempotency_key"] + "|" + rid).encode("utf-8")
            ).hexdigest()
            if params.get("idempotency_key") != expected_record_key:
                raise TaskError("idempotency_key must bind the exact target, merge SHA, and terminal audit key")
        elif mode == "repository_admin_audit":
            if set(params) != {"contract_version", "operation", "merged_pr_number", "merge_sha"}:
                raise TaskError("Repository administration audit requires only contract_version, operation, merged_pr_number, and merge_sha")
            if type(params.get("merged_pr_number")) is not int or params["merged_pr_number"] <= 0:
                raise TaskError("merged_pr_number must be a positive integer")
            if not isinstance(params.get("merge_sha"), str) or not re.fullmatch(r"[0-9a-f]{40}", params["merge_sha"]):
                raise TaskError("merge_sha must be a full lowercase 40-character SHA")
        else:
            if mode not in {"preview", "apply"}:
                raise TaskError("Bootstrap adoption operation must be preview or apply")
            if params.get("profile") != "standard-agent":
                raise TaskError("unsupported Bootstrap adoption profile")
            source_commit = params.get("source_commit")
            if mode == "preview":
                if source_commit != BOOTSTRAP_SOURCE_COMMIT:
                    raise TaskError("new initial-adoption Preview must use the immutable Bootstrap v1.2.1 release commit")
            elif source_commit not in BOOTSTRAP_INITIAL_ADOPTION_APPLY_SOURCE_COMMITS:
                raise TaskError("initial-adoption Apply source must be the current release or an exact prior release retained for an already-bound plan")
            if mode == "preview":
                if set(params) != {"contract_version","operation","source_commit","profile"}:
                    raise TaskError("Preview accepts only contract_version, operation, source_commit, and profile")
            else:
                if set(params) != {"contract_version","operation","source_commit","profile","destination_base_sha","plan_digest","idempotency_key"}:
                    raise TaskError("Apply requires the exact Preview base SHA, plan digest, and idempotency key")
                if not isinstance(params.get("destination_base_sha"), str) or not re.fullmatch(r"[0-9a-f]{40}", params["destination_base_sha"]):
                    raise TaskError("destination_base_sha must be a full lowercase 40-character SHA")
                if not isinstance(params.get("plan_digest"), str) or not re.fullmatch(r"[0-9a-f]{64}", params["plan_digest"]):
                    raise TaskError("plan_digest must be a full lowercase SHA-256 digest")
                if not isinstance(params.get("idempotency_key"), str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{7,127}", params["idempotency_key"]):
                    raise TaskError("idempotency_key must be 8-128 safe characters")
    if operation == "bootstrap.self_adoption":
        if repository.lower() != BOOTSTRAP_SOURCE_REPOSITORY.lower():
            raise TaskError("bootstrap.self_adoption is restricted to the canonical Bootstrap repository")
        if type(params.get("contract_version")) is not int or params["contract_version"] != 1:
            raise TaskError("unsupported Bootstrap self-adoption contract version")
        if params.get("operation") not in {"preview", "apply"}:
            raise TaskError("Bootstrap self-adoption operation must be preview or apply")
        if params.get("source_commit") != BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT:
            raise TaskError("source_commit must match the Gateway-approved immutable self-adoption release commit")
        candidate = params.get("candidate_commit")
        if not isinstance(candidate, str) or not re.fullmatch(r"[0-9a-f]{40}", candidate) or candidate == params["source_commit"]:
            raise TaskError("candidate_commit must be a distinct immutable full commit SHA")
        if params["operation"] == "preview":
            if set(params) != {"contract_version","operation","source_commit","candidate_commit"}:
                raise TaskError("Preview accepts only contract_version, operation, source_commit, and candidate_commit")
        else:
            if set(params) != {"contract_version","operation","source_commit","candidate_commit","destination_base_sha","plan_digest","idempotency_key"}:
                raise TaskError("Apply requires the exact Preview base SHA, plan digest, and idempotency key")
            if not isinstance(params.get("destination_base_sha"), str) or not re.fullmatch(r"[0-9a-f]{40}", params["destination_base_sha"]):
                raise TaskError("destination_base_sha must be a full lowercase 40-character SHA")
            if not isinstance(params.get("plan_digest"), str) or not re.fullmatch(r"[0-9a-f]{64}", params["plan_digest"]):
                raise TaskError("plan_digest must be a full lowercase SHA-256 digest")
            if not isinstance(params.get("idempotency_key"), str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{7,127}", params["idempotency_key"]):
                raise TaskError("idempotency_key must be 8-128 safe characters")
    if operation in {"rest.refs.delete", "rest.deployments.delete"}:
        expected_sha = params.get("expected_sha")
        if not isinstance(expected_sha, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", expected_sha):
            raise TaskError("deletion requires an explicit 40-character expected_sha")
    if operation == "rest.refs.delete":
        authorization_issue = params.get("batch_authorization_issue_number")
        authorization_digest = params.get("batch_authorization_sha256")
        authorization_default_branch = params.get("batch_authorization_default_branch")
        authorization_values = (authorization_issue, authorization_digest, authorization_default_branch)
        if any(value is not None for value in authorization_values) and not all(value is not None for value in authorization_values):
            raise TaskError("batch authorization requires its Issue number, body SHA-256, and reviewed default-branch name")
        if authorization_issue is not None:
            if type(authorization_issue) is not int or authorization_issue <= 0:
                raise TaskError("batch_authorization_issue_number must be a positive integer")
            if not isinstance(authorization_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", authorization_digest):
                raise TaskError("batch_authorization_sha256 must be a full lowercase SHA-256 digest")
            if not isinstance(authorization_default_branch, str) or not re.fullmatch(r"(?!/)(?!.*//)(?!.*\.\.)(?!.*(?:^|/)\.)(?!.*(?:^|/)[^/]*\.lock(?:/|$))(?!.*@\{)(?!.*[/.]$)[A-Za-z0-9][A-Za-z0-9._/-]{0,99}", authorization_default_branch):
                raise TaskError("batch_authorization_default_branch must be a safe reviewed branch name")
        ref = params.get("ref")
        if not isinstance(ref, str) or not re.fullmatch(r"heads/[A-Za-z0-9._/-]{1,240}", ref) or any(part in {"", ".", ".."} for part in ref.split("/")[1:]):
            raise TaskError("branch deletion requires one safe named heads/ ref")
        default_sha = params.get("expected_default_branch_sha")
        if not isinstance(default_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", default_sha):
            raise TaskError("branch deletion requires the inspected default branch's full lowercase SHA")
        disposition = params.get("lifecycle_disposition")
        if disposition not in {"DELETE", "DISCARD"}:
            raise TaskError("branch deletion requires an explicit DELETE or DISCARD lifecycle disposition")
        if "confirm_no_linked_issue_work" in params and params.get("confirm_no_linked_issue_work") is not True:
            raise TaskError("confirm_no_linked_issue_work, when supplied, must be true; Gateway derives dependency safety from live preflight")
        evidence = params.get("lifecycle_evidence")
        if not isinstance(evidence, str) or len(evidence.strip()) < 40 or len(evidence) > 2000:
            raise TaskError("branch deletion requires bounded lifecycle evidence describing the exact preservation/disposition review")
        if (
            params["ref"][len("heads/"):] not in evidence or expected_sha.lower() not in evidence
        ):
            branch_name = params["ref"][len("heads/"):]
            raise TaskError(f"params.lifecycle_evidence must include the exact branch name {branch_name!r} and expected SHA {expected_sha.lower()!r}")
        archive_tag = params.get("archive_tag")
        archive_sha = params.get("expected_archive_tag_sha")
        if (archive_tag is None) != (archive_sha is None):
            raise TaskError("archive_tag and expected_archive_tag_sha must be supplied together")
        if archive_tag is not None:
            if (
                not isinstance(archive_tag, str)
                or not re.fullmatch(r"archive/[A-Za-z0-9._/-]{1,240}", archive_tag)
                or any(part in {"", ".", ".."} for part in archive_tag.split("/")[1:])
            ):
                raise TaskError("archive_tag must be a safe tag name under archive/")
            if not isinstance(archive_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", archive_sha):
                raise TaskError("expected_archive_tag_sha must be a full lowercase 40-character tag-object SHA")
        if disposition == "DISCARD":
            if params.get("confirm_unique_content_discard") is not None and params.get("confirm_unique_content_discard") is not True:
                raise TaskError("confirm_unique_content_discard, when supplied, must be true")
            if archive_tag is not None:
                raise TaskError("DISCARD disposition cannot be combined with archive-tag preservation")
        elif "confirm_unique_content_discard" in params:
            raise TaskError("confirm_unique_content_discard is valid only with lifecycle_disposition=DISCARD")
    if operation == "rest.pull_requests.apply_artifact_patch":
        if type(params.get("pull_number")) is not int or params["pull_number"] <= 0:
            raise TaskError("pull_number must be a positive integer")
        if type(params.get("artifact_id")) is not int or params["artifact_id"] <= 0:
            raise TaskError("artifact_id must be a positive integer")
        if type(params.get("artifact_run_id")) is not int or params["artifact_run_id"] <= 0:
            raise TaskError("artifact_run_id must be a positive integer")
        if type(params.get("expected_source_run_id")) is not int or params["expected_source_run_id"] <= 0:
            raise TaskError("expected_source_run_id must be a positive integer")
        for key in ("expected_head_sha", "patch_sha256", "metadata_sha256"):
            expected_length = 40 if key == "expected_head_sha" else 64
            pattern = "[0-9a-f]{" + str(expected_length) + "}"
            if not isinstance(params.get(key), str) or not re.fullmatch(pattern, params[key]):
                raise TaskError(f"{key} must be a full lowercase hexadecimal digest")
        branch = params.get("expected_branch")
        if (not isinstance(branch, str) or not branch or len(branch) > 255
            or not re.fullmatch(r"[A-Za-z0-9._/-]+", branch)
            or branch.startswith("/") or branch.endswith("/")
            or any(part in {"", ".", ".."} for part in branch.split("/"))
            or branch.endswith(".lock")):
            raise TaskError("expected_branch must be a safe Git branch name")
        prefix_by_pr = {889: "apps/mobile-customer/", 892: "apps/mobile-pro/"}
        if params.get("allowed_path_prefix") != prefix_by_pr.get(params["pull_number"]):
            raise TaskError("allowed_path_prefix does not match the exact target mobile PR")
        expected_artifact_name = f"dart-format-pr-{params['pull_number']}-run-{params['expected_source_run_id']}"
        if params.get("artifact_name") != expected_artifact_name:
            raise TaskError("artifact_name does not match the exact PR and source workflow run")
    if operation == "rest.pull_requests.update_branch":
        if type(params.get("pull_number")) is not int or params["pull_number"] <= 0:
            raise TaskError("pull_number must be a positive integer")
        expected_head_sha = params.get("expected_head_sha")
        if not isinstance(expected_head_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", expected_head_sha):
            raise TaskError("expected_head_sha must be a full lowercase 40-character commit SHA")
    if operation == "rest.installation.repositories.list":
        owner_id = params.get("owner_id")
        owner_login = params.get("owner_login")
        observation_id = params.get("observation_id")
        if type(owner_id) is not int or owner_id <= 0:
            raise TaskError("owner_id must be a positive numeric GitHub user ID")
        if not isinstance(owner_login, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,39}", owner_login):
            raise TaskError("owner_login must be a valid GitHub personal account login")
        if repository.split("/", 1)[0].casefold() != owner_login.casefold():
            raise TaskError("target repository owner must match the requested personal owner")
        _validate_observation_id(observation_id)
        spec = OPERATIONS[operation]
    elif operation == "gateway.instance.qualify":
        spec = Operation("GH-022", {"metadata":"read", **params["required_permissions"]},
                         frozenset({"instance_config", "required_permissions"}))
    elif operation == "bootstrap.adoption":
        mode = params["operation"]
        if mode == "repository_admin_audit":
            spec = Operation(
                "GH-021",
                {"contents": "write", "pull_requests": "read", "administration": "read"},
                frozenset({"contract_version", "operation", "merged_pr_number", "merge_sha"}),
            )
        elif mode == "repository_admin_record":
            record_permissions = {"contents": "write", "pull_requests": "write", "administration": "read"}
            if params.get("tracking_issue_number") is not None:
                record_permissions["issues"] = "read"
            spec = Operation(
                "GH-021",
                record_permissions,
                frozenset({"contract_version", "operation", "source_commit", "merged_pr_number", "merge_sha",
                           "destination_base_sha", "audit_issue_number", "audit_request_id", "audit_idempotency_key",
                           "idempotency_key"}),
                optional=frozenset({"tracking_issue_number", "gh024_issue_number", "authorization_issue_number"}),
            )
        elif mode == "template_update_preview":
            preview_permissions = {"contents": "read"}
            if params.get("existing_pr") is not None:
                preview_permissions.update({"issues": "read", "pull_requests": "read"})
            spec = Operation(
                "GH-021", preview_permissions,
                frozenset({"contract_version", "operation", "source_commit"}),
                optional=frozenset({"existing_pr"}),
            )
        elif mode == "template_update_apply":
            apply_permissions = {"contents": "write", "workflows": "write", "issues": "write", "pull_requests": "write"}
            if params.get("existing_pr") is not None:
                apply_permissions = {"contents": "write", "workflows": "write", "issues": "read", "pull_requests": "read"}
            spec = Operation(
                "GH-021", apply_permissions,
                frozenset({"contract_version", "operation", "source_commit", "destination_base_sha", "plan_digest", "idempotency_key"}),
                optional=frozenset({"existing_pr", "retry_of_issue_number"}), high_risk=True,
            )
        elif mode == "preview":
            spec = Operation("GH-021", {"contents":"read","issues":"read","pull_requests":"read"}, frozenset({"contract_version","operation","source_commit","profile"}))
        else:
            spec = Operation("GH-021", {"contents":"write","workflows":"write","issues":"write","pull_requests":"write"},
                             frozenset({"contract_version","operation","source_commit","profile","destination_base_sha","plan_digest","idempotency_key"}), high_risk=True)
    elif operation == "bootstrap.self_adoption":
        if params["operation"] == "preview":
            spec = Operation("GH-021", {"contents":"read"}, frozenset({"contract_version","operation","source_commit","candidate_commit"}))
        else:
            spec = Operation("GH-021", {"contents":"write","pull_requests":"write"},
                             frozenset({"contract_version","operation","source_commit","candidate_commit","destination_base_sha","plan_digest","idempotency_key"}), high_risk=True)
    elif operation == "rest.request":
        spec = _resolve_generic_rest(params, repository)
    elif operation == "graphql.request":
        spec = _resolve_generic_graphql(params, repository)
    else:
        spec = OPERATIONS[operation]
    keys = set(params)
    allowed = spec.required | spec.optional
    if keys - allowed or spec.required - keys:
        missing = sorted(spec.required - keys)
        extra = sorted(keys - allowed)
        raise TaskError(f"invalid parameters; missing={missing}, unknown={extra}")
    if operation in {"rest.tags.create", "rest.releases.create", "rest.releases.create_evidence"}:
        idempotency_key = params.get("idempotency_key")
        if not isinstance(idempotency_key, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{7,127}", idempotency_key):
            raise TaskError("idempotency_key must be 8-128 safe characters",
                            field="params.idempotency_key", code="INVALID_IDENTIFIER_FORMAT")
    if operation == "rest.releases.create":
        if params.get("name") != params.get("tag_name"):
            raise TaskError("release name must exactly equal tag_name",
                            field="params.name", code="RELEASE_NAME_TAG_MISMATCH")
        if type(params.get("prerelease")) is not bool:
            raise TaskError("prerelease must be an explicit boolean",
                            field="params.prerelease", code="INVALID_FIELD_VALUE")
        if not isinstance(params.get("body"), str) or not params["body"].strip():
            raise TaskError("release body must reference the matching CHANGELOG.md section",
                            field="params.body", code="RELEASE_NOTES_REQUIRED")
    if operation == "workflow.dispatch":
        inputs = params.get("inputs")
        if not isinstance(inputs, dict) or any(not isinstance(key, str) for key in inputs):
            raise TaskError("workflow.dispatch inputs must be an object with string keys")
        if len(inputs) > 25:
            raise TaskError("workflow.dispatch supports at most 25 top-level inputs", field="params.inputs", code="INVALID_FIELD_VALUE")
        try:
            encoded_inputs = json.dumps(inputs, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
        except (TypeError, ValueError):
            raise TaskError("workflow.dispatch inputs must contain JSON scalar values", field="params.inputs", code="INVALID_FIELD_VALUE")
        if len(encoded_inputs) > 65_535:
            raise TaskError("workflow.dispatch inputs exceed GitHub's 65,535-byte payload limit", field="params.inputs", code="INVALID_FIELD_VALUE")
        selectors = ("source_issue_number_input", "actor_id_input", "actor_login_input")
        selected = [name for name in selectors if name in params]
        if selected and len(selected) != len(selectors):
            raise TaskError("authenticated source Issue, actor ID, and actor login input selectors must be supplied together")
        if "installation_id_input" in params and len(selected) != len(selectors):
            raise TaskError("installation_id_input requires authenticated source Issue and actor selectors")
        names = [params["request_id_input"]]
        for selector in (*selectors, "installation_id_input"):
            if selector not in params:
                continue
            name = params[selector]
            if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", name):
                raise TaskError(f"invalid {selector}")
            names.append(name)
        if len(names) != len(set(names)):
            raise TaskError("workflow.dispatch reserved input selectors must be unique")
        if any(name in inputs for name in names):
            raise TaskError("Gateway-injected workflow inputs are reserved and cannot be supplied by the caller")
        for input_name, input_value in inputs.items():
            if not isinstance(input_name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", input_name):
                raise TaskError("workflow.dispatch input name is invalid", field="params.inputs", code="INVALID_FIELD_VALUE")
            if input_value is None or isinstance(input_value, (dict, list)) or not isinstance(input_value, (str, bool, int, float)):
                raise TaskError(f"workflow.dispatch input {input_name} must be a string, boolean, or number", field=f"params.inputs.{input_name}", code="INVALID_FIELD_VALUE")
            if isinstance(input_value, float) and not math.isfinite(input_value):
                raise TaskError(f"workflow.dispatch input {input_name} must be a finite number", field=f"params.inputs.{input_name}", code="INVALID_FIELD_VALUE")
        if "idempotency_key" in params and (not isinstance(params["idempotency_key"], str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{7,127}", params["idempotency_key"])):
            raise TaskError("idempotency_key must be 8-128 safe characters", field="params.idempotency_key", code="INVALID_IDENTIFIER_FORMAT")
    if operation == "rest.repository.metadata.update":
        if not keys:
            raise TaskError("metadata update must include description, topics, and/or is_template")
        if "is_template" in params and type(params["is_template"]) is not bool:
            raise TaskError("is_template must be a boolean")
    if operation in {"rest.environments.get","rest.environments.delete","rest.environments.create","rest.environments.update"}:
        name=params.get("environment_name")
        if not isinstance(name,str) or not name or name in {".",".."} or len(name)>255 or any(ord(c)<32 or ord(c)==127 for c in name):
            raise TaskError("environment_name must be non-empty text of at most 255 characters")
    if operation in {"rest.environments.create","rest.environments.update"}:
        if type(params.get("wait_timer")) is not int or not 0 <= params["wait_timer"] <= 43200:
            raise TaskError("wait_timer must be an integer from 0 to 43200 minutes")
        for field in ("prevent_self_review","can_admins_bypass"):
            if type(params.get(field)) is not bool:
                raise TaskError(f"{field} must be a boolean")
        reviewers=params.get("reviewers")
        if not isinstance(reviewers,list) or len(reviewers)>6:
            raise TaskError("reviewers must be a list of at most six user/team reviewers")
        seen_reviewers=set()
        for reviewer in reviewers:
            if not isinstance(reviewer,dict) or set(reviewer)!={"type","id"} or reviewer.get("type") not in {"User","Team"} or type(reviewer.get("id")) is not int or reviewer["id"]<=0:
                raise TaskError("each reviewer must contain exactly type (User or Team) and a positive numeric id")
            identity=(reviewer["type"],reviewer["id"])
            if identity in seen_reviewers:
                raise TaskError("reviewers must be unique")
            seen_reviewers.add(identity)
        if params["prevent_self_review"] and not reviewers:
            raise TaskError("prevent_self_review requires at least one reviewer")
        policy=params.get("deployment_branch_policy")
        if not isinstance(policy,dict) or set(policy)!={"protected_branches","custom_branch_policies"}:
            raise TaskError("deployment_branch_policy must contain exactly protected_branches and custom_branch_policies")
        if type(policy["protected_branches"]) is not bool or type(policy["custom_branch_policies"]) is not bool or policy["protected_branches"] == policy["custom_branch_policies"]:
            raise TaskError("deployment branch policy must enable exactly one of protected_branches or custom_branch_policies")
        branch_policies=params.get("branch_policies")
        if not isinstance(branch_policies,list) or len(branch_policies)>100:
            raise TaskError("branch_policies must be a list of at most 100 unique branch/tag patterns")
        if bool(branch_policies) != policy["custom_branch_policies"]:
            raise TaskError("branch_policies must be non-empty exactly when custom_branch_policies is true")
        seen_patterns=set()
        for policy_item in branch_policies:
            if not isinstance(policy_item,dict) or set(policy_item)!={"name","type"}:
                raise TaskError("each branch policy must contain exactly name and type")
            pattern=policy_item.get("name")
            if not isinstance(pattern,str) or not re.fullmatch(r"[A-Za-z0-9._/*-]{1,255}",pattern) or pattern.startswith("/"):
                raise TaskError("branch policy name must be a safe branch/tag pattern")
            if policy_item.get("type") not in {"branch","tag"}:
                raise TaskError("branch policy type must be branch or tag")
            if pattern in seen_patterns:
                raise TaskError("branch policy names must be unique")
            seen_patterns.add(pattern)
        if operation == "rest.environments.update":
            updated=params.get("expected_updated_at")
            digest=params.get("expected_config_sha256")
            expected=params.get("expected_branch_policies")
            if not isinstance(updated,str) or not updated or len(updated)>64:
                raise TaskError("expected_updated_at must match the inspected environment")
            if not isinstance(digest,str) or not re.fullmatch(r"[0-9a-f]{64}",digest):
                raise TaskError("expected_config_sha256 must be a full lowercase SHA-256 digest")
            if not isinstance(expected,list) or len(expected)>100 or any(not isinstance(name,str) or not re.fullmatch(r"[A-Za-z0-9._/*-]{1,255}",name) for name in expected) or len(set(expected))!=len(expected):
                raise TaskError("expected_branch_policies must be a unique list of inspected branch/tag patterns")
    if operation == "rest.environments.delete":
        updated=params.get("expected_updated_at")
        digest=params.get("expected_config_sha256")
        if not isinstance(updated,str) or not updated or len(updated)>64:
            raise TaskError("expected_updated_at must match the inspected environment")
        if not isinstance(digest,str) or not re.fullmatch(r"[0-9a-f]{64}",digest):
            raise TaskError("expected_config_sha256 must be a full lowercase SHA-256 digest")
        if params.get("confirm_delete_protection_rules") is not True or params.get("confirm_delete_environment_secrets") is not True:
            raise TaskError("environment deletion requires explicit confirmation that protection rules and environment secrets/variables will be removed")
    if operation == "rest.deployments.create":
        if not isinstance(params.get("ref"),str) or not params["ref"] or len(params["ref"])>255 or params["ref"].startswith("-"):
            raise TaskError("deployment ref must be a non-empty Git ref of at most 255 characters")
        if not isinstance(params.get("environment"),str) or not params["environment"] or len(params["environment"])>255:
            raise TaskError("deployment environment must be a non-empty string of at most 255 characters")
        if type(params.get("auto_merge")) is not bool:
            raise TaskError("auto_merge must be explicitly true or false")
        contexts=params.get("required_contexts")
        if not isinstance(contexts,list) or len(contexts)>100 or any(not isinstance(x,str) or not x or len(x)>255 for x in contexts) or len(set(contexts))!=len(contexts):
            raise TaskError("required_contexts must be a list of up to 100 unique non-empty context names")
        if "description" in params and (not isinstance(params["description"],str) or len(params["description"])>255):
            raise TaskError("deployment description must be at most 255 characters")
        if "task" in params and (not isinstance(params["task"],str) or not params["task"] or len(params["task"])>255):
            raise TaskError("deployment task must be a non-empty string of at most 255 characters")
        if "payload" in params and not isinstance(params["payload"],dict):
            raise TaskError("deployment payload must be a JSON object")
        for key in ("transient_environment","production_environment"):
            if key in params and type(params[key]) is not bool:
                raise TaskError(f"{key} must be boolean")
    if operation == "rest.deployments.cleanup":
        items = params.get("deployments")
        if not isinstance(items,list) or not 1 <= len(items) <= 50:
            raise TaskError("deployments must contain between 1 and 50 exact deployment preconditions")
        seen=set()
        for item in items:
            if not isinstance(item,dict) or set(item)!={"deployment_id","expected_sha","expected_environment"}:
                raise TaskError("each cleanup item must contain only deployment_id, expected_sha, and expected_environment")
            if type(item["deployment_id"]) is not int or item["deployment_id"] <= 0 or item["deployment_id"] in seen:
                raise TaskError("cleanup deployment IDs must be positive unique integers")
            seen.add(item["deployment_id"])
            if not isinstance(item["expected_sha"],str) or not re.fullmatch(r"[0-9a-fA-F]{40}",item["expected_sha"]):
                raise TaskError("each cleanup item requires a full 40-character expected_sha")
            if not isinstance(item["expected_environment"],str) or not item["expected_environment"] or len(item["expected_environment"])>255:
                raise TaskError("each cleanup item requires a bounded expected_environment")
    if operation in {"rest.deployment_statuses.list","rest.deployment_statuses.create","rest.deployments.delete"}:
        deployment_id = params.get("deployment_id")
        if type(deployment_id) is not int or deployment_id <= 0:
            raise TaskError("deployment_id must be a positive integer")
        if operation == "rest.deployment_statuses.create":
            if params.get("state") not in {"queued","in_progress","success","failure","error","inactive"}:
                raise TaskError("deployment status state is invalid")
            if "description" in params and (not isinstance(params["description"],str) or len(params["description"])>140):
                raise TaskError("deployment status description must be at most 140 characters")
            for key in ("environment_url","log_url"):
                if key in params and params[key] is not None and (not isinstance(params[key],str) or len(params[key])>2048 or not params[key].startswith("https://")):
                    raise TaskError(f"{key} must be an HTTPS URL")
            if "auto_inactive" in params and type(params["auto_inactive"]) is not bool:
                raise TaskError("auto_inactive must be boolean")
        if operation == "rest.deployments.delete":
            if not isinstance(params.get("expected_environment"),str) or not params["expected_environment"] or len(params["expected_environment"])>255:
                raise TaskError("expected_environment is required")
    for key, value in params.items():
        if isinstance(value, str) and any(ord(c) < 32 and c not in "\n\t" for c in value):
            raise TaskError(f"parameter {key} contains control characters")
    if operation.startswith("workflow."):
        if "workflow" in params and (not isinstance(params["workflow"], str) or not re.fullmatch(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*", params["workflow"])):
            raise TaskError("workflow must be a filename or numeric workflow ID, not a URL")
        if "ref" in params and (not isinstance(params["ref"], str) or len(params["ref"]) > 255 or params["ref"].startswith("-")):
            raise TaskError("invalid workflow ref")
        if operation == "workflow.dispatch":
            workflow_ref = params.get("ref")
            if (
                not _valid_git_tag_name(workflow_ref)
                or workflow_ref.startswith("refs/")
                or bool(SHA_RE.fullmatch(workflow_ref))
            ):
                raise TaskError(
                    "workflow.dispatch ref must be a safe bare branch or tag name; GitHub does not accept a commit SHA"
                )
        if "request_id_input" in params and (not isinstance(params["request_id_input"],str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}",params["request_id_input"])):
            raise TaskError("request_id_input must be a valid workflow_dispatch input name")
        if "inputs" in params and not isinstance(params["inputs"], dict):
            raise TaskError("workflow inputs must be a JSON object")
        if "inputs" in params and any(re.search(r"(secret|token|password|private.?key|credential)",key,re.I) for key in params["inputs"]):
            raise TaskError("workflow inputs must not carry credentials or secrets")
        openstrategist_preflight = (
            repository == "mojtaba-arvin/openstrategist"
            and params.get("workflow") == ".github/workflows/execution-controller.yml"
        )
        if openstrategist_preflight and set(params.get("inputs", {})) != {"execution_context_json"}:
            raise TaskError("OpenStrategist preflight dispatch requires only execution_context_json")
        if openstrategist_preflight:
            _validate_openstrategist_preflight_context(
                params["inputs"].get("execution_context_json"), rid
            )
        if "inputs" in params and (
            len(params["inputs"]) > 25
            or any(
                not isinstance(key, str)
                or value is None
                or isinstance(value, (dict, list))
                or not isinstance(value, (str, bool, int, float))
                or (isinstance(value, str) and len(value) > (
                    16_000 if openstrategist_preflight and key == "execution_context_json" else 1024
                ))
                or (isinstance(value, float) and not math.isfinite(value))
                for key, value in params["inputs"].items()
            )
        ):
            raise TaskError("workflow inputs must be a bounded map of string, boolean, or number values")
        if "run_id" in params and (type(params["run_id"]) is not int or params["run_id"] <= 0):
            raise TaskError("run_id must be a positive integer")
    if "sha" in params and (not isinstance(params["sha"],str) or not HEX40_RE.fullmatch(params["sha"])):
        raise TaskError("sha must be a full lowercase commit SHA")
    if operation == "rest.tags.delete" and (not isinstance(params.get("expected_sha"),str) or not HEX40_RE.fullmatch(params["expected_sha"])):
        raise TaskError("expected_sha must be a full lowercase commit SHA for tag deletion")
    if "target_sha" in params and (not isinstance(params["target_sha"],str) or not HEX40_RE.fullmatch(params["target_sha"])):
        raise TaskError("target_sha must be a full lowercase commit SHA")
    if "color" in params and (not isinstance(params["color"],str) or not COLOR_RE.fullmatch(params["color"])):
        raise TaskError("color must be six hexadecimal characters")
    label_operation = operation in {"rest.labels.create", "rest.labels.update", "rest.labels.delete"}
    name_pattern = LABEL_NAME_RE if label_operation else NAME_RE
    if "name" in params and (not isinstance(params["name"],str) or not name_pattern.fullmatch(params["name"])):
        raise TaskError("invalid resource name")
    new_name_pattern = LABEL_NAME_RE if operation == "rest.labels.update" else NAME_RE
    if "new_name" in params and (not isinstance(params["new_name"],str) or not new_name_pattern.fullmatch(params["new_name"])):
        raise TaskError("invalid new resource name")
    if "value" in params and isinstance(params["value"],str) and len(params["value"])>48000:
        raise TaskError("value exceeds the maximum size")
    if "content_type" in params and (not isinstance(params["content_type"],str) or not re.fullmatch(r"[A-Za-z0-9.+-]+/[A-Za-z0-9.+-]+",params["content_type"])):
        raise TaskError("invalid content_type")
    if "tag" in params and not _valid_git_tag_name(params["tag"]):
        raise TaskError("invalid Git tag ref name")
    if "branch" in params and (not isinstance(params["branch"],str) or not BRANCH_RE.fullmatch(params["branch"]) or ".." in params["branch"] or "//" in params["branch"]):
        raise TaskError("invalid branch")
    if "organization" in params:
        if not isinstance(params["organization"],str) or not NAME_RE.fullmatch(params["organization"]) or params["organization"].lower() != repository.split("/",1)[0].lower():
            raise TaskError("organization must match the target repository owner")
    if "content_base64" in params and (not isinstance(params["content_base64"],str) or len(params["content_base64"]) > 32_000):
        raise TaskError("asset content must be base64 and no larger than 24 KB")
    if operation == "rest.releases.publish_from_workflow":
        tag_name = params.get("tag_name")
        tag_prefix = params.get("tag_prefix", "v")
        tag_suffix = params.get("tag_suffix", "")
        if (not isinstance(tag_prefix, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", tag_prefix)
                or not isinstance(tag_suffix, str) or not re.fullmatch(r"[A-Za-z0-9._-]{0,63}", tag_suffix)):
            raise TaskError("tag_prefix and tag_suffix must be safe literal Git tag components")
        if (not isinstance(tag_name, str) or not _valid_git_tag_name(tag_name)
                or not tag_name.startswith(tag_prefix) or (tag_suffix and not tag_name.endswith(tag_suffix))):
            raise TaskError("tag_name must match the configured safe immutable release tag prefix and suffix")
        if not isinstance(params.get("target_sha"), str) or not re.fullmatch(r"[0-9a-f]{40}", params["target_sha"]):
            raise TaskError("target_sha must be a full lowercase 40-character commit SHA")
        if not isinstance(params.get("tag_message"), str) or not params["tag_message"].strip() or len(params["tag_message"]) > 2000:
            raise TaskError("tag_message must be bounded and non-empty")
        if not isinstance(params.get("body"), str) or not params["body"].strip() or len(params["body"]) > 60_000:
            raise TaskError("body must contain bounded non-empty release notes")
        workflow_path = params.get("workflow_path")
        if (not isinstance(workflow_path, str) or not re.fullmatch(r"\.github/workflows/[A-Za-z0-9][A-Za-z0-9._-]{0,100}\.ya?ml", workflow_path)):
            raise TaskError("workflow_path must be one exact workflow file under .github/workflows")
        if not isinstance(params.get("artifact_name"), str) or not params["artifact_name"] or len(params["artifact_name"]) > 128:
            raise TaskError("artifact_name must be a bounded non-empty artifact name")
        tag_input = params.get("tag_input", "tag")
        if (
            not isinstance(tag_input, str)
            or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", tag_input)
            or tag_input in {"gateway_request_id", "source_issue_number", "actor_id", "actor_login"}
        ):
            raise TaskError("tag_input must be one safe declared workflow input and cannot override Gateway correlation inputs")
        retry_of_issue_number = params.get("retry_of_issue_number")
        if retry_of_issue_number is not None and (type(retry_of_issue_number) is not int or retry_of_issue_number <= 0):
            raise TaskError("retry_of_issue_number must be a positive Issue number")
        timeout = params.get("poll_timeout_seconds", 600)
        if type(timeout) is not int or not 60 <= timeout <= 900:
            raise TaskError("poll_timeout_seconds must be an integer between 60 and 900")
        expected_key = release_workflow_idempotency_key(repository, params)
        supplied_key = params.get("idempotency_key")
        if supplied_key is not None and supplied_key != expected_key:
            raise TaskError("idempotency_key must bind the exact target, tag, commit, notes, workflow, and artifact")
        params["idempotency_key"] = expected_key
    if operation == "rest.releases.publish_bundle":
        tag_name = params.get("tag_name")
        tag_prefix = params.get("tag_prefix", "v")
        tag_suffix = params.get("tag_suffix", "")
        if (not isinstance(tag_prefix, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", tag_prefix)
                or not isinstance(tag_suffix, str) or not re.fullmatch(r"[A-Za-z0-9._-]{0,63}", tag_suffix)):
            raise TaskError("tag_prefix and tag_suffix must be safe literal Git tag components")
        if (not isinstance(tag_name, str) or not _valid_git_tag_name(tag_name)
                or not tag_name.startswith(tag_prefix) or (tag_suffix and not tag_name.endswith(tag_suffix))):
            raise TaskError("tag_name must match the configured safe immutable release tag prefix and suffix")
        if not isinstance(params.get("target_sha"), str) or not re.fullmatch(r"[0-9a-f]{40}", params["target_sha"]):
            raise TaskError("target_sha must be a full lowercase 40-character commit SHA")
        if not isinstance(params.get("body"), str) or not params["body"].strip() or len(params["body"]) > 60_000:
            raise TaskError("body must contain bounded non-empty release notes")
        if not isinstance(params.get("artifact_name"), str) or not params["artifact_name"] or len(params["artifact_name"]) > 128:
            raise TaskError("artifact_name must be a bounded non-empty artifact name")
        assets = params.get("assets")
        if not isinstance(assets, list) or not 1 <= len(assets) <= 20:
            raise TaskError("assets must contain between 1 and 20 declared release assets")
        names, paths = set(), set()
        for item in assets:
            required_asset_fields = {"name", "content_type", "artifact_path", "sha256"}
            if not isinstance(item, dict) or set(item) != required_asset_fields:
                raise TaskError("each release asset must contain exactly name, content_type, artifact_path, and sha256")
            name = item["name"]
            if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", name) or name in names:
                raise TaskError("release asset names must be safe and unique")
            names.add(name)
            artifact_path = item["artifact_path"]
            if (not isinstance(artifact_path, str) or not artifact_path or len(artifact_path) > 512
                    or artifact_path.startswith("/") or "\\" in artifact_path
                    or any(part in {"", ".", ".."} for part in artifact_path.split("/"))):
                raise TaskError("release asset artifact_path must be a safe relative POSIX path")
            if artifact_path in paths:
                raise TaskError("release asset artifact paths must be unique")
            paths.add(artifact_path)
            if not isinstance(item["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", item["sha256"]):
                raise TaskError("each release asset sha256 must be a full lowercase SHA-256 digest")
            if not isinstance(item["content_type"], str) or not re.fullmatch(r"[A-Za-z0-9.+-]+/[A-Za-z0-9.+-]+", item["content_type"]):
                raise TaskError("each release asset content_type is invalid")
        workflow_binding = params.get("workflow_binding")
        if workflow_binding is not None:
            if not isinstance(workflow_binding, dict) or set(workflow_binding) != {"sha", "path", "provenance", "manifest"}:
                raise TaskError("workflow_binding must contain exactly sha, path, provenance, and manifest")
            if not isinstance(workflow_binding["sha"], str) or not re.fullmatch(r"[0-9a-f]{40}", workflow_binding["sha"]):
                raise TaskError("workflow_binding.sha must be a full lowercase 40-character commit SHA")
            workflow_path = workflow_binding["path"]
            if not isinstance(workflow_path, str) or not re.fullmatch(r"\.github/workflows/[a-z0-9][a-z0-9._-]{0,100}\.ya?ml", workflow_path):
                raise TaskError("workflow_binding.path must identify one exact workflow file")
            provenance = workflow_binding["provenance"]
            provenance_fields = {"asset_name", "schema_version", "source_sha_field", "workflow_run_id_field", "release_tag_field"}
            manifest = workflow_binding["manifest"]
            manifest_fields = {"asset_name", "schema_version", "source_sha_field", "workflow_run_id_field", "release_tag_field", "repository_field", "version_field", "version_code_field"}
            if not isinstance(provenance, dict) or set(provenance) != provenance_fields:
                raise TaskError("workflow_binding.provenance must declare its asset, schema version, and source/run/tag fields")
            if not isinstance(manifest, dict) or set(manifest) != manifest_fields:
                raise TaskError("workflow_binding.manifest must declare its asset, schema version, source/run/tag/repository/version/versionCode fields")
            for label, config in (("provenance", provenance), ("manifest", manifest)):
                asset_name = config["asset_name"]
                if not isinstance(asset_name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", asset_name) or asset_name not in names:
                    raise TaskError(f"workflow_binding.{label}.asset_name must name one declared release asset")
                schema_version = config["schema_version"]
                if not isinstance(schema_version, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,127}", schema_version):
                    raise TaskError(f"workflow_binding.{label}.schema_version is invalid")
                for field_name in set(config) - {"asset_name", "schema_version"}:
                    field_path = config[field_name]
                    if (not isinstance(field_path, str) or len(field_path) > 256
                            or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}(?:\.[A-Za-z0-9_-]{1,64}){0,7}", field_path)):
                        raise TaskError(f"workflow_binding.{label}.{field_name} must be a safe dotted JSON field path")
            if provenance["asset_name"] == manifest["asset_name"]:
                raise TaskError("workflow_binding provenance and manifest must use distinct declared assets")
            asset_types = {item["name"]: item["content_type"] for item in assets}
            if asset_types[provenance["asset_name"]] != "application/json" or asset_types[manifest["asset_name"]] != "application/json":
                raise TaskError("workflow_binding provenance and manifest assets must use application/json")
            if "version_code_file" not in params:
                raise TaskError("workflow_binding requires version_code_file so the manifest versionCode can be verified")
            version_code_file = params["version_code_file"]
            if (not isinstance(version_code_file, str) or len(version_code_file) > 512
                    or not re.fullmatch(r"[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*", version_code_file)
                    or any(part in {"", ".", ".."} for part in version_code_file.split("/"))):
                raise TaskError("version_code_file must be a safe relative POSIX path when workflow_binding is used")
        expected_key = release_bundle_idempotency_key(repository, params)
        if params.get("idempotency_key") != expected_key:
            raise TaskError("idempotency_key must bind the exact target, tag, commit, notes, artifact, asset manifest, and workflow binding")
    if operation == "rest.releases.asset_upload_from_artifact":
        if not isinstance(params["artifact_name"],str) or not params["artifact_name"] or len(params["artifact_name"]) > 128:
            raise TaskError("invalid artifact_name")
        artifact_path=params["artifact_path"]
        if (not isinstance(artifact_path,str) or not artifact_path or len(artifact_path)>512 or artifact_path.startswith("/") or "\\" in artifact_path or any(part in {"", ".", ".."} for part in artifact_path.split("/"))):
            raise TaskError("artifact_path must be a safe relative POSIX path")
        if not isinstance(params["sha256"],str) or not re.fullmatch(r"[0-9a-f]{64}",params["sha256"]):
            raise TaskError("sha256 must be a full lowercase SHA-256 digest")
    for key in ("run_id","artifact_run_id","release_id","deployment_id","milestone_number","pull_number","line","start_line","ruleset_id","project_number","first"):
        if key in params and (type(params[key]) is not int or params[key] <= 0):
            raise TaskError(f"{key} must be a positive integer")
    if "ref" in params and operation == "rest.refs.delete" and (not isinstance(params["ref"],str) or not params["ref"].startswith("heads/") or any(x in params["ref"] for x in ("..","//","~","^",":"))):
        raise TaskError("ref must be one safe branch ref under heads/")
    if "value" in params and not isinstance(params["value"], (str,dict,list,bool,int,float)):
        raise TaskError("invalid value")
    if operation.startswith("graphql.projects.") and repository.split("/",1)[0].lower() != str(params.get("organization","")).lower():
        raise TaskError("organization Projects operations must target the same organization as the repository")
    return GatewayRequest(rid, operation, repository.lower(), params, spec)

BOOTSTRAP_ADOPTION_PREVIEW_PERMISSIONS = {
    "contents": "read",
    "issues": "read",
    "pull_requests": "read",
}

BOOTSTRAP_ADOPTION_APPLY_PERMISSIONS = {
    "contents": "write",
    "workflows": "write",
    "issues": "write",
    "pull_requests": "write",
    "checks": "read",
}
BOOTSTRAP_TEMPLATE_UPDATE_PREVIEW_PERMISSIONS = {"contents": "read"}
BOOTSTRAP_TEMPLATE_UPDATE_APPLY_PERMISSIONS = {
    "contents": "write",
    "workflows": "write",
    "issues": "write",
    "pull_requests": "write",
}
BOOTSTRAP_EXISTING_PR_PREVIEW_PERMISSIONS = {
    "contents": "read",
    "issues": "read",
    "pull_requests": "read",
    "administration": "read",
}
BOOTSTRAP_EXISTING_PR_APPLY_PERMISSIONS = {
    "contents": "write",
    "workflows": "write",
    "issues": "read",
    "pull_requests": "read",
    "administration": "read",
}


def required_permissions_for_request(request: GatewayRequest) -> dict[str, str]:
    """Return the exact target App scopes required by this registered operation mode."""
    if request.operation == "bootstrap.adoption":
        mode = request.params.get("operation")
        if mode == "repository_admin_audit":
            # GitHub's Get a repository endpoint exposes merge-related settings only
            # when the token has both Contents:read and Contents:write. The audit
            # executor remains strictly read-only and never uses this scope to mutate.
            return {"contents": "write", "pull_requests": "read", "administration": "read"}
        if mode == "repository_admin_record":
            permissions = {"contents": "write", "pull_requests": "write", "administration": "read"}
            if request.params.get("tracking_issue_number") is not None:
                permissions["issues"] = "read"
            return permissions
        if mode == "template_update_apply":
            return dict(
                BOOTSTRAP_EXISTING_PR_APPLY_PERMISSIONS
                if request.params.get("existing_pr") is not None
                else BOOTSTRAP_TEMPLATE_UPDATE_APPLY_PERMISSIONS
            )
        if mode == "template_update_preview":
            return dict(
                BOOTSTRAP_EXISTING_PR_PREVIEW_PERMISSIONS
                if request.params.get("existing_pr") is not None
                else BOOTSTRAP_TEMPLATE_UPDATE_PREVIEW_PERMISSIONS
            )
        if mode == "apply":
            return dict(BOOTSTRAP_ADOPTION_APPLY_PERMISSIONS)
        return dict(BOOTSTRAP_ADOPTION_PREVIEW_PERMISSIONS)
    if request.operation == "bootstrap.self_adoption":
        if request.params.get("operation") == "apply":
            return {"contents": "write", "pull_requests": "write"}
        return {"contents": "read"}

    permissions = dict(request.permissions)
    if request.operation == "rest.tags.create" and request.params["tag"].startswith("v"):
        # Protected release-tag rulesets commonly grant creation to RepositoryRole:admin.
        # The App token must carry the installation's Administration:write grant to use
        # that existing role-based authorization; no ruleset bypass actor is added.
        permissions["administration"] = "write"
    return permissions


def permission_outputs(request: GatewayRequest) -> dict[str, str]:
    values = {name: "" for name in PERMISSION_INPUTS}
    values["metadata"] = "read"
    for permission, access in required_permissions_for_request(request).items():
        values[permission] = access
    return values

def request_digest(body: str) -> str:
    import hashlib
    return hashlib.sha256(body.encode("utf-8")).hexdigest()

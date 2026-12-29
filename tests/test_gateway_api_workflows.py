from __future__ import annotations

from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]

class GatewayInboxWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.preview=(ROOT/".github/workflows/gateway-inbox-preview.yml").read_text(encoding="utf-8")
        self.apply=(ROOT/".github/workflows/gateway-inbox-apply.yml").read_text(encoding="utf-8")

    def test_batch_ci_rehearsal_supports_exact_gateway_dispatch_correlation(self):
        workflow = (ROOT / ".github/workflows/gateway-batch-ci-rehearsal.yml").read_text(encoding="utf-8")
        self.assertIn("run-name: Gateway Batch CI rehearsal / ${{ inputs.gateway_request_id || github.run_id }}", workflow)
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("gateway_request_id:", workflow)
        self.assertIn("Upload rehearsal artifacts", workflow)
        self.assertIn("Verify artifact bytes, schema, and exact terminal reconciliation", workflow)
        self.assertIn("gateway-batch-ci-rehearsal", workflow)

    def test_pr_gate_commit_status_is_derived_from_real_gate_and_least_privilege(self):
        policy = (ROOT / ".github/workflows/policy.yml").read_text(encoding="utf-8")
        publisher = policy.split("  publish-pr-gate-status:", 1)[1]
        self.assertIn("if: always() && github.event_name == 'pull_request'", publisher)
        self.assertIn("needs: [pr-gate]", publisher)
        permissions = publisher.split("    permissions:\n", 1)[1].split("    steps:", 1)[0]
        self.assertEqual(permissions.strip(), "statuses: write")
        self.assertIn("GH_TOKEN: ${{ github.token }}", publisher)
        self.assertNotIn("create-github-app-token", publisher)
        self.assertNotIn("GATEWAY_APP_ID", publisher)
        self.assertIn("GATE_RESULT: ${{ needs.pr-gate.result }}", publisher)
        self.assertIn("HEAD_SHA: ${{ github.event.pull_request.head.sha }}", publisher)
        self.assertIn('success) STATE=success', publisher)
        self.assertIn('failure) STATE=failure', publisher)
        self.assertIn('cancelled) STATE=error', publisher)
        self.assertIn('context="PR gate"', publisher)
        self.assertIn('target_url="$RUN_URL"', publisher)
        self.assertIn('gh api --method POST', publisher)
        self.assertNotIn('state="success"', publisher)

    def test_queue_recovery_and_preview_publish_credential_separated_api_usage(self):
        queue = (ROOT / ".github/workflows/gateway-inbox-queue.yml").read_text(encoding="utf-8")
        recovery = (ROOT / ".github/workflows/gateway-inbox-recovery.yml").read_text(encoding="utf-8")
        self.assertIn("GATEWAY_API_USAGE_FILE: gateway-queue-api-usage.json", queue)
        self.assertIn("GATEWAY_GH_TOKEN_CREDENTIAL_KIND: job_token", queue)
        self.assertIn("Upload sanitized queue API usage evidence", queue)
        self.assertIn("if: always() && hashFiles('gateway-queue-api-usage.json') != ''", queue)
        self.assertIn("GATEWAY_API_USAGE_FILE: gateway-recovery-api-usage.json", recovery)
        self.assertIn("GATEWAY_GH_TOKEN_CREDENTIAL_KIND: job_token", recovery)
        self.assertIn("Upload sanitized recovery API usage evidence", recovery)
        self.assertIn("Dispatch durable Apply queue scan directly from the admitted preview run", self.preview)
        self.assertIn("GH_TOKEN: ${{ github.token }}", self.preview)
        self.assertNotIn("gateway-preview-wake-api-usage.json", self.preview)

    def test_preview_checks_out_the_exact_event_revision_it_records(self):
        checkout=self.preview.split("Check out protected Gateway source",1)[1].split("Set up Python",1)[0]
        self.assertIn("ref: ${{ github.sha }}",checkout)
        self.assertNotIn("ref: main",checkout)
        self.assertIn('"gateway_sha": os.environ["GATEWAY_SHA"]',self.preview)

    def test_explicit_retry_restores_original_admission_and_blocks_manual_review(self):
        source=(ROOT/"scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        self.assertIn("restore_retry_admission_record",self.preview)
        self.assertIn('if labels & {"gateway-result-unconfirmed", "gateway-manual-review", "gateway-reconciliation-required"}:',self.preview)
        self.assertIn("retry_preview_gateway_sha",source)
        self.assertIn("retry_preview_run",source)
        self.assertIn("MANUAL_REVIEW_REQUIRED",source)
        self.assertIn("retry_authorized",source)

    def test_apply_uses_validate_contract_for_exact_request_identity(self):
        contract = self.apply.split("id: contract", 1)[1].split("\n      - name:", 1)[0]
        self.assertIn("validate-contract", contract)
        self.assertIn("--request-digest", self.apply)
        self.assertIn("--expected-request-id", contract)
        self.assertIn("--expected-digest", contract)
        self.assertIn("--expected-repository", contract)
        self.assertIn('actual_request_id.strip() != expected_request_id.strip()', self.apply)
        self.assertIn('actual_repository.strip().casefold() != expected_repository.strip().casefold()', self.apply)
        self.assertIn('actual={safe_identity(actual_request_id)}', self.apply)
        self.assertIn('actual={safe_identity(actual_repository)}', self.apply)
        self.assertNotIn('validated.get("request_id") != os.environ["EXPECTED_REQUEST_ID"]', self.apply)
        self.assertNotIn('validated.get("repository") != os.environ["EXPECTED_REPOSITORY"]', self.apply)

    def test_initialization_ruleset_gate_runs_only_for_bootstrap_adoption(self):
        step = self.apply.split(
            "Derive the exact initialization PR binding for branch Ruleset verification", 1
        )[1].split("\n      - name:", 1)[0]
        self.assertIn("steps.validate-request.outputs.operation == 'bootstrap.adoption'", step)
        self.assertIn("steps.validate-request.outputs.operation == 'bootstrap.self_adoption'", step)
        self.assertNotIn("if: success() && steps.execute.outcome == 'success'\n", step)
        self.assertNotIn("rest.pull_requests.update_branch", step)

    def test_apply_result_requires_complete_request_correlation_fields(self):
        self.assertIn("run-name: Gateway Issue Inbox / ${{ inputs.request_id }} / ${{ inputs.request_digest }} / ${{ inputs.gateway_request_id || 'queue' }}",self.apply)
        self.assertIn("gateway_request_id",self.apply)
        for field in ("queue_run_id:", "preview_run_url:", "Request digest:", "Target repository:", "Preview workflow run:", "Queue workflow run:"):
            self.assertIn(field,self.apply)

    def test_apply_preserves_admitted_gateway_sha_on_rate_limit_retry(self):
        retry=self.apply.split("Queue an explicitly rate-limited request for scheduled retry",1)[1]
        self.assertIn("GATEWAY_SHA: ${{ inputs.gateway_sha }}",retry)
        self.assertNotIn("GATEWAY_SHA: ${{ github.sha }}",retry)
        self.assertIn("PREVIEW_RUN_URL: ${{ inputs.preview_run_url }}",retry)
        self.assertIn('"preview_run":os.environ["PREVIEW_RUN_URL"]',retry)
        queue_source=(ROOT/"scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        self.assertIn("record=merge_queue_marker_history(markers)",queue_source)

    def test_gateway_inbox_control_plane_and_target_tokens_are_separate(self):
        preview = self.preview
        queue = (ROOT/".github/workflows/gateway-inbox-queue.yml").read_text(encoding="utf-8")
        apply = self.apply
        self.assertIn("issues: write", preview)
        self.assertIn("actions: write", preview)
        self.assertIn('GH_TOKEN: ${{ github.token }}', preview)
        self.assertIn('GATEWAY_APP_TOKEN: ${{ github.token }}', preview)
        if "  wake_queue:" in preview:
            preview_admission, wake_queue = preview.split("  wake_queue:", 1)
            self.assertNotIn("actions/create-github-app-token@", preview_admission)
            self.assertIn("actions/create-github-app-token@", wake_queue)
        else:
            self.assertNotIn("actions/create-github-app-token@", preview)
        self.assertIn("issues: write", queue)
        self.assertIn("pull-requests: read", queue)
        self.assertIn('GH_TOKEN: ${{ github.token }}', queue)
        self.assertIn("actions/create-github-app-token@", queue)
        self.assertIn("id: actions-read-token", queue)
        self.assertIn("permission-metadata: read", queue)
        self.assertIn("permission-actions: read", queue)
        self.assertIn('GATEWAY_ACTIONS_READ_TOKEN: ${{ steps.actions-read-token.outputs.token }}', queue)
        self.assertIn("issues: write", apply)
        self.assertIn('GH_TOKEN: ${{ github.token }}', apply)
        self.assertIn('GATEWAY_DISCOVERY_TOKEN: ${{ steps.gateway-audit-read-token.outputs.token || steps.gateway-source-read-token.outputs.token || steps.gateway-app-token.outputs.token }}', apply)
        self.assertIn('GH_APP_TOKEN: ${{ steps.release-app-token.outputs.token || steps.installation-token.outputs.token || steps.app-token.outputs.token }}', apply)
        self.assertIn('GH_TOKEN: ${{ steps.release-app-token.outputs.token || steps.installation-token.outputs.token || steps.app-token.outputs.token }}', apply)
        execute = apply.split("Execute only the registered GitHub API operation", 1)[1].split("Upload sanitized GitHub App API usage evidence", 1)[0]
        self.assertIn('GATEWAY_CURRENT_RUN_ID: ${{ github.run_id }}', execute)

    def test_dedicated_release_app_is_exact_target_operation_allowlisted_and_fail_closed(self):
        profile=self.apply.split("Validate dedicated release App profile configuration",1)[1].split("Mint a single-repository, minimum-permission GitHub App token",1)[0]
        self.assertIn("vars.GATEWAY_RELEASE_TARGET_REPOSITORY == steps.validate-request.outputs.repository",profile)
        for operation in ("workflow.dispatch","rest.environments.create","rest.environments.update","rest.rulesets.create","rest.rulesets.update"):
            self.assertIn("steps.validate-request.outputs.operation == '"+operation+"'",profile)
        self.assertIn("vars.GATEWAY_RELEASE_APP_ID",profile)
        self.assertIn("secrets.GATEWAY_RELEASE_APP_PRIVATE_KEY",profile)
        self.assertIn("must be configured as a numeric App ID",profile)
        self.assertIn("PRIVATE_KEY is missing",profile)

        token=self.apply.split("Mint a single-repository, least-privilege Release App token",1)[1].split("Mint a single-repository, minimum-permission GitHub App token",1)[0]
        self.assertIn("steps.release-app-profile.outcome == 'success'",token)
        self.assertIn("vars.GATEWAY_RELEASE_APP_ID",token)
        self.assertIn("secrets.GATEWAY_RELEASE_APP_PRIVATE_KEY",token)
        self.assertIn("repositories: ${{ steps.validate-request.outputs.repository_name }}",token)
        self.assertIn("permission-administration: ${{ steps.validate-request.outputs.permission_administration }}",token)
        self.assertIn("permission-actions: ${{ steps.validate-request.outputs.permission_actions }}",token)

        central=self.apply.split("Mint a single-repository, minimum-permission GitHub App token",1)[1].split("Mint a separate read-only target-scoped App token",1)[0]
        self.assertIn("steps.release-app-profile.outcome == 'skipped'",central)
        self.assertNotIn("steps.release-app-profile.outcome != 'success'",central)

        execute=self.apply.split("Execute only the registered GitHub API operation",1)[1].split("Upload sanitized GitHub App API usage evidence",1)[0]
        self.assertIn("steps.release-app-token.outputs.token || steps.installation-token.outputs.token || steps.app-token.outputs.token",execute)
        self.assertIn("steps.release-app-token.outcome == 'success' && vars.GATEWAY_RELEASE_APP_ID || vars.GATEWAY_APP_ID",execute)
        self.assertIn("steps.release-app-token.outputs.installation-id || steps.child-app-token.outputs.installation-id",execute)
        self.assertIn("GATEWAY_DISCOVERY_TOKEN: ${{ steps.gateway-audit-read-token.outputs.token || steps.gateway-source-read-token.outputs.token || steps.gateway-app-token.outputs.token }}",execute)

    def test_visibility_preflight_uses_gateway_repo_scoped_actions_token(self):
        helper=(ROOT/"scripts/check_target_visibility.py").read_text(encoding="utf-8")
        self.assertIn('os.environ.get("GATEWAY_APP_TOKEN", "")',helper)
        self.assertIn('GATEWAY_APP_TOKEN: ${{ github.token }}',self.preview)
        self.assertIn('GATEWAY_APP_TOKEN: ${{ github.token }}',self.apply)

    def test_inbox_is_gateway_issue_event_not_custom_chatgpt_connection(self):
        self.assertIn("issues:",self.preview)
        self.assertIn("types: [opened]",self.preview)
        self.assertIn("gateway-request:v1",self.preview)
        self.assertIn("gateway-queue:v1",self.preview)
        self.assertIn("gateway-inbox-queue.yml/dispatches",self.preview)
        self.assertNotIn("uses: ./.github/workflows/gateway-inbox-apply.yml",self.preview)
        self.assertNotIn("awaiting_gateway_environment_approval",self.preview)
        self.assertNotIn("workflow_call:",self.preview)
        self.assertNotIn("pull_request_target",self.preview)
        self.assertNotIn("MCP",self.preview)

    def test_preview_passes_reauthenticated_actor_login_to_gh023_validation(self):
        validate = self.preview.split("Validate the request contract and trusted actor",1)[1].split("Redact a private or unverified request",1)[0]
        self.assertIn("ACTOR_LOGIN: ${{ steps.extract-request.outputs.actor_login }}", validate)
        self.assertIn('--actor-login "$ACTOR_LOGIN"', validate)
        cli = (ROOT / "gateway/api_cli.py").read_text(encoding="utf-8")
        self.assertIn('values["actor_login"] = args.actor_login', cli)

    def test_contract_validation_and_duplicate_admission_precede_app_token_minting(self):
        preview_order = (
            "Extract and authenticate the exact source Issue without logging its contents",
            "Validate envelope, schema, and operation parameters",
            "Enforce visibility boundary before validation or dispatch",
            "Validate the request contract and trusted actor",
            "Reject duplicate request IDs before queue admission",
            "Persist the validated request in the shared durable Apply queue",
        )
        positions = [self.preview.index(name) for name in preview_order]
        self.assertEqual(positions, sorted(positions))

        apply_order = (
            "Re-fetch and authenticate the exact source Issue",
            "Validate envelope, schema, and operation parameters",
            "Re-check target visibility before App token creation",
            "Validate the exact request digest and request ID",
            "Reject duplicate request IDs and completed replays",
            "Mint a Gateway-repository App token for Inbox control-plane operations",
            "Mint installation-wide metadata-read token for GH-023 only",
            "Mint a single-repository, minimum-permission GitHub App token",
            "Execute only the registered GitHub API operation",
        )
        positions = [self.apply.index(name) for name in apply_order]
        self.assertEqual(positions, sorted(positions))
        self.assertIn("id: duplicate-validation", self.apply)
        for token_step in (
            "Mint a Gateway-repository App token for Inbox control-plane operations",
            "Mint installation-wide metadata-read token for GH-023 only",
            "Mint a single-repository, minimum-permission GitHub App token",
        ):
            step = self.apply.split(token_step, 1)[1].split("\n      - name:", 1)[0]
            self.assertIn("steps.duplicate-validation.outcome == 'success'", step)

        self.assertIn("Status: REJECTED", self.preview)
        self.assertIn("ERROR_STAGE:", self.preview)
        self.assertIn("ERROR_FIELD:", self.preview)
        self.assertIn("ERROR_CODE:", self.preview)
        self.assertIn("ERROR_MESSAGE:", self.preview)
        self.assertIn("Publish structured request-validation rejection", self.apply)
        privacy_cleanup = self.apply.split("  privacy-cleanup:", 1)[1]
        self.assertNotIn("actions/create-github-app-token@", privacy_cleanup)
        self.assertIn("Status: REJECTED", self.apply)
        self.assertIn("ERROR_FIELD:", self.apply)
        self.assertIn("ERROR_CODE:", self.apply)

    def test_preview_persists_initial_queue_record_and_dispatches_shared_worker(self):
        self.assertIn("actions: write",self.preview)
        self.assertIn("issues: write",self.preview)
        self.assertIn("gateway-queue:v1",self.preview)
        self.assertIn("dispatch_authorized",self.preview)
        self.assertIn("queue_reason",self.preview)
        self.assertIn("gateway-inbox-queue.yml/dispatches",self.preview)
        self.assertNotIn("uses: ./.github/workflows/gateway-inbox-apply.yml",self.preview)
        self.assertNotIn("secrets.GATEWAY_APP_PRIVATE_KEY", self.preview)
        self.assertNotIn("vars.GATEWAY_APP_ID", self.preview)
        self.assertNotIn("id: gateway-app-token", self.preview)
        dispatch = self.preview.split("Dispatch durable Apply queue scan directly from the admitted preview run", 1)[1]
        self.assertIn("if: steps.enqueue.outputs.queued == 'true'", dispatch)
        self.assertIn("GH_TOKEN: ${{ github.token }}", dispatch)
    def test_apply_dispatcher_has_only_gateway_actions_permission(self):
        queue=(ROOT/".github/workflows/gateway-inbox-queue.yml").read_text(encoding="utf-8")
        discover=queue.split("  discover:\n",1)[1]
        self.assertNotIn("  continue:\n",queue)
        self.assertNotIn("needs: discover",queue)
        self.assertIn("runs-on: ubuntu-latest",discover)
        self.assertIn("timeout-minutes: 10",discover)
        self.assertIn("contents: read",discover)
        self.assertIn("issues: write",discover)
        self.assertIn("actions: write",discover)
        self.assertIn("pull-requests: read",discover)
        self.assertNotIn("contents: write",discover)
        self.assertNotIn("pull-requests: write",discover)
        self.assertIn("scripts/dispatch_gateway_apply.py",discover)
        self.assertIn("id: dispatch-apply",discover)
        self.assertIn("id: upload",discover)
        self.assertIn("id: wakeup",discover)
        self.assertIn("Dispatch the next serialized queue scan",discover)
        self.assertIn("Dispatch target lifecycle observer without holding queue serialization",discover)
        self.assertIn("steps.scan.outcome == 'success'",discover)
        self.assertNotIn("Check out the protected Gateway source for the continuation decision",queue)
        self.assertNotIn("  apply:\n",queue)
        self.assertNotIn("uses: ./.github/workflows/gateway-inbox-apply.yml",queue)
        self.assertIn("issues: write", self.apply.split("  execute:\n",1)[1].split("  privacy-cleanup:\n",1)[0])
        self.assertIn("issues: write", self.apply.split("  privacy-cleanup:\n",1)[1])
        self.assertIn("actions: write", self.apply.split("  privacy-cleanup:",1)[1])
        self.assertNotIn("uses: ./.github/workflows/gateway-inbox-apply.yml", self.preview)
    def test_apply_uses_gateway_repo_secret_without_environment_gate(self):
        self.assertNotIn("name: github-admin",self.apply)
        self.assertIn("secrets.GATEWAY_APP_PRIVATE_KEY",self.apply)
        self.assertIn("vars.GATEWAY_APP_ID",self.apply)
        self.assertIn("actions/create-github-app-token@",self.apply)
        self.assertIn("repository_name",self.apply)
        self.assertIn("permission-metadata: read",self.apply)
        self.assertNotIn("permission-environments:",self.apply)
        self.assertNotIn("permission-secrets:",self.apply)
        self.assertNotIn("environment:",self.apply)

    def test_gh023_uses_installation_wide_metadata_only_token_and_authenticated_owner(self):
        installation = self.apply.split("Mint installation-wide metadata-read token for GH-023 only",1)[1].split("Mint a single-repository",1)[0]
        self.assertIn("steps.validate-request.outputs.operation == 'rest.installation.repositories.list'", installation)
        self.assertIn("outputs.installation_owner", installation)
        self.assertIn("permission-metadata: read", installation)
        self.assertNotIn("repositories:", installation)
        self.assertNotIn("permission-contents:", installation)
        self.assertIn("--actor-login \"$ACTOR_LOGIN\"", self.apply)
        validate = self.apply.split("Validate the exact request digest and request ID",1)[1].split("Reject duplicate request IDs",1)[0]
        self.assertIn("ACTOR_LOGIN: ${{ steps.request.outputs.actor_login }}", validate)
        execute = self.apply.split("Execute only the registered GitHub API operation",1)[1].split("Publish the sanitized result",1)[0]
        self.assertIn("steps.release-app-token.outputs.token || steps.installation-token.outputs.token || steps.app-token.outputs.token", execute)
        self.assertIn("steps.release-app-token.outputs.installation-id || steps.child-app-token.outputs.installation-id || steps.installation-token.outputs.installation-id || steps.app-token.outputs.installation-id", execute)

    def test_gh023_generates_a_short_lived_app_jwt_only_for_the_validated_operation(self):
        jwt_step = self.apply.split("Generate short-lived App JWT for GH-023 installation permission audit", 1)[1].split("Mint a single-repository", 1)[0]
        self.assertIn("steps.validate-request.outputs.operation == 'rest.installation.repositories.list'", jwt_step)
        self.assertIn("pip install --disable-pip-version-check -r requirements-collection.txt", jwt_step)
        self.assertIn("jwt.encode(", jwt_step)
        self.assertIn('"exp": now + 540', jwt_step)
        self.assertIn('"iss": os.environ["GATEWAY_APP_ID"]', jwt_step)
        self.assertIn("::add-mask::", jwt_step)
        self.assertIn("GITHUB_OUTPUT", jwt_step)
        execute = self.apply.split("Execute only the registered GitHub API operation", 1)[1].split("Publish the sanitized result", 1)[0]
        self.assertIn("GATEWAY_APP_JWT: ${{ steps.app-installation-jwt.outputs.token }}", execute)
        self.assertIn("steps.app-installation-jwt.outcome == 'success'", execute)

    def test_bootstrap_child_keeps_its_separate_target_scoped_read_token(self):
        child = self.apply.split("Mint a separate read-only target-scoped App token for Gateway Child",1)[1].split("Check out the exact public Bootstrap engine/source commit",1)[0]
        self.assertIn("steps.app-token.outcome == 'success'", child)
        self.assertIn("repositories: ${{ steps.validate-request.outputs.repository_name }}", child)
        self.assertIn("permission-metadata: read", child)
        self.assertIn("permission-contents: read", child)
        execute = self.apply.split("Execute only the registered GitHub API operation",1)[1].split("Publish the sanitized result",1)[0]
        self.assertIn("steps.child-app-token.outcome == 'success'", execute)
        self.assertIn("GATEWAY_CHILD_APP_TOKEN: ${{ steps.child-app-token.outputs.token }}", execute)

    def test_self_adoption_skips_gateway_child_token_and_installation_check(self):
        child = self.apply.split("Mint a separate read-only target-scoped App token for Gateway Child",1)[1].split("Check out the exact public Bootstrap engine/source commit",1)[0]
        self.assertIn("steps.validate-request.outputs.operation == 'bootstrap.adoption'", child)
        self.assertNotIn("inputs.operation == 'bootstrap.self_adoption'", child)
        execute = self.apply.split("Execute only the registered GitHub API operation",1)[1].split("Publish the sanitized result",1)[0]
        self.assertIn("steps.validate-request.outputs.operation != 'bootstrap.adoption' || (steps.child-app-token.outcome == 'success' && steps.gateway-source-read-token.outcome == 'success')", execute)
        self.assertIn("GATEWAY_CHILD_APP_TOKEN: ${{ steps.child-app-token.outputs.token }}", execute)

    def test_child_token_installation_identity_is_checked_and_used(self):
        self.assertIn("PARENT_INSTALLATION_ID: ${{ steps.app-token.outputs.installation-id }}", self.apply)
        self.assertIn("CHILD_INSTALLATION_ID: ${{ steps.child-app-token.outputs.installation-id }}", self.apply)
        self.assertIn("GATEWAY_CHILD_INSTALLATION_MISMATCH", self.apply)
        verification = self.apply.split("Verify Parent and Child tokens share the target installation", 1)[1].split("Check out the exact public Bootstrap engine/source commit", 1)[0]
        self.assertIn("tr -d '[:space:]'", verification)
        self.assertIn('[[ "$parent_installation_id" =~ ^[0-9]+$ ]]', verification)
        self.assertIn('[[ "$child_installation_id" =~ ^[0-9]+$ ]]', verification)
        self.assertIn('"$parent_installation_id" != "$child_installation_id"', verification)
        self.assertIn("printf 'Parent installation ID: %s\\n'", verification)
        self.assertIn("printf 'Child installation ID: %s\\n'", verification)
        self.assertLess(verification.index("Parent installation ID:"), verification.index("if ! [["))
        self.assertLess(verification.index("Child installation ID:"), verification.index("if ! [["))
        self.assertNotIn("GATEWAY_APP_TOKEN", verification)
        self.assertIn("Verified target installation ID", verification)
        self.assertIn(
            "GATEWAY_INSTALLATION_ID: ${{ steps.release-app-token.outputs.installation-id || steps.child-app-token.outputs.installation-id || steps.installation-token.outputs.installation-id || steps.app-token.outputs.installation-id }}",
            self.apply,
        )

    def test_gh023_result_is_never_silently_truncated(self):
        publish = self.apply.split("Publish the sanitized result to the source Issue",1)[1].split("Close a terminal result",1)[0]
        self.assertIn('result.get("operation") == "rest.installation.repositories.list"', publish)
        self.assertIn("refusing to publish a partial inventory", publish)

    def test_apply_forwards_actions_variables_permission_to_app_token(self):
        central = self.apply.split("Mint a single-repository, minimum-permission GitHub App token",1)[1].split("Mint a separate read-only target-scoped App token",1)[0]
        self.assertIn(
            "permission-actions-variables: ${{ steps.validate-request.outputs.permission_actions_variables }}",
            central,
        )
        contract=(ROOT/"gateway/api_contract.py").read_text(encoding="utf-8")
        self.assertIn('"actions_variables": "actions-variables"', contract)
        self.assertIn('"actions_variables":"read"', contract)
        self.assertIn('"actions_variables":"write"', contract)

    def test_apply_forwards_workflows_permission_to_app_token_only_when_derived(self):
        self.assertIn(
            "permission-workflows: ${{ steps.validate-request.outputs.permission_workflows }}",
            self.apply,
        )
        contract=(ROOT/"gateway/api_contract.py").read_text(encoding="utf-8")
        self.assertIn('"workflows": "workflows"', contract)
        self.assertIn('permissions = {**permissions, "workflows": "write"}', contract)
        self.assertIn("permission-pages: ${{ steps.validate-request.outputs.permission_pages }}", self.apply)
        self.assertIn('"pages": "pages"', contract)
        self.assertIn('"pages": "write", "administration": "write"', contract)

    def test_policy_issue_and_commit_reads_use_job_scoped_token(self):
        policy = (ROOT / ".github/workflows/policy.yml").read_text(encoding="utf-8")
        branch = policy.split("  branch-name:", 1)[1].split("  commit-messages:", 1)[0]
        commits = policy.split("  commit-messages:", 1)[1].split("  pr-gate:", 1)[0]
        self.assertIn("issues: read", branch)
        self.assertIn("GITHUB_TOKEN: ${{ github.token }}", branch)
        self.assertNotIn("create-github-app-token", branch)
        self.assertNotIn("permission-issues: read", branch)
        self.assertNotIn("steps.gateway-read-token.outputs.token", branch)
        self.assertIn("pull-requests: read", commits)
        self.assertIn("contents: read", commits)
        self.assertIn("GITHUB_TOKEN: ${{ github.token }}", commits)
        self.assertNotIn("create-github-app-token", commits)
        self.assertNotIn("gateway-read-token", commits)
        self.assertNotIn("permission-pull-requests: write", commits)

    def test_apply_reauthenticates_source_issue_with_scoped_gateway_app_token(self):
        token = self.apply.split("Mint a read-only Gateway App token for source Issue verification", 1)[1].split("\n      - name:", 1)[0]
        request = self.apply.split("Re-fetch and authenticate the exact source Issue", 1)[1].split("Queue transient source Issue read failure for scheduled retry", 1)[0]
        self.assertIn("permission-issues: read", token)
        self.assertIn("permission-metadata: read", token)
        self.assertIn("repositories: ${{ github.event.repository.name }}", token)
        self.assertIn("GH_TOKEN: ${{ steps.gateway-source-issue-token.outputs.token }}", request)
        self.assertNotIn("GH_TOKEN: ${{ github.token }}", request)
        self.assertNotIn("permission-issues: write", token)
        self.assertNotIn("permission-actions: write", token)

    def test_apply_revalidates_exact_issue_and_does_not_forward_app_token(self):
        self.assertIn("EXPECTED_DIGEST",self.apply)
        self.assertIn("EXPECTED_ACTOR_ID",self.apply)
        self.assertNotIn("required_reviewers",self.apply)
        self.assertNotIn("approval queue",self.preview)
        self.assertNotIn("Record that the request was dispatched",self.preview)
        self.assertIn("workflow_call:",self.apply)
        self.assertNotIn("uses: ./.github/workflows/gateway-inbox-apply.yml",self.preview)
        self.assertIn("gateway-queue:v1",self.preview)
        self.assertNotIn("github-admin",self.apply)
        self.assertIn("permission-actions: write",self.apply)
        self.assertNotIn("search/issues",self.apply)
        self.assertIn("Reject duplicate request IDs",self.apply)
        self.assertIn("GH_APP_TOKEN:",self.apply)
        self.assertIn("GATEWAY_DISCOVERY_TOKEN: ${{ steps.gateway-audit-read-token.outputs.token || steps.gateway-source-read-token.outputs.token || steps.gateway-app-token.outputs.token }}",self.apply)
        self.assertIn("GATEWAY_APP_ID: ${{ vars.GATEWAY_APP_ID }}",self.apply)
        self.assertIn("GATEWAY_INSTALLATION_ID: ${{ steps.release-app-token.outputs.installation-id || steps.child-app-token.outputs.installation-id || steps.installation-token.outputs.installation-id || steps.app-token.outputs.installation-id }}",self.apply)
        self.assertIn("GATEWAY_APP_ID: ${{ vars.GATEWAY_APP_ID }}",self.apply)
        self.assertIn("GATEWAY_INSTALLATION_ID: ${{ steps.release-app-token.outputs.installation-id || steps.child-app-token.outputs.installation-id || steps.installation-token.outputs.installation-id || steps.app-token.outputs.installation-id }}",self.apply)
        self.assertNotIn("installation_token",self.apply.lower())

    def test_apply_executor_supports_artifact_backed_release_upload_without_issue_binary(self):
        self.assertIn("rest.releases.asset_upload_from_artifact", (ROOT/"gateway/api_contract.py").read_text(encoding="utf-8"))
        executor=(ROOT/"gateway/api_executor.py").read_text(encoding="utf-8")
        self.assertIn("gh",executor)
        self.assertIn("artifact_run_id",executor)
        self.assertIn("sha256",executor)
        self.assertIn("TemporaryDirectory",executor)
        self.assertIn("Actions: read", (ROOT/"docs/product/gateway-api-execution.md").read_text(encoding="utf-8"))

    def test_release_artifact_upload_uses_only_actions_read_and_contents_write(self):
        contract=(ROOT/"gateway/api_contract.py").read_text(encoding="utf-8")
        self.assertIn('"actions":"read","contents":"write"',contract)
        self.assertIn("artifact_run_id",contract)
        self.assertNotIn("permission-secrets:",self.apply)

    def test_preview_comment_renders_literal_status_and_posts_rejection_once(self):
        preview=(ROOT/".github/workflows/gateway-inbox-preview.yml").read_text(encoding="utf-8")
        self.assertNotIn("- Status: submitted_to_gateway_apply",preview)
        self.assertIn("gateway-queue:v1",preview)
        self.assertIn("gateway-inbox-queue.yml/dispatches",preview)
        rejected=preview.split("Report rejected request without echoing its contents",1)[1]
        self.assertEqual(rejected.count('gh api --method POST "repos/$GITHUB_REPOSITORY/issues/$ISSUE_NUMBER/comments"'),2)
        self.assertIn("gateway-preview:v1",rejected)
        self.assertIn("gateway-inbox:v1",rejected)
        self.assertIn("gateway-result-unconfirmed",rejected)
        self.assertNotIn("name=gateway-manual-review",rejected)
        self.assertIn("state_reason=not_planned",rejected)
        self.assertIn("steps.enqueue.outputs.queued != 'true'",preview)
        self.assertIn("|| 'admission'",rejected)

    def test_workflow_dispatch_receives_reauthenticated_source_issue_identity(self):
        request_step=self.apply.split("Re-fetch and authenticate the exact source Issue",1)[1].split("Queue transient source Issue read failure for scheduled retry",1)[0]
        helper=(ROOT/"scripts/fetch_gateway_source_issue.py").read_text(encoding="utf-8")
        self.assertIn("scripts/fetch_gateway_source_issue.py",request_step)
        self.assertIn('user.get("type") != "User"',helper)
        self.assertIn("actor_login={login}",helper)
        self.assertIn('output.write(f"actor_login={login}\\n")',helper)
        self.assertNotIn('output.write(f"actor_login={login}\\\\n")',helper)
        execute_step=self.apply.split("Execute only the registered GitHub API operation",1)[1].split("Publish the sanitized result",1)[0]
        self.assertIn("GATEWAY_SOURCE_ISSUE_NUMBER: ${{ inputs.issue_number }}",execute_step)
        self.assertIn("GATEWAY_ACTOR_ID: ${{ inputs.actor_id }}",execute_step)
        self.assertIn("GATEWAY_ACTOR_LOGIN: ${{ steps.request.outputs.actor_login }}",execute_step)
        cli=(ROOT/"gateway/api_cli.py").read_text(encoding="utf-8")
        self.assertIn("source_issue_number=source_issue_number_int",cli)
        self.assertIn("actor_login=actor_login",cli)

    def test_only_sanitized_result_is_written_back(self):
        self.assertIn("gateway-result:v1",self.apply)
        self.assertIn("Sensitive request data",self.apply)
        self.assertIn("GATEWAY_APP_SLUG: ${{ steps.gateway-app-token.outputs.app-slug || steps.release-app-token.outputs.app-slug || steps.installation-token.outputs.app-slug || steps.app-token.outputs.app-slug }}",self.apply)
        result_step=self.apply.split("Publish the sanitized result",1)[1].split("Close a terminal result",1)[0]
        self.assertIn("Gateway App: {app_slug}[bot]",result_step)
        self.assertIn("GH_TOKEN: ${{ github.token }}",result_step)
        self.assertNotIn("steps.gateway-app-token.outputs.token",result_step)
        fence = chr(96) * 3 + "json\\n"
        self.assertIn(fence + '" + rendered', result_step)
        self.assertIn("+'JSON result:\\n" + fence + "'+rendered+'\\n```\\n\\n'+marker", self.apply)
        self.assertNotIn('JSON result:\\n" + rendered', result_step)
        self.assertNotIn("+'JSON result:\\n'+rendered", self.apply)
        self.assertNotIn("GATEWAY_APP_ID", publisher)
        self.assertIn("GATE_RESULT: ${{ needs.pr-gate.result }}", publisher)
        self.assertIn("HEAD_SHA: ${{ github.event.pull_request.head.sha }}", publisher)
        self.assertIn('success) STATE=success', publisher)
        self.assertIn('failure) STATE=failure', publisher)
        self.assertIn('cancelled) STATE=error', publisher)
        self.assertIn('context="PR gate"', publisher)
        self.assertIn('target_url="$RUN_URL"', publisher)
        self.assertIn('gh api --method POST', publisher)
        self.assertNotIn('state="success"', publisher)

    def test_queue_recovery_and_preview_publish_credential_separated_api_usage(self):
        queue = (ROOT / ".github/workflows/gateway-inbox-queue.yml").read_text(encoding="utf-8")
        recovery = (ROOT / ".github/workflows/gateway-inbox-recovery.yml").read_text(encoding="utf-8")
        self.assertIn("GATEWAY_API_USAGE_FILE: gateway-queue-api-usage.json", queue)
        self.assertIn("GATEWAY_GH_TOKEN_CREDENTIAL_KIND: job_token", queue)
        self.assertIn("Upload sanitized queue API usage evidence", queue)
        self.assertIn("if: always() && hashFiles('gateway-queue-api-usage.json') != ''", queue)
        self.assertIn("GATEWAY_API_USAGE_FILE: gateway-recovery-api-usage.json", recovery)
        self.assertIn("GATEWAY_GH_TOKEN_CREDENTIAL_KIND: job_token", recovery)
        self.assertIn("Upload sanitized recovery API usage evidence", recovery)
        self.assertIn("Dispatch durable Apply queue scan directly from the admitted preview run", self.preview)
        self.assertIn("GH_TOKEN: ${{ github.token }}", self.preview)
        self.assertNotIn("gateway-preview-wake-api-usage.json", self.preview)

    def test_preview_checks_out_the_exact_event_revision_it_records(self):
        checkout=self.preview.split("Check out protected Gateway source",1)[1].split("Set up Python",1)[0]
        self.assertIn("ref: ${{ github.sha }}",checkout)
        self.assertNotIn("ref: main",checkout)
        self.assertIn('"gateway_sha": os.environ["GATEWAY_SHA"]',self.preview)

    def test_explicit_retry_restores_original_admission_and_blocks_manual_review(self):
        source=(ROOT/"scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        self.assertIn("restore_retry_admission_record",self.preview)
        self.assertIn('if labels & {"gateway-result-unconfirmed", "gateway-manual-review", "gateway-reconciliation-required"}:',self.preview)
        self.assertIn("retry_preview_gateway_sha",source)
        self.assertIn("retry_preview_run",source)
        self.assertIn("MANUAL_REVIEW_REQUIRED",source)
        self.assertIn("retry_authorized",source)

    def test_apply_uses_validate_contract_for_exact_request_identity(self):
        contract = self.apply.split("id: contract", 1)[1].split("\n      - name:", 1)[0]
        self.assertIn("validate-contract", contract)
        self.assertIn("--request-digest", self.apply)
        self.assertIn("--expected-request-id", contract)
        self.assertIn("--expected-digest", contract)
        self.assertIn("--expected-repository", contract)
        self.assertIn('actual_request_id.strip() != expected_request_id.strip()', self.apply)
        self.assertIn('actual_repository.strip().casefold() != expected_repository.strip().casefold()', self.apply)
        self.assertIn('actual={safe_identity(actual_request_id)}', self.apply)
        self.assertIn('actual={safe_identity(actual_repository)}', self.apply)
        self.assertNotIn('validated.get("request_id") != os.environ["EXPECTED_REQUEST_ID"]', self.apply)
        self.assertNotIn('validated.get("repository") != os.environ["EXPECTED_REPOSITORY"]', self.apply)

    def test_initialization_ruleset_gate_runs_only_for_bootstrap_adoption(self):
        step = self.apply.split(
            "Derive the exact initialization PR binding for branch Ruleset verification", 1
        )[1].split("\n      - name:", 1)[0]
        self.assertIn("steps.validate-request.outputs.operation == 'bootstrap.adoption'", step)
        self.assertIn("steps.validate-request.outputs.operation == 'bootstrap.self_adoption'", step)
        self.assertNotIn("if: success() && steps.execute.outcome == 'success'\n", step)
        self.assertNotIn("rest.pull_requests.update_branch", step)

    def test_apply_result_requires_complete_request_correlation_fields(self):
        self.assertIn("run-name: Gateway Issue Inbox / ${{ inputs.request_id }} / ${{ inputs.request_digest }} / ${{ inputs.gateway_request_id || 'queue' }}",self.apply)
        self.assertIn("gateway_request_id",self.apply)
        for field in ("queue_run_id:", "preview_run_url:", "Request digest:", "Target repository:", "Preview workflow run:", "Queue workflow run:"):
            self.assertIn(field,self.apply)

    def test_apply_preserves_admitted_gateway_sha_on_rate_limit_retry(self):
        retry=self.apply.split("Queue an explicitly rate-limited request for scheduled retry",1)[1]
        self.assertIn("GATEWAY_SHA: ${{ inputs.gateway_sha }}",retry)
        self.assertNotIn("GATEWAY_SHA: ${{ github.sha }}",retry)
        self.assertIn("PREVIEW_RUN_URL: ${{ inputs.preview_run_url }}",retry)
        self.assertIn('"preview_run":os.environ["PREVIEW_RUN_URL"]',retry)
        queue_source=(ROOT/"scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        self.assertIn("record=merge_queue_marker_history(markers)",queue_source)

    def test_gateway_inbox_control_plane_and_target_tokens_are_separate(self):
        preview = self.preview
        queue = (ROOT/".github/workflows/gateway-inbox-queue.yml").read_text(encoding="utf-8")
        apply = self.apply
        self.assertIn("issues: write", preview)
        self.assertIn("actions: write", preview)
        self.assertIn('GH_TOKEN: ${{ github.token }}', preview)
        self.assertIn('GATEWAY_APP_TOKEN: ${{ github.token }}', preview)
        if "  wake_queue:" in preview:
            preview_admission, wake_queue = preview.split("  wake_queue:", 1)
            self.assertNotIn("actions/create-github-app-token@", preview_admission)
            self.assertIn("actions/create-github-app-token@", wake_queue)
        else:
            self.assertNotIn("actions/create-github-app-token@", preview)
        self.assertIn("issues: write", queue)
        self.assertIn("pull-requests: read", queue)
        self.assertIn('GH_TOKEN: ${{ github.token }}', queue)
        self.assertIn("actions/create-github-app-token@", queue)
        self.assertIn("id: actions-read-token", queue)
        self.assertIn("permission-metadata: read", queue)
        self.assertIn("permission-actions: read", queue)
        self.assertIn('GATEWAY_ACTIONS_READ_TOKEN: ${{ steps.actions-read-token.outputs.token }}', queue)
        self.assertIn("issues: write", apply)
        self.assertIn('GH_TOKEN: ${{ github.token }}', apply)
        self.assertIn('GATEWAY_DISCOVERY_TOKEN: ${{ steps.gateway-audit-read-token.outputs.token || steps.gateway-source-read-token.outputs.token || steps.gateway-app-token.outputs.token }}', apply)
        self.assertIn('GH_APP_TOKEN: ${{ steps.release-app-token.outputs.token || steps.installation-token.outputs.token || steps.app-token.outputs.token }}', apply)
        self.assertIn('GH_TOKEN: ${{ steps.release-app-token.outputs.token || steps.installation-token.outputs.token || steps.app-token.outputs.token }}', apply)
        execute = apply.split("Execute only the registered GitHub API operation", 1)[1].split("Upload sanitized GitHub App API usage evidence", 1)[0]
        self.assertIn('GATEWAY_CURRENT_RUN_ID: ${{ github.run_id }}', execute)

    def test_dedicated_release_app_is_exact_target_operation_allowlisted_and_fail_closed(self):
        profile=self.apply.split("Validate dedicated release App profile configuration",1)[1].split("Mint a single-repository, minimum-permission GitHub App token",1)[0]
        self.assertIn("vars.GATEWAY_RELEASE_TARGET_REPOSITORY == steps.validate-request.outputs.repository",profile)
        for operation in ("workflow.dispatch","rest.environments.create","rest.environments.update","rest.rulesets.create","rest.rulesets.update"):
            self.assertIn("steps.validate-request.outputs.operation == '"+operation+"'",profile)
        self.assertIn("vars.GATEWAY_RELEASE_APP_ID",profile)
        self.assertIn("secrets.GATEWAY_RELEASE_APP_PRIVATE_KEY",profile)
        self.assertIn("must be configured as a numeric App ID",profile)
        self.assertIn("PRIVATE_KEY is missing",profile)

        token=self.apply.split("Mint a single-repository, least-privilege Release App token",1)[1].split("Mint a single-repository, minimum-permission GitHub App token",1)[0]
        self.assertIn("steps.release-app-profile.outcome == 'success'",token)
        self.assertIn("vars.GATEWAY_RELEASE_APP_ID",token)
        self.assertIn("secrets.GATEWAY_RELEASE_APP_PRIVATE_KEY",token)
        self.assertIn("repositories: ${{ steps.validate-request.outputs.repository_name }}",token)
        self.assertIn("permission-administration: ${{ steps.validate-request.outputs.permission_administration }}",token)
        self.assertIn("permission-actions: ${{ steps.validate-request.outputs.permission_actions }}",token)

        central=self.apply.split("Mint a single-repository, minimum-permission GitHub App token",1)[1].split("Mint a separate read-only target-scoped App token",1)[0]
        self.assertIn("steps.release-app-profile.outcome == 'skipped'",central)
        self.assertNotIn("steps.release-app-profile.outcome != 'success'",central)

        execute=self.apply.split("Execute only the registered GitHub API operation",1)[1].split("Upload sanitized GitHub App API usage evidence",1)[0]
        self.assertIn("steps.release-app-token.outputs.token || steps.installation-token.outputs.token || steps.app-token.outputs.token",execute)
        self.assertIn("steps.release-app-token.outcome == 'success' && vars.GATEWAY_RELEASE_APP_ID || vars.GATEWAY_APP_ID",execute)
        self.assertIn("steps.release-app-token.outputs.installation-id || steps.child-app-token.outputs.installation-id",execute)
        self.assertIn("GATEWAY_DISCOVERY_TOKEN: ${{ steps.gateway-audit-read-token.outputs.token || steps.gateway-source-read-token.outputs.token || steps.gateway-app-token.outputs.token }}",execute)

    def test_visibility_preflight_uses_gateway_repo_scoped_actions_token(self):
        helper=(ROOT/"scripts/check_target_visibility.py").read_text(encoding="utf-8")
        self.assertIn('os.environ.get("GATEWAY_APP_TOKEN", "")',helper)
        self.assertIn('GATEWAY_APP_TOKEN: ${{ github.token }}',self.preview)
        self.assertIn('GATEWAY_APP_TOKEN: ${{ github.token }}',self.apply)

    def test_inbox_is_gateway_issue_event_not_custom_chatgpt_connection(self):
        self.assertIn("issues:",self.preview)
        self.assertIn("types: [opened]",self.preview)
        self.assertIn("gateway-request:v1",self.preview)
        self.assertIn("gateway-queue:v1",self.preview)
        self.assertIn("gateway-inbox-queue.yml/dispatches",self.preview)
        self.assertNotIn("uses: ./.github/workflows/gateway-inbox-apply.yml",self.preview)
        self.assertNotIn("awaiting_gateway_environment_approval",self.preview)
        self.assertNotIn("workflow_call:",self.preview)
        self.assertNotIn("pull_request_target",self.preview)
        self.assertNotIn("MCP",self.preview)

    def test_preview_passes_reauthenticated_actor_login_to_gh023_validation(self):
        validate = self.preview.split("Validate the request contract and trusted actor",1)[1].split("Redact a private or unverified request",1)[0]
        self.assertIn("ACTOR_LOGIN: ${{ steps.extract-request.outputs.actor_login }}", validate)
        self.assertIn('--actor-login "$ACTOR_LOGIN"', validate)
        cli = (ROOT / "gateway/api_cli.py").read_text(encoding="utf-8")
        self.assertIn('values["actor_login"] = args.actor_login', cli)

    def test_contract_validation_and_duplicate_admission_precede_app_token_minting(self):
        preview_order = (
            "Extract and authenticate the exact source Issue without logging its contents",
            "Validate envelope, schema, and operation parameters",
            "Enforce visibility boundary before validation or dispatch",
            "Validate the request contract and trusted actor",
            "Reject duplicate request IDs before queue admission",
            "Persist the validated request in the shared durable Apply queue",
        )
        positions = [self.preview.index(name) for name in preview_order]
        self.assertEqual(positions, sorted(positions))

        apply_order = (
            "Re-fetch and authenticate the exact source Issue",
            "Validate envelope, schema, and operation parameters",
            "Re-check target visibility before App token creation",
            "Validate the exact request digest and request ID",
            "Reject duplicate request IDs and completed replays",
            "Mint a Gateway-repository App token for Inbox control-plane operations",
            "Mint installation-wide metadata-read token for GH-023 only",
            "Mint a single-repository, minimum-permission GitHub App token",
            "Execute only the registered GitHub API operation",
        )
        positions = [self.apply.index(name) for name in apply_order]
        self.assertEqual(positions, sorted(positions))
        self.assertIn("id: duplicate-validation", self.apply)
        for token_step in (
            "Mint a Gateway-repository App token for Inbox control-plane operations",
            "Mint installation-wide metadata-read token for GH-023 only",
            "Mint a single-repository, minimum-permission GitHub App token",
        ):
            step = self.apply.split(token_step, 1)[1].split("\n      - name:", 1)[0]
            self.assertIn("steps.duplicate-validation.outcome == 'success'", step)

        self.assertIn("Status: REJECTED", self.preview)
        self.assertIn("ERROR_STAGE:", self.preview)
        self.assertIn("ERROR_FIELD:", self.preview)
        self.assertIn("ERROR_CODE:", self.preview)
        self.assertIn("ERROR_MESSAGE:", self.preview)
        self.assertIn("Publish structured request-validation rejection", self.apply)
        privacy_cleanup = self.apply.split("  privacy-cleanup:", 1)[1]
        self.assertNotIn("actions/create-github-app-token@", privacy_cleanup)
        self.assertIn("Status: REJECTED", self.apply)
        self.assertIn("ERROR_FIELD:", self.apply)
        self.assertIn("ERROR_CODE:", self.apply)

    def test_preview_persists_initial_queue_record_and_dispatches_shared_worker(self):
        self.assertIn("actions: write",self.preview)
        self.assertIn("issues: write",self.preview)
        self.assertIn("gateway-queue:v1",self.preview)
        self.assertIn("dispatch_authorized",self.preview)
        self.assertIn("queue_reason",self.preview)
        self.assertIn("gateway-inbox-queue.yml/dispatches",self.preview)
        self.assertNotIn("uses: ./.github/workflows/gateway-inbox-apply.yml",self.preview)
        self.assertNotIn("secrets.GATEWAY_APP_PRIVATE_KEY", self.preview)
        self.assertNotIn("vars.GATEWAY_APP_ID", self.preview)
        self.assertNotIn("id: gateway-app-token", self.preview)
        dispatch = self.preview.split("Dispatch durable Apply queue scan directly from the admitted preview run", 1)[1]
        self.assertIn("if: steps.enqueue.outputs.queued == 'true'", dispatch)
        self.assertIn("GH_TOKEN: ${{ github.token }}", dispatch)
    def test_apply_dispatcher_has_only_gateway_actions_permission(self):
        queue=(ROOT/".github/workflows/gateway-inbox-queue.yml").read_text(encoding="utf-8")
        discover=queue.split("  discover:\n",1)[1]
        self.assertNotIn("  continue:\n",queue)
        self.assertNotIn("needs: discover",queue)
        self.assertIn("runs-on: ubuntu-latest",discover)
        self.assertIn("timeout-minutes: 10",discover)
        self.assertIn("contents: read",discover)
        self.assertIn("issues: write",discover)
        self.assertIn("actions: write",discover)
        self.assertIn("pull-requests: read",discover)
        self.assertNotIn("contents: write",discover)
        self.assertNotIn("pull-requests: write",discover)
        self.assertIn("scripts/dispatch_gateway_apply.py",discover)
        self.assertIn("id: dispatch-apply",discover)
        self.assertIn("id: upload",discover)
        self.assertIn("id: wakeup",discover)
        self.assertIn("Dispatch the next serialized queue scan",discover)
        self.assertIn("Dispatch target lifecycle observer without holding queue serialization",discover)
        self.assertIn("steps.scan.outcome == 'success'",discover)
        self.assertNotIn("Check out the protected Gateway source for the continuation decision",queue)
        self.assertNotIn("  apply:\n",queue)
        self.assertNotIn("uses: ./.github/workflows/gateway-inbox-apply.yml",queue)
        self.assertIn("issues: write", self.apply.split("  execute:\n",1)[1].split("  privacy-cleanup:\n",1)[0])
        self.assertIn("issues: write", self.apply.split("  privacy-cleanup:\n",1)[1])
        self.assertIn("actions: write", self.apply.split("  privacy-cleanup:",1)[1])
        self.assertNotIn("uses: ./.github/workflows/gateway-inbox-apply.yml", self.preview)
    def test_apply_uses_gateway_repo_secret_without_environment_gate(self):
        self.assertNotIn("name: github-admin",self.apply)
        self.assertIn("secrets.GATEWAY_APP_PRIVATE_KEY",self.apply)
        self.assertIn("vars.GATEWAY_APP_ID",self.apply)
        self.assertIn("actions/create-github-app-token@",self.apply)
        self.assertIn("repository_name",self.apply)
        self.assertIn("permission-metadata: read",self.apply)
        self.assertNotIn("permission-environments:",self.apply)
        self.assertNotIn("permission-secrets:",self.apply)
        self.assertNotIn("environment:",self.apply)

    def test_gh023_uses_installation_wide_metadata_only_token_and_authenticated_owner(self):
        installation = self.apply.split("Mint installation-wide metadata-read token for GH-023 only",1)[1].split("Mint a single-repository",1)[0]
        self.assertIn("steps.validate-request.outputs.operation == 'rest.installation.repositories.list'", installation)
        self.assertIn("outputs.installation_owner", installation)
        self.assertIn("permission-metadata: read", installation)
        self.assertNotIn("repositories:", installation)
        self.assertNotIn("permission-contents:", installation)
        self.assertIn("--actor-login \"$ACTOR_LOGIN\"", self.apply)
        validate = self.apply.split("Validate the exact request digest and request ID",1)[1].split("Reject duplicate request IDs",1)[0]
        self.assertIn("ACTOR_LOGIN: ${{ steps.request.outputs.actor_login }}", validate)
        execute = self.apply.split("Execute only the registered GitHub API operation",1)[1].split("Publish the sanitized result",1)[0]
        self.assertIn("steps.release-app-token.outputs.token || steps.installation-token.outputs.token || steps.app-token.outputs.token", execute)
        self.assertIn("steps.release-app-token.outputs.installation-id || steps.child-app-token.outputs.installation-id || steps.installation-token.outputs.installation-id || steps.app-token.outputs.installation-id", execute)

    def test_gh023_generates_a_short_lived_app_jwt_only_for_the_validated_operation(self):
        jwt_step = self.apply.split("Generate short-lived App JWT for GH-023 installation permission audit", 1)[1].split("Mint a single-repository", 1)[0]
        self.assertIn("steps.validate-request.outputs.operation == 'rest.installation.repositories.list'", jwt_step)
        self.assertIn("pip install --disable-pip-version-check -r requirements-collection.txt", jwt_step)
        self.assertIn("jwt.encode(", jwt_step)
        self.assertIn('"exp": now + 540', jwt_step)
        self.assertIn('"iss": os.environ["GATEWAY_APP_ID"]', jwt_step)
        self.assertIn("::add-mask::", jwt_step)
        self.assertIn("GITHUB_OUTPUT", jwt_step)
        execute = self.apply.split("Execute only the registered GitHub API operation", 1)[1].split("Publish the sanitized result", 1)[0]
        self.assertIn("GATEWAY_APP_JWT: ${{ steps.app-installation-jwt.outputs.token }}", execute)
        self.assertIn("steps.app-installation-jwt.outcome == 'success'", execute)

    def test_bootstrap_child_keeps_its_separate_target_scoped_read_token(self):
        child = self.apply.split("Mint a separate read-only target-scoped App token for Gateway Child",1)[1].split("Check out the exact public Bootstrap engine/source commit",1)[0]
        self.assertIn("steps.app-token.outcome == 'success'", child)
        self.assertIn("repositories: ${{ steps.validate-request.outputs.repository_name }}", child)
        self.assertIn("permission-metadata: read", child)
        self.assertIn("permission-contents: read", child)
        execute = self.apply.split("Execute only the registered GitHub API operation",1)[1].split("Publish the sanitized result",1)[0]
        self.assertIn("steps.child-app-token.outcome == 'success'", execute)
        self.assertIn("GATEWAY_CHILD_APP_TOKEN: ${{ steps.child-app-token.outputs.token }}", execute)

    def test_self_adoption_skips_gateway_child_token_and_installation_check(self):
        child = self.apply.split("Mint a separate read-only target-scoped App token for Gateway Child",1)[1].split("Check out the exact public Bootstrap engine/source commit",1)[0]
        self.assertIn("steps.validate-request.outputs.operation == 'bootstrap.adoption'", child)
        self.assertNotIn("inputs.operation == 'bootstrap.self_adoption'", child)
        execute = self.apply.split("Execute only the registered GitHub API operation",1)[1].split("Publish the sanitized result",1)[0]
        self.assertIn("steps.validate-request.outputs.operation != 'bootstrap.adoption' || (steps.child-app-token.outcome == 'success' && steps.gateway-source-read-token.outcome == 'success')", execute)
        self.assertIn("GATEWAY_CHILD_APP_TOKEN: ${{ steps.child-app-token.outputs.token }}", execute)

    def test_child_token_installation_identity_is_checked_and_used(self):
        self.assertIn("PARENT_INSTALLATION_ID: ${{ steps.app-token.outputs.installation-id }}", self.apply)
        self.assertIn("CHILD_INSTALLATION_ID: ${{ steps.child-app-token.outputs.installation-id }}", self.apply)
        self.assertIn("GATEWAY_CHILD_INSTALLATION_MISMATCH", self.apply)
        verification = self.apply.split("Verify Parent and Child tokens share the target installation", 1)[1].split("Check out the exact public Bootstrap engine/source commit", 1)[0]
        self.assertIn("tr -d '[:space:]'", verification)
        self.assertIn('[[ "$parent_installation_id" =~ ^[0-9]+$ ]]', verification)
        self.assertIn('[[ "$child_installation_id" =~ ^[0-9]+$ ]]', verification)
        self.assertIn('"$parent_installation_id" != "$child_installation_id"', verification)
        self.assertIn("printf 'Parent installation ID: %s\\n'", verification)
        self.assertIn("printf 'Child installation ID: %s\\n'", verification)
        self.assertLess(verification.index("Parent installation ID:"), verification.index("if ! [["))
        self.assertLess(verification.index("Child installation ID:"), verification.index("if ! [["))
        self.assertNotIn("GATEWAY_APP_TOKEN", verification)
        self.assertIn("Verified target installation ID", verification)
        self.assertIn(
            "GATEWAY_INSTALLATION_ID: ${{ steps.release-app-token.outputs.installation-id || steps.child-app-token.outputs.installation-id || steps.installation-token.outputs.installation-id || steps.app-token.outputs.installation-id }}",
            self.apply,
        )

    def test_gh023_result_is_never_silently_truncated(self):
        publish = self.apply.split("Publish the sanitized result to the source Issue",1)[1].split("Close a terminal result",1)[0]
        self.assertIn('result.get("operation") == "rest.installation.repositories.list"', publish)
        self.assertIn("refusing to publish a partial inventory", publish)

    def test_apply_forwards_actions_variables_permission_to_app_token(self):
        central = self.apply.split("Mint a single-repository, minimum-permission GitHub App token",1)[1].split("Mint a separate read-only target-scoped App token",1)[0]
        self.assertIn(
            "permission-actions-variables: ${{ steps.validate-request.outputs.permission_actions_variables }}",
            central,
        )
        contract=(ROOT/"gateway/api_contract.py").read_text(encoding="utf-8")
        self.assertIn('"actions_variables": "actions-variables"', contract)
        self.assertIn('"actions_variables":"read"', contract)
        self.assertIn('"actions_variables":"write"', contract)

    def test_apply_forwards_workflows_permission_to_app_token_only_when_derived(self):
        self.assertIn(
            "permission-workflows: ${{ steps.validate-request.outputs.permission_workflows }}",
            self.apply,
        )
        contract=(ROOT/"gateway/api_contract.py").read_text(encoding="utf-8")
        self.assertIn('"workflows": "workflows"', contract)
        self.assertIn('permissions = {**permissions, "workflows": "write"}', contract)
        self.assertIn("permission-pages: ${{ steps.validate-request.outputs.permission_pages }}", self.apply)
        self.assertIn('"pages": "pages"', contract)
        self.assertIn('"pages": "write", "administration": "write"', contract)

    def test_policy_issue_and_commit_reads_use_job_scoped_token(self):
        policy = (ROOT / ".github/workflows/policy.yml").read_text(encoding="utf-8")
        branch = policy.split("  branch-name:", 1)[1].split("  commit-messages:", 1)[0]
        commits = policy.split("  commit-messages:", 1)[1].split("  pr-gate:", 1)[0]
        self.assertIn("issues: read", branch)
        self.assertIn("GITHUB_TOKEN: ${{ github.token }}", branch)
        self.assertNotIn("create-github-app-token", branch)
        self.assertNotIn("permission-issues: read", branch)
        self.assertNotIn("steps.gateway-read-token.outputs.token", branch)
        self.assertIn("pull-requests: read", commits)
        self.assertIn("contents: read", commits)
        self.assertIn("GITHUB_TOKEN: ${{ github.token }}", commits)
        self.assertNotIn("create-github-app-token", commits)
        self.assertNotIn("gateway-read-token", commits)
        self.assertNotIn("permission-pull-requests: write", commits)

    def test_apply_reauthenticates_source_issue_with_scoped_gateway_app_token(self):
        token = self.apply.split("Mint a read-only Gateway App token for source Issue verification", 1)[1].split("\n      - name:", 1)[0]
        request = self.apply.split("Re-fetch and authenticate the exact source Issue", 1)[1].split("Queue transient source Issue read failure for scheduled retry", 1)[0]
        self.assertIn("permission-issues: read", token)
        self.assertIn("permission-metadata: read", token)
        self.assertIn("repositories: ${{ github.event.repository.name }}", token)
        self.assertIn("GH_TOKEN: ${{ steps.gateway-source-issue-token.outputs.token }}", request)
        self.assertNotIn("GH_TOKEN: ${{ github.token }}", request)
        self.assertNotIn("permission-issues: write", token)
        self.assertNotIn("permission-actions: write", token)

    def test_apply_revalidates_exact_issue_and_does_not_forward_app_token(self):
        self.assertIn("EXPECTED_DIGEST",self.apply)
        self.assertIn("EXPECTED_ACTOR_ID",self.apply)
        self.assertNotIn("required_reviewers",self.apply)
        self.assertNotIn("approval queue",self.preview)
        self.assertNotIn("Record that the request was dispatched",self.preview)
        self.assertIn("workflow_call:",self.apply)
        self.assertNotIn("uses: ./.github/workflows/gateway-inbox-apply.yml",self.preview)
        self.assertIn("gateway-queue:v1",self.preview)
        self.assertNotIn("github-admin",self.apply)
        self.assertIn("permission-actions: write",self.apply)
        self.assertNotIn("search/issues",self.apply)
        self.assertIn("Reject duplicate request IDs",self.apply)
        self.assertIn("GH_APP_TOKEN:",self.apply)
        self.assertIn("GATEWAY_DISCOVERY_TOKEN: ${{ steps.gateway-audit-read-token.outputs.token || steps.gateway-source-read-token.outputs.token || steps.gateway-app-token.outputs.token }}",self.apply)
        self.assertIn("GATEWAY_APP_ID: ${{ vars.GATEWAY_APP_ID }}",self.apply)
        self.assertIn("GATEWAY_INSTALLATION_ID: ${{ steps.release-app-token.outputs.installation-id || steps.child-app-token.outputs.installation-id || steps.installation-token.outputs.installation-id || steps.app-token.outputs.installation-id }}",self.apply)
        self.assertIn("GATEWAY_APP_ID: ${{ vars.GATEWAY_APP_ID }}",self.apply)
        self.assertIn("GATEWAY_INSTALLATION_ID: ${{ steps.release-app-token.outputs.installation-id || steps.child-app-token.outputs.installation-id || steps.installation-token.outputs.installation-id || steps.app-token.outputs.installation-id }}",self.apply)
        self.assertNotIn("installation_token",self.apply.lower())

    def test_apply_executor_supports_artifact_backed_release_upload_without_issue_binary(self):
        self.assertIn("rest.releases.asset_upload_from_artifact", (ROOT/"gateway/api_contract.py").read_text(encoding="utf-8"))
        executor=(ROOT/"gateway/api_executor.py").read_text(encoding="utf-8")
        self.assertIn("gh",executor)
        self.assertIn("artifact_run_id",executor)
        self.assertIn("sha256",executor)
        self.assertIn("TemporaryDirectory",executor)
        self.assertIn("Actions: read", (ROOT/"docs/product/gateway-api-execution.md").read_text(encoding="utf-8"))

    def test_release_artifact_upload_uses_only_actions_read_and_contents_write(self):
        contract=(ROOT/"gateway/api_contract.py").read_text(encoding="utf-8")
        self.assertIn('"actions":"read","contents":"write"',contract)
        self.assertIn("artifact_run_id",contract)
        self.assertNotIn("permission-secrets:",self.apply)

    def test_preview_comment_renders_literal_status_and_posts_rejection_once(self):
        preview=(ROOT/".github/workflows/gateway-inbox-preview.yml").read_text(encoding="utf-8")
        self.assertNotIn("- Status: submitted_to_gateway_apply",preview)
        self.assertIn("gateway-queue:v1",preview)
        self.assertIn("gateway-inbox-queue.yml/dispatches",preview)
        rejected=preview.split("Report rejected request without echoing its contents",1)[1]
        self.assertEqual(rejected.count('gh api --method POST "repos/$GITHUB_REPOSITORY/issues/$ISSUE_NUMBER/comments"'),2)
        self.assertIn("gateway-preview:v1",rejected)
        self.assertIn("gateway-inbox:v1",rejected)
        self.assertIn("gateway-result-unconfirmed",rejected)
        self.assertNotIn("name=gateway-manual-review",rejected)
        self.assertIn("state_reason=not_planned",rejected)
        self.assertIn("steps.enqueue.outputs.queued != 'true'",preview)
        self.assertIn("|| 'admission'",rejected)

    def test_workflow_dispatch_receives_reauthenticated_source_issue_identity(self):
        request_step=self.apply.split("Re-fetch and authenticate the exact source Issue",1)[1].split("Queue transient source Issue read failure for scheduled retry",1)[0]
        helper=(ROOT/"scripts/fetch_gateway_source_issue.py").read_text(encoding="utf-8")
        self.assertIn("scripts/fetch_gateway_source_issue.py",request_step)
        self.assertIn('user.get("type") != "User"',helper)
        self.assertIn("actor_login={login}",helper)
        self.assertIn('output.write(f"actor_login={login}\\n")',helper)
        self.assertNotIn('output.write(f"actor_login={login}\\\\n")',helper)
        execute_step=self.apply.split("Execute only the registered GitHub API operation",1)[1].split("Publish the sanitized result",1)[0]
        self.assertIn("GATEWAY_SOURCE_ISSUE_NUMBER: ${{ inputs.issue_number }}",execute_step)
        self.assertIn("GATEWAY_ACTOR_ID: ${{ inputs.actor_id }}",execute_step)
        self.assertIn("GATEWAY_ACTOR_LOGIN: ${{ steps.request.outputs.actor_login }}",execute_step)
        cli=(ROOT/"gateway/api_cli.py").read_text(encoding="utf-8")
        self.assertIn("source_issue_number=source_issue_number_int",cli)
        self.assertIn("actor_login=actor_login",cli)

    def test_only_sanitized_result_is_written_back(self):
        self.assertIn("gateway-result:v1",self.apply)
        self.assertIn("Sensitive request data",self.apply)
        self.assertIn("GATEWAY_APP_SLUG: ${{ steps.gateway-app-token.outputs.app-slug || steps.release-app-token.outputs.app-slug || steps.installation-token.outputs.app-slug || steps.app-token.outputs.app-slug }}",self.apply)
        result_step=self.apply.split("Publish the sanitized result",1)[1].split("Close a terminal result",1)[0]
        self.assertIn("Gateway App: {app_slug}[bot]",result_step)
        self.assertIn("GH_TOKEN: ${{ github.token }}",result_step)
        self.assertNotIn("steps.gateway-app-token.outputs.token",result_step)
        fence = chr(96) * 3 + "json\\n"
        self.assertIn(fence + '" + rendered', result_step)
        self.assertIn("+'JSON result:\\n" + fence + "'+rendered+'\\n```\\n\\n'+marker",self.apply)
        self.assertNotIn('JSON result:\\n" + rendered',result_step)
        self.assertNotIn("+'JSON result:\\n'+rendered",self.apply)
        self.assertIn('re.fullmatch(r"[A-Za-z0-9-]+",app_slug)',result_step)
        self.assertNotIn("GATEWAY_APP_PRIVATE_KEY",result_step)
        self.assertNotIn("GH_APP_TOKEN",result_step)
        failure_step=self.apply.split("Publish a sanitized failure result",1)[1].split("Recover and publish",1)[0]
        recovery_step=self.apply.split("Recover and publish the preserved executor result",1)[1]
        self.assertIn("GH_TOKEN: ${{ github.token }}",failure_step)
        self.assertIn("GH_TOKEN: ${{ github.token }}",recovery_step)
        self.assertNotIn("GATEWAY_APP_SLUG",failure_step)


    def test_queue_worker_is_fifo_and_accepts_initial_or_retry_records(self):
        queue=(ROOT/".github/workflows/gateway-inbox-queue.yml").read_text(encoding="utf-8")
        worker=(ROOT/"scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        self.assertIn("run: python scripts/dispatch_gateway_apply.py",queue)
        self.assertIn("gateway-inbox-state-reconciliation",queue)
        self.assertIn("is_gateway_request_issue(issue)",worker)
        self.assertIn("labels=gateway-request",worker)
        queue_comment = 'gh api --method POST "repos/$GITHUB_REPOSITORY/issues/$ISSUE_NUMBER/comments"'
        self.assertLess(self.preview.index("labels[]="), self.preview.index(queue_comment))
        self.assertIn("GATEWAY_REPOSITORY_ID: ${{ github.repository_id }}",queue)
        self.assertIn('issues.sort(key=lambda item:(str(item.get("created_at","")),int(item.get("number",0))))',worker)
        self.assertIn("def dispatch_is_authorized(record",worker)
        self.assertIn('record.get("status") in {"manual_review","MANUAL_REVIEW_REQUIRED"}',worker)
        self.assertIn('record.get("retry_safe") is True',worker)
        self.assertIn('dispatch_authorized=False',worker)
    def test_preview_never_bypasses_the_durable_queue(self):
        preview=(ROOT/".github/workflows/gateway-inbox-preview.yml").read_text(encoding="utf-8")
        queue=(ROOT/".github/workflows/gateway-inbox-queue.yml").read_text(encoding="utf-8")
        self.assertNotIn("uses: ./.github/workflows/gateway-inbox-apply.yml",preview)
        self.assertIn("gateway-queue:v1",preview)
        self.assertIn("gateway-inbox-queue.yml/dispatches",preview)
        self.assertIn("run: python scripts/dispatch_gateway_apply.py",queue)
        self.assertIn("gateway-inbox-state-reconciliation",queue)
    def test_acceptance_probe_is_read_only_and_correlatable(self):
        probe=(ROOT/".github/workflows/gateway-acceptance-probe.yml").read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:",probe)
        self.assertIn("run-name: Gateway Acceptance Probe / ${{ inputs.gateway_request_id }}",probe)
        self.assertIn("type: choice",probe)
        self.assertIn("if: inputs.mode == 'hold'",probe)
        self.assertIn("sleep 180",probe)
        self.assertIn("contents: read",probe)
        self.assertNotIn("secrets.",probe)
        self.assertNotIn("actions: write",probe)

    def test_bootstrap_adoption_apply_is_target_serialized_and_idempotency_checked(self):
        guard=self.apply.split("Reject duplicate request IDs and completed replays",1)[1].split("Mint a Gateway-repository App token for Inbox control-plane operations",1)[0]
        helper=(ROOT/"scripts/check_duplicate_request.py").read_text(encoding="utf-8")
        self.assertIn("scripts/check_duplicate_request.py",guard)
        self.assertIn('params.get("operation") in {"apply", "template_update_apply"}',helper)
        self.assertIn('params.get("idempotency_key") == idempotency_key',helper)
        self.assertIn("DUPLICATE_IDEMPOTENCY_KEY",helper)
        self.assertIn("gateway-target-apply-${{ inputs.repository }}",self.apply)
        self.assertIn("IDEMPOTENCY_KEY: ${{ steps.request.outputs.idempotency_key }}",self.preview)

    def test_bootstrap_adoption_checks_out_only_the_gateway_approved_source(self):
        checkout=self.apply.split("Check out the exact public Bootstrap engine/source commit",1)[1].split("Execute only the registered GitHub API operation",1)[0]
        self.assertIn("repository: mojtaba-arvin/github-repository-bootstrap",checkout)
        self.assertIn("ref: ${{ steps.bootstrap-source-ref.outputs.ref }}",checkout)
        self.assertIn("fetch-depth: 0",checkout)
        self.assertIn("persist-credentials: false",checkout)
        executor=(ROOT/"gateway/bootstrap_adoption.py").read_text(encoding="utf-8")
        self.assertIn("BOOTSTRAP_SOURCE_COMMIT",executor)
        self.assertIn("composite_plan_digest",executor)
        self.assertIn("gateway_child_result=child_result",executor)
        self.assertIn("read_back_verified",executor)

    def test_self_adoption_checks_out_the_separate_pinned_engine_revision(self):
        selector = self.apply.split("Select the immutable Bootstrap engine checkout revision", 1)[1].split("Reject duplicate request IDs", 1)[0]
        self.assertIn("BOOTSTRAP_SELF_ADOPTION_ENGINE_COMMIT", selector)
        self.assertIn('operation == "bootstrap.self_adoption" else request_source', selector)
        self.assertIn("steps.bootstrap-source-ref.outputs.ref", self.apply)
        executor = (ROOT / "gateway/bootstrap_self_adoption.py").read_text(encoding="utf-8")
        self.assertIn("BOOTSTRAP_SELF_ADOPTION_ENGINE_COMMIT", executor)
        self.assertIn("BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT", executor)

    def test_bootstrap_target_writes_use_the_same_app_installation_token_not_github_token(self):
        execute_step=self.apply.split("Execute only the registered GitHub API operation",1)[1].split("Publish the sanitized result",1)[0]
        self.assertIn("GH_APP_TOKEN: ${{ steps.release-app-token.outputs.token || steps.installation-token.outputs.token || steps.app-token.outputs.token }}",execute_step)
        self.assertIn("GH_TOKEN: ${{ steps.release-app-token.outputs.token || steps.installation-token.outputs.token || steps.app-token.outputs.token }}",execute_step)
        self.assertIn("GATEWAY_DISCOVERY_TOKEN: ${{ steps.gateway-audit-read-token.outputs.token || steps.gateway-source-read-token.outputs.token || steps.gateway-app-token.outputs.token }}",execute_step)
        adapter=(ROOT/"gateway/bootstrap_adoption.py").read_text(encoding="utf-8")
        self.assertIn('os.environ.get("GH_TOKEN") != target_app_token',adapter)
        self.assertIn('os.environ.get("GH_APP_TOKEN") != target_app_token',adapter)
        cli=(ROOT/"gateway/api_cli.py").read_text(encoding="utf-8")
        self.assertIn('request.operation in {"gateway.instance.qualify", "bootstrap.adoption", "bootstrap.self_adoption", "rest.installation.repositories.list", "workflow.dispatch"}',cli)
        executor=(ROOT/"gateway/api_executor.py").read_text(encoding="utf-8")
        self.assertIn("target_app_token=token",executor)
        self.assertIn("target_repository_id=repository_id",executor)

    def test_request_id_deduplication_uses_exact_identifiers_not_prefix_matches(self):
        helper=(ROOT/"scripts/check_duplicate_request.py").read_text(encoding="utf-8")
        self.assertIn("re.escape(request_id)",helper)
        self.assertIn("== request_id",helper)
        self.assertIn('payload.get("request_id")',helper)
        self.assertNotIn('request_id in (item.get("body") or "")',helper)

    def test_terminal_results_are_closed_only_after_queue_reconciliation(self):
        self.assertIn("id: publish-result", self.apply)
        success = self.apply.split("Publish the sanitized result to the source Issue", 1)[1].split("Publish structured request-validation rejection", 1)[0]
        failure = self.apply.split("Publish a sanitized failure result", 1)[1].split("  privacy-cleanup:", 1)[0]
        expected_token = "GH_TOKEN: ${{ github.token }}"
        self.assertIn(expected_token, success)
        self.assertIn(expected_token, failure)
        self.assertNotIn("steps.gateway-app-token.outputs.token", success)
        self.assertNotIn("steps.gateway-app-token.outputs.token", failure)
        self.assertIn("GATEWAY_APP_SLUG: ${{ steps.gateway-app-token.outputs.app-slug || steps.release-app-token.outputs.app-slug || steps.installation-token.outputs.app-slug || steps.app-token.outputs.app-slug }}", success)
        self.assertIn("id: publish-failure", self.apply)
        self.assertNotIn("Close a terminal result", self.apply)
        queue_script = (ROOT / "scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        self.assertIn("def close_terminal_issue", queue_script)
        self.assertIn('close_terminal_issue(token,owner,name,issue["number"],reconciled.get("terminal_status"),reconciled.get("terminal_result_payload"),issue_labels=issue.get("labels",[]))', queue_script)
        self.assertIn('{"state":"closed","state_reason":reason,"assignees":[]}', queue_script)

    def test_apply_result_carries_parent_queue_run_correlation(self):
        self.assertIn("queue_run_id:", self.apply)
        self.assertIn("QUEUE_RUN_URL: ${{ github.server_url }}/${{ github.repository }}/actions/runs/${{ inputs.queue_run_id }}", self.apply)
        self.assertIn("Queue workflow run:", self.apply)

    def test_terminal_queue_label_cleanup_uses_observed_inventory(self):
        queue_script = (ROOT / "scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        self.assertIn('if label not in issue_labels:', queue_script)
        self.assertGreaterEqual(queue_script.count('if stale_label not in issue_labels:'), 2)

    def test_apply_keeps_gateway_request_index_until_queue_marker_terminal(self):
        success = self.apply.split("Close the source Issue after a publishable successful result", 1)[1].split("\n      - name:", 1)[0]
        failure = self.apply.split("Close the source Issue after a deterministic terminal failure", 1)[1].split("\n      - name:", 1)[0]
        self.assertNotIn("labels/gateway-request", success)
        self.assertNotIn("labels/gateway-request", failure)
        queue_script = (ROOT / "scripts/process_gateway_queue.py").read_text(encoding="utf-8")
        reconciliation = queue_script.split("reconciled=terminal_record", 1)[1].split('if scan_mode=="manual_review"', 1)[0]
        self.assertIn("issue_labels=issue.get(\"labels\",[])", reconciliation)
        close_function = queue_script.split("def close_terminal_issue", 1)[1].split("def lease_run_action", 1)[0]
        self.assertIn('"gateway-request"', close_function)
        self.assertIn('"issue_labels":[label.get("name") for label in issue.get("labels",[]) if isinstance(label,dict) and isinstance(label.get("name"),str)]', queue_script)
        dispatch_script = (ROOT / "scripts/dispatch_gateway_apply.py").read_text(encoding="utf-8")
        self.assertIn('issue_labels=request.get("issue_labels", [])', dispatch_script)

    def test_legacy_pre_executor_verification_has_only_gateway_actions_read(self):
        execute = self.apply.split("  execute:\n", 1)[1].split("  privacy-cleanup:", 1)[0]
        permissions = execute.split("    permissions:\n", 1)[1].split("    steps:", 1)[0]
        self.assertIn("actions: read", permissions)
        self.assertNotIn("actions: write", permissions)

    def test_failure_result_distinguishes_pre_and_post_executor_outcomes(self):
        failure = self.apply.split("Publish a sanitized failure result", 1)[1].split("  privacy-cleanup:", 1)[0]
        self.assertIn("steps.execute.outcome == 'skipped' && 'PRE_EXECUTION_FAILURE'", failure)
        self.assertIn("steps.execute.outcome == 'success' && 'POST_EXECUTION_FAILURE'", failure)
        self.assertIn("EXECUTOR_OUTCOME: ${{ steps.execute.outcome || 'unknown' }}", failure)
        self.assertIn('("Executor outcome", os.environ.get("EXECUTOR_OUTCOME", "unknown"))', failure)

    def test_requester_ack_is_author_authenticated_and_preserves_audit_issue(self):
        ack=(ROOT/".github/workflows/gateway-inbox-ack.yml").read_text(encoding="utf-8")
        self.assertIn("issue_comment:", ack)
        self.assertIn("github.event.comment.user.id == github.event.issue.user.id", ack)
        self.assertIn("only the original requester", ack)
        self.assertIn("gateway-result:v1", ack)
        self.assertIn("dispatched_unmatched", ack)
        self.assertIn("gateway-ack:v1", ack)
        self.assertIn("state=closed", ack)
        self.assertNotIn("state=deleted", ack)
        self.assertIn("Issue remains as the audit record", ack)

if __name__ == "__main__":
    unittest.main()

    def test_preview_queue_preserves_release_bundle_idempotency_key_and_target_scope(self):
        preview = (ROOT / ".github/workflows/gateway-inbox-preview.yml").read_text(encoding="utf-8")
        self.assertIn('request.operation in {"gateway.instance.qualify", "bootstrap.adoption", "bootstrap.self_adoption", "rest.installation.repositories.list"}', (ROOT / "gateway/api_cli.py").read_text(encoding="utf-8"))
        self.assertIn('"$OPERATION" == "rest.releases.publish_bundle"', preview)
        self.assertIn('idempotency_key: ${{ steps.request.outputs.idempotency_key }}', preview)
        self.assertIn('--target-repository "$TARGET_REPOSITORY"', preview)
        claim = (ROOT / "scripts/acquire_gateway_claim.py").read_text(encoding="utf-8")
        self.assertIn('"rest.releases.publish_bundle"', claim)

    def test_one_command_release_preview_derives_and_searches_idempotency(self):
        preview = (ROOT / ".github/workflows/gateway-inbox-preview.yml").read_text(encoding="utf-8")
        apply = (ROOT / ".github/workflows/gateway-inbox-apply.yml").read_text(encoding="utf-8")
        cli = (ROOT / "gateway/api_cli.py").read_text(encoding="utf-8")
        claims = (ROOT / "scripts/acquire_gateway_claim.py").read_text(encoding="utf-8")
        duplicate = (ROOT / "scripts/check_duplicate_request.py").read_text(encoding="utf-8")
        self.assertIn('"rest.releases.publish_from_workflow"', cli)
        self.assertIn('"$OPERATION" == "rest.releases.publish_from_workflow"', preview)
        self.assertIn('in:comments', preview)
        self.assertIn('in:comments', apply)
        self.assertIn('"$OPERATION" == "rest.releases.publish_from_workflow"', apply)
        self.assertIn("release_workflow_idempotency_key", claims)
        self.assertIn("release_workflow_idempotency_key", duplicate)
        self.assertIn("gateway-target-apply-${{ inputs.repository }}-${{ inputs.idempotency_key || inputs.request_id }}", apply)

    def test_apply_retries_transient_source_issue_reads_and_queues_the_same_request(self):
        source_read = self.apply.split("Re-fetch and authenticate the exact source Issue", 1)[1].split(
            "Validate envelope, schema, and operation parameters", 1
        )[0]
        self.assertIn("continue-on-error: true", source_read)
        self.assertIn("scripts/fetch_gateway_source_issue.py", source_read)
        self.assertIn("Queue transient source Issue read failure for scheduled retry", source_read)
        self.assertIn("steps.request.outputs.error_retryable == 'true'", source_read)
        self.assertIn("Fail non-retryable source Issue read failures", source_read)
        self.assertIn("gateway-queue:v1", source_read)
        self.assertIn('"retry_safe":True', source_read)
        self.assertIn('"queue_reason":"source_issue_read"', source_read)
        for field in ('REQUEST_ID', 'REQUEST_DIGEST', 'ACTOR_ID', 'IDEMPOTENCY_KEY',
                      'GATEWAY_SHA', 'PREVIEW_RUN_URL'):
            self.assertIn(field, source_read)
        self.assertIn("Status: UPSTREAM_ERROR", source_read)
        self.assertIn("Stage: source_issue_read", source_read)
        self.assertIn("Retryable: true", source_read)
        failure = self.apply.split("Publish a sanitized failure result", 1)[1]
        for field in ("steps.request.outputs.error_category", "steps.request.outputs.error_code",
                      "steps.request.outputs.error_http_status", "steps.request.outputs.error_stage",
                      "steps.request.outputs.error_retryable", "steps.request.outputs.error_summary"):
            self.assertIn(field, failure)

    def test_source_issue_retry_helper_retries_only_502_503_504(self):
        helper = (ROOT / "scripts/fetch_gateway_source_issue.py").read_text(encoding="utf-8")
        self.assertIn("TRANSIENT_STATUSES = frozenset({502, 503, 504})", helper)
        self.assertIn("LOCAL_RETRY_DELAYS = (1, 2)", helper)
        self.assertIn("MAX_RETRY_AFTER_SECONDS = 900", helper)
        self.assertIn('error_stage": "source_issue_read"', helper)
        self.assertIn('"error_retryable": str(error.retryable).lower()', helper)

class GatewayTemplateUpdateWorkflowTests(unittest.TestCase):
    def test_template_update_reuses_separate_child_token_and_blocks_idempotency_replay(self):
        apply = (ROOT / ".github/workflows/gateway-inbox-apply.yml").read_text(encoding="utf-8")
        self.assertIn("steps.validate-request.outputs.operation == 'bootstrap.adoption'", apply)
        self.assertIn("GATEWAY_CHILD_APP_TOKEN: ${{ steps.child-app-token.outputs.token }}", apply)
        helper = (ROOT / "scripts/check_duplicate_request.py").read_text(encoding="utf-8")
        self.assertIn('params.get("operation") in {"apply", "template_update_apply"}', helper)
        self.assertIn('params.get("idempotency_key") == idempotency_key', helper)
        self.assertIn("scripts/check_duplicate_request.py", apply)
        self.assertIn("steps.validate-request.outputs.operation != 'bootstrap.adoption' || (steps.child-app-token.outcome == 'success' && steps.gateway-source-read-token.outcome == 'success')", apply)



class ReleaseAppProfileWorkflowTests(unittest.TestCase):
    def test_release_publish_uses_dedicated_release_app_profile(self):
        workflow = (ROOT / ".github/workflows/gateway-inbox-apply.yml").read_text(encoding="utf-8")
        self.assertIn("steps.validate-request.outputs.operation == 'rest.releases.publish'", workflow)


class GatewayStateReconciliationConcurrencyTests(unittest.TestCase):
    def test_every_state_writer_preserves_pending_single_writer_runs(self):
        workflow_paths = (
            ".github/workflows/gateway-inbox-queue.yml",
            ".github/workflows/gateway-inbox-batch-admission.yml",
            ".github/workflows/gateway-inbox-batch-admission-recovery.yml",
            ".github/workflows/gateway-inbox-batch-queue.yml",
        )
        for path in workflow_paths:
            with self.subTest(path=path):
                workflow = (ROOT / path).read_text(encoding="utf-8")
                self.assertIn("gateway-inbox-state-reconciliation", workflow)
                self.assertIn("queue: max", workflow)
                self.assertIn("cancel-in-progress: false", workflow)
        self.assertIn("Issue markers and the recovery scanner remain authoritative", (ROOT / "docs/operations/queue-throughput-tuning.md").read_text(encoding="utf-8"))
        manual_recovery = (ROOT / ".github/workflows/gateway-inbox-batch-admission-recovery.yml").read_text(encoding="utf-8")
        self.assertIn("recovery_nonce:", manual_recovery)

class GatewayManualReviewConcurrencyTests(unittest.TestCase):
    def test_targeted_migration_runs_are_not_cancelled_by_result_comment_events(self):
        workflow=(ROOT/".github/workflows/gateway-inbox-manual-review.yml").read_text(encoding="utf-8")
        self.assertIn("gateway-inbox-manual-review-${{ github.event_name }}-",workflow)
        self.assertIn("${{ inputs.gateway_reconcile_issue_numbers || github.event.issue.number || 'scheduled' }}",workflow)
        self.assertIn("cancel-in-progress: false",workflow)


class GatewayBatchFinalizationRecoveryWorkflowTests(unittest.TestCase):
    def test_finalization_only_reuses_exact_source_artifacts_without_replaying_targets(self):
        workflow = (ROOT / ".github/workflows/gateway-inbox-batch-apply.yml").read_text(encoding="utf-8")
        self.assertIn("finalization_only:", workflow)
        self.assertIn("source_run_id:", workflow)
        self.assertIn("source_run_attempt:", workflow)
        self.assertIn("if: inputs.finalization_only != true", workflow)
        self.assertIn("if: inputs.finalization_only != true && needs.prepare.result == 'success'", workflow)
        self.assertIn("run-id: ${{ inputs.finalization_only && inputs.source_run_id || github.run_id }}", workflow)
        self.assertIn("if: success() && steps.finalize.outputs.final_status == 'COMPLETED'", workflow)
        self.assertIn("repository: ${{ github.repository }}", workflow)
        self.assertIn("--source-run-id", workflow)
        self.assertIn("--source-run-attempt", workflow)
        self.assertIn("inputs.gateway_request_id", workflow)
        self.assertIn(
            "run-name: Gateway Batch Apply ${{ inputs.batch_id }} ${{ inputs.dispatch_key }} ${{ inputs.gateway_request_id || 'manual' }}",
            workflow,
        )
        run_name = next(line for line in workflow.splitlines() if line.startswith("run-name:"))
        self.assertIn("${{ inputs.gateway_request_id || 'manual' }}", run_name)
        self.assertIn(
            "format(' finalize:{0}:{1}:{2}', inputs.source_run_id, inputs.source_run_attempt, inputs.recovery_nonce)",
            run_name,
        )
        self.assertNotIn("inputs.gateway_request_id", run_name.split("format(", 1)[1] if "format(" in run_name else "")
        self.assertIn("inputs.recovery_nonce", workflow)
        self.assertIn("Gateway Batch Apply ${{ inputs.batch_id }} ${{ inputs.dispatch_key }}", workflow)


    def test_finalization_artifact_is_verified_by_exact_id_with_bounded_readback_retry_before_queue_wake(self):
        workflow = (ROOT / ".github/workflows/gateway-inbox-batch-apply.yml").read_text(encoding="utf-8")
        self.assertNotIn("\n  verify:\n", workflow)
        finalize = workflow.split("\n  finalize:\n", 1)[1]
        self.assertIn("id: upload-finalization", finalize)
        self.assertIn("steps.upload-finalization.outputs.artifact-id", finalize)
        readback = finalize.split("Download and verify persisted finalization report by exact artifact ID", 1)[1].split(
            "Wake the durable batch queue after verified completion", 1
        )[0]
        self.assertIn("actions/artifacts/${ARTIFACT_ID}/zip", readback)
        self.assertIn("for attempt in 1 2 3 4 5 6", readback)
        self.assertIn("sleep \"${delay}\"", readback)
        self.assertIn("delay=$((delay * 2))", readback)
        self.assertIn("EXPECTED_REPORT_SHA: ${{ steps.finalize.outputs.report_sha }}", finalize)
        self.assertIn("verify_gateway_batch_finalization.py", readback)
        self.assertIn("if: success() && steps.finalize.outputs.final_status == 'COMPLETED'", finalize)
        self.assertLess(finalize.index("Upload finalization report"), finalize.index("Download and verify persisted finalization report by exact artifact ID"))
        self.assertLess(finalize.index("Download and verify persisted finalization report by exact artifact ID"), finalize.index("Wake the durable batch queue after verified completion"))
        self.assertNotIn("needs.finalize", workflow)

class GatewayBatchTargetConcurrencyWorkflowTests(unittest.TestCase):
    def test_manifest_target_concurrency_reaches_bounded_in_shard_executor(self):
        workflow = (ROOT / ".github/workflows/gateway-inbox-batch-apply.yml").read_text(encoding="utf-8")
        prepare = (ROOT / "scripts/prepare_gateway_batch_apply.py").read_text(encoding="utf-8")
        worker = (ROOT / "scripts/run_gateway_batch_target.py").read_text(encoding="utf-8")
        self.assertIn("TARGET_CONCURRENCY: ${{ matrix.target_concurrency }}", workflow)
        self.assertIn("Execute independent target groups with bounded per-shard concurrency", workflow)
        self.assertIn('shard["target_concurrency"] = admission.batch.target_concurrency', prepare)
        self.assertIn("execute_target_groups_concurrently", worker)
        self.assertIn("max_workers=batch.target_concurrency", worker)
        self.assertIn('"target_concurrency": batch.target_concurrency', worker)
        self.assertIn("does not match the immutable manifest", worker)

class GatewayBatchFinalizationOnlyRecoveryWorkflowTests(unittest.TestCase):
    def test_finalization_only_uses_exact_source_run_without_target_execution(self):
        workflow = (ROOT / ".github/workflows/gateway-inbox-batch-apply.yml").read_text(encoding="utf-8")
        finalizer = (ROOT / "scripts/finalize_gateway_batch.py").read_text(encoding="utf-8")
        self.assertIn("finalization_only_flag=(--finalization-only)", workflow)
        self.assertIn("run-id: ${{ inputs.finalization_only && inputs.source_run_id || github.run_id }}", workflow)
        self.assertIn("args.finalization_only", finalizer)
        self.assertIn("verify_completed_source_artifacts", finalizer)
        self.assertIn("terminal_state_readback_at=state_comment_created_at", finalizer)
        self.assertIn("if: inputs.finalization_only != true", workflow)

 
class BootstrapConsumerRolloutReportRehearsalWorkflowTests(unittest.TestCase):
    def test_report_artifact_readback_retries_transient_visibility_by_exact_id(self):
        workflow = (ROOT / ".github/workflows/bootstrap-consumer-rollout-report-rehearsal.yml").read_text(encoding="utf-8")
        self.assertIn("actions: read", workflow)
        self.assertIn("steps.upload-report.outputs.artifact-id", workflow)
        self.assertIn("steps.write-report.outputs.report_sha", workflow)
        self.assertIn("actions/artifacts/${ARTIFACT_ID}/zip", workflow)
        self.assertIn("for attempt in 1 2 3 4 5 6", workflow)
        self.assertIn('sleep "$delay"', workflow)
        self.assertIn("delay=$((delay * 2))", workflow)
        self.assertIn("EXPECTED_REPORT_SHA", workflow)
        self.assertIn("actual_report_sha", workflow)
        self.assertIn("scripts/bootstrap_consumer_rollout_report.py", workflow)
        self.assertLess(
            workflow.index("Upload synthetic report artifact"),
            workflow.index("Download and verify synthetic report artifact by exact artifact ID"),
        )

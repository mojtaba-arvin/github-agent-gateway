# Private performance evaluation runner

This repository hosts the owner-only evaluation workflow so it can reuse the Gateway App credentials already managed by the Gateway. No new App installation, repository secret, or repository variable is required.

## Dispatch

Submit an authorized Gateway Issue Inbox `workflow.dispatch` request for **Private performance evaluation** on `main`, supplying one full 40-character commit SHA from the private solution workspace. The workflow accepts only the Gateway App bot, verifies the source Issue's human author, request ID, operation, target, workflow path, ref, and exact SHA input, and rejects malformed commit identifiers before it mints a token.

## Credential scope

The workflow uses the existing Gateway Actions configuration:

- `vars.GATEWAY_APP_ID`
- `secrets.GATEWAY_APP_PRIVATE_KEY`

It mints a short-lived installation token scoped to the one private repository with **Contents: read** only. The token is used only for checkout; checkout credential persistence is disabled and the token is not passed to the test process. The workflow does not require adding a second App, copying a private key, or creating target-repository secrets.

## Evaluation

1. Clone the public exercise without credentials.
2. Verify its official `tests/` tree is unchanged from upstream.
3. Check out the exact private commit and verify its full SHA.
4. Overlay only the private solution module.
5. Run correctness, then the official full scoring suite.
6. Successful runs publish only pass/fail status and simulator cycles. On failure, a separate Issues: write token posts raw test logs only to the private experiment PR conversation; the public Gateway run shows a generic error. No source, patches, traces, or artifacts are published.
7. Remove the private checkout and temporary files; the hosted runner is ephemeral.

## Security

- Only `workflow_dispatch` is enabled; no PR, issue, push, schedule, or reusable workflow trigger is defined.
- The owner/ref/SHA checks precede token creation.
- The token is read-only and repository-scoped.
- No cache or artifact upload is used.
- Raw test output is captured outside the repository and never printed.
- The private source is present on the ephemeral runner during execution. This is not a confidential-compute guarantee; run only trusted commits.

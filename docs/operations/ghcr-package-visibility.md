# GHCR package visibility: owner boundary and anonymous verification

## Scope

This procedure applies to exactly one package: `mojtaba-arvin/resilient-delivery-workstation` (`ghcr.io/mojtaba-arvin/resilient-delivery-workstation`). It does not authorize changing any other package or repository visibility.

## Supported authority boundary

The documented GitHub REST API for managing GitHub Packages requires a classic personal access token. The documented fine-grained GitHub App installation-token support covers package metadata lookup, but the REST package API does not document a package-visibility update operation. Gateway must not invent an endpoint, repurpose repository permissions, or introduce a PAT/repository secret to perform this change.

GitHub documents the supported owner action in the package settings UI. For a personal-account package, an owner/package administrator must:

1. Open the exact package page: `https://github.com/users/mojtaba-arvin/packages/container/package/resilient-delivery-workstation`.
2. Open **Package settings**.
3. Under **Danger Zone**, choose **Change visibility**.
4. Select **Public**.
5. Confirm the exact package name and acknowledge the consequences.

**Irreversibility:** GitHub warns that a package made public cannot be made private again. Verify the package identity before confirming. Do not change the collector package, repository visibility, or any other package.

## Anonymous verification (required before claiming success)

Run these checks from a clean environment with no GHCR credentials (for example, after `docker logout ghcr.io`):

```sh
set -eu
IMAGE='ghcr.io/mojtaba-arvin/resilient-delivery-workstation'
EXPECTED_DIGEST='sha256:<the immutable digest recorded by the protected build>'
docker manifest inspect "${IMAGE}@${EXPECTED_DIGEST}" >/dev/null
docker pull "${IMAGE}@${EXPECTED_DIGEST}"
```

The placeholder must be replaced with the exact digest from the protected build evidence. Do not substitute a mutable tag. A successful unauthenticated manifest lookup and digest pull are the evidence that anonymous access works; a logged-in pull is not sufficient.

Record the exact package identity, observed public visibility, immutable digest, UTC timestamp, and command exit status in the target release issue. Then rerun the protected-main publication workflow and independently verify the image lock JSON/checksum and release assets. Do not weaken attestation, SBOM, provenance, or digest checks.

## Gateway behavior

Gateway may inventory package metadata where the connected GitHub App is authorized and may orchestrate the anonymous-pull verification. It must stop before changing visibility and provide the owner UI handoff above. Never report the package as public until the anonymous checks succeed.
# Consumer integration examples

These examples demonstrate how a target repository can apply its own policy before sending requests to the Gateway.

- `consumer-policy.json`: sample local allowlist for one repository, selected REST routes, and exact GraphQL documents.
- `consumer_policy.py`: executable preflight validator. It does not run inside or configure the Gateway.

From the Gateway repository root:

```bash
cat request.json | python examples/consumer_policy.py --policy-file examples/consumer-policy.json
cat request.json | python -m gateway.protocol_cli --gateway-repository mojtaba-arvin/github-agent-gateway
```

The second command requires GitHub CLI (`gh`) and an existing authenticated session. It creates a Gateway request Issue using that user's GitHub identity. No credentials are embedded in the JSON request.

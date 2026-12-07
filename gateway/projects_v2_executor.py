"""Gateway executor for a bounded personal Projects v2 provisioning request.

This module runs only in the protected Gateway workflow. The short-lived App
installation token reads the allowlisted target Issues; the project-only token
performs fixed GraphQL operations for the personal user-owned Project. Neither
token is forwarded to the target repository or agent-controlled code.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

OWNER = "mojtaba-arvin"
TARGET_REPOSITORY = "mojtaba-arvin/github-repository-bootstrap"
MAX_ISSUES = 50


def fail(message: str) -> None:
    raise SystemExit(message)


def request_json(url: str, token: str, *, method: str = "GET", payload: dict | None = None) -> dict:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, method=method,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + token,
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:1200]
        fail(f"GitHub API {exc.code}: {detail}")
    if not isinstance(result, dict):
        fail("GitHub API returned a non-object response")
    return result


def graphql(token: str, query: str, **variables: str) -> dict:
    result = request_json(
        "https://api.github.com/graphql", token, method="POST",
        payload={"query": query, "variables": variables},
    )
    if result.get("errors"):
        errors = result["errors"]
        message = "; ".join(str(item.get("message", "GraphQL error")) for item in errors)
        fail("Projects v2 GraphQL authorization/operation failed: " + message[:1200])
    data = result.get("data")
    if not isinstance(data, dict):
        fail("Projects v2 GraphQL returned no data")
    return data


def load_request(path: str) -> dict:
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        fail(f"invalid request file: {exc}")
    expected = {"target_repository", "request_id", "title", "description", "issue_numbers"}
    if not isinstance(payload, dict) or set(payload) != expected:
        fail("request must contain exactly target_repository, request_id, title, description, issue_numbers")
    if payload["target_repository"] != TARGET_REPOSITORY:
        fail("target_repository is not allowlisted for this provisioning run")
    if not isinstance(payload["request_id"], str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", payload["request_id"]):
        fail("invalid request_id")
    if not isinstance(payload["title"], str) or not payload["title"].strip() or len(payload["title"]) > 100:
        fail("invalid project title")
    if not isinstance(payload["description"], str) or len(payload["description"]) > 5000:
        fail("invalid project description")
    numbers = payload["issue_numbers"]
    if not isinstance(numbers, list) or not 1 <= len(numbers) <= MAX_ISSUES:
        fail(f"issue_numbers must contain 1-{MAX_ISSUES} entries")
    if any(type(n) is not int or n <= 0 for n in numbers) or len(set(numbers)) != len(numbers):
        fail("issue_numbers must be unique positive integers")
    payload["issue_numbers"] = sorted(numbers)
    return payload


def run(payload: dict, token: str, project_token: str) -> dict:
    if not token:
        fail("GitHub App installation token is missing")
    if not project_token:
        fail("Project-scoped credential is missing from the protected Gateway environment")
    owner, repo = payload["target_repository"].split("/", 1)
    issue_nodes = []
    for number in payload["issue_numbers"]:
        issue = request_json(f"https://api.github.com/repos/{owner}/{repo}/issues/{number}", token)
        if "pull_request" in issue or issue.get("state") != "open":
            fail(f"#{number} must be an open Issue, not a pull request")
        issue_nodes.append({"number": number, "node_id": issue["node_id"]})

    canonical = json.dumps(
        {**payload, "issues": issue_nodes}, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    marker = f"gateway-request-id:{payload['request_id']};digest:{digest}"
    title = payload["title"]
    pending_title = f"{title} [provisioning {payload['request_id']} {digest[:12]}]"

    owner_data = graphql(
        project_token,
        "query($login:String!){user(login:$login){id projectsV2(first:100){nodes{id number title url shortDescription}}}}",
        login=owner,
    ).get("user")
    if not owner_data:
        fail("GitHub App installation token cannot read the user-owned Projects collection")
    projects = owner_data["projectsV2"]["nodes"]
    project = next((p for p in projects if p.get("shortDescription") == marker or p.get("title") == pending_title), None)
    if project is None:
        collision = next((p for p in projects if p.get("title") == title), None)
        if collision:
            fail("a Project with this title already exists without matching request provenance; refusing adoption")
        created = graphql(
            project_token,
            "mutation($ownerId:ID!,$title:String!){createProjectV2(input:{ownerId:$ownerId,title:$title}){projectV2{id number title url}}}",
            ownerId=owner_data["id"], title=pending_title,
        )
        project = created["createProjectV2"]["projectV2"]

    project_id = project["id"]
    graphql(
        project_token,
        "mutation($id:ID!,$title:String!,$marker:String!,$readme:String!){updateProjectV2(input:{projectId:$id,title:$title,shortDescription:$marker,readme:$readme,public:false}){projectV2{id title url}}}",
        id=project_id, title=title, marker=marker,
        readme=payload["description"] + f"\n\nProvisioned by GitHub Agent Gateway.\nRequest: {payload['request_id']}\nDigest: {digest}",
    )

    state = graphql(
        project_token,
        "query($id:ID!){node(id:$id){... on ProjectV2{items(first:100){nodes{content{... on Issue{number}}}} fields(first:100){nodes{... on ProjectV2Field{name} ... on ProjectV2IterationField{name} ... on ProjectV2MultiSelectField{name} ... on ProjectV2SingleSelectField{name options{name}}}}}}}",
        id=project_id,
    )["node"]
    existing = {
        item.get("content", {}).get("number")
        for item in state["items"]["nodes"] if item.get("content")
    }
    for issue in issue_nodes:
        if issue["number"] not in existing:
            graphql(
                project_token,
                "mutation($project:ID!,$content:ID!){addProjectV2ItemById(input:{projectId:$project,contentId:$content}){item{id}}}",
                project=project_id, content=issue["node_id"],
            )

    existing_fields = {field["name"] for field in state["fields"]["nodes"] if field.get("name")}
    field_mutations = {
        "Priority": 'mutation($p:ID!){createProjectV2Field(input:{projectId:$p,name:"Priority",dataType:SINGLE_SELECT,singleSelectOptions:[{name:"P0",color:RED,description:"Critical"},{name:"P1",color:ORANGE,description:"High"},{name:"P2",color:YELLOW,description:"Normal"},{name:"P3",color:GRAY,description:"Low"}]}){projectV2Field{... on ProjectV2SingleSelectField{id name options{name}}}}}',
        "Workstream": 'mutation($p:ID!){createProjectV2Field(input:{projectId:$p,name:"Workstream",dataType:SINGLE_SELECT,singleSelectOptions:[{name:"Program",color:GRAY,description:"Program tracking"},{name:"E1",color:BLUE,description:"Architecture and ADRs"},{name:"E2",color:BLUE,description:"Versioning and compatibility"},{name:"E3",color:BLUE,description:"Manifest and migrations"},{name:"E4",color:BLUE,description:"Security and supply chain"},{name:"E5",color:BLUE,description:"Conformance testing"},{name:"E6",color:BLUE,description:"Release engineering"},{name:"E7",color:BLUE,description:"Recovery and rollback"},{name:"E8",color:BLUE,description:"Adoption and operations"}]}){projectV2Field{... on ProjectV2SingleSelectField{id name options{name}}}}}',
    }
    for name, mutation in field_mutations.items():
        if name not in existing_fields:
            graphql(project_token, mutation, p=project_id)

    verified = graphql(
        project_token,
        "query($id:ID!){node(id:$id){... on ProjectV2{id number title url shortDescription items(first:100){nodes{content{... on Issue{number}}}} fields(first:100){nodes{... on ProjectV2Field{name} ... on ProjectV2IterationField{name} ... on ProjectV2MultiSelectField{name} ... on ProjectV2SingleSelectField{name options{name}}}}}}}",
        id=project_id,
    )["node"]
    linked = {item.get("content", {}).get("number") for item in verified["items"]["nodes"] if item.get("content")}
    missing = sorted(set(payload["issue_numbers"]) - linked)
    if missing:
        fail("Project created but read-back is incomplete; missing Issues: " + str(missing))
    fields = {field["name"]: {option["name"] for option in field.get("options", [])} for field in verified["fields"]["nodes"] if field.get("name")}
    expected = {
        "Priority": {"P0", "P1", "P2", "P3"},
        "Workstream": {"Program", "E1", "E2", "E3", "E4", "E5", "E6", "E7", "E8"},
    }
    for name, options in expected.items():
        if name not in fields or not options.issubset(fields[name]):
            fail("Project field read-back failed: " + name)
    return {"url": verified["url"], "title": verified["title"], "issues": sorted(set(payload["issue_numbers"])), "digest": digest}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--request-file", required=True)
    args = parser.parse_args()
    payload = load_request(args.request_file)
    result = run(payload, os.environ.get("GH_TOKEN", ""), os.environ.get("PROJECTS_TOKEN", ""))
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()

"""Bounded GitHub App API executor for the Gateway Issue Inbox.

Only operations declared in api_contract.OPERATIONS are executable. The API host,
headers, methods, and GraphQL documents are selected by this module, never by callers.
"""
from __future__ import annotations

import base64
import fnmatch
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .api_contract import GatewayRequest, TaskError

API = "https://api.github.com"
UPLOAD_API = "https://uploads.github.com"
API_VERSION = "2022-11-28"
MAX_RESPONSE = 1_000_000
TIMEOUT = 25
MAX_PAGES = 10

class _GitHubRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urllib.parse.urlparse(newurl)
        if parsed.scheme != "https" or parsed.netloc not in {"api.github.com", "uploads.github.com"}:
            raise TaskError("GitHub API attempted to redirect outside the fixed GitHub API hosts")
        return super().redirect_request(req, fp, code, msg, headers, newurl)

class GitHubAPIError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(f"GitHub API {status}: {message[:800]}")
        self.status = status

def _json_bytes(value: Any) -> bytes:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

class GitHubClient:
    def __init__(self, token: str):
        if not token or "\n" in token or "\r" in token:
            raise TaskError("missing or invalid GitHub App token")
        self.token = token

    def request(self, method: str, path: str, payload: Any = None, *, host: str = API,
                content_type: str = "application/json", raw: bytes | None = None) -> tuple[Any, dict[str, str]]:
        if not path.startswith("/") or path.startswith("//") or ".." in path.split("/"):
            raise TaskError("unsafe API resource path")
        if host not in {API, UPLOAD_API}:
            raise TaskError("unsupported GitHub API host")
        data = raw if raw is not None else (None if payload is None else _json_bytes(payload))
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + self.token,
            "X-GitHub-Api-Version": API_VERSION,
            "User-Agent": "github-agent-gateway",
        }
        if data is not None:
            headers["Content-Type"] = content_type
        req = urllib.request.Request(host + path, data=data, method=method, headers=headers)
        for attempt in range(3):
            try:
                with urllib.request.build_opener(_GitHubRedirectHandler()).open(req, timeout=TIMEOUT) as response:
                    body = response.read(MAX_RESPONSE + 1)
                    if len(body) > MAX_RESPONSE:
                        raise TaskError("GitHub API response exceeds the 1 MB limit")
                    decoded = json.loads(body.decode("utf-8")) if body else None
                    return decoded, {k.lower(): v for k, v in response.headers.items()}
            except urllib.error.HTTPError as exc:
                detail = exc.read(MAX_RESPONSE).decode("utf-8", "replace")
                if exc.code in {429, 502, 503, 504} and attempt < 2:
                    delay = min(int(exc.headers.get("Retry-After", "2") or "2"), 10)
                    time.sleep(max(delay, 1))
                    continue
                raise GitHubAPIError(exc.code, detail) from exc
            except urllib.error.URLError as exc:
                if attempt < 2:
                    time.sleep(attempt + 1)
                    continue
                raise RuntimeError("GitHub API transport failed") from exc
        raise RuntimeError("GitHub API retry budget exhausted")

    def get(self, path: str) -> Any:
        return self.request("GET", path)[0]

    def paginate(self, path: str) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        separator = "&" if "?" in path else "?"
        next_path = path + separator + "per_page=100"
        for _ in range(MAX_PAGES):
            page, headers = self.request("GET", next_path)
            if isinstance(page, dict):
                collection = next((page[k] for k in ("jobs","workflow_runs","check_runs","environments","secrets","variables","milestones","releases","deployments","labels","tags","annotations","assets","rulesets","comments") if isinstance(page.get(k),list)), None)
                if collection is None:
                    raise TaskError("expected a paginated GitHub API collection")
                page = collection
            if not isinstance(page, list):
                raise TaskError("expected a GitHub API collection")
            results.extend(x for x in page if isinstance(x, dict))
            if len(results) > 1000:
                raise TaskError("GitHub API collection exceeds 1000 records")
            link = headers.get("link", "")
            match = re.search(r'<([^>]+)>;\s*rel="next"', link)
            if not match:
                return results
            parsed = urllib.parse.urlparse(match.group(1))
            if parsed.netloc != "api.github.com" or not parsed.path.startswith("/repos/"):
                raise TaskError("GitHub pagination returned an unexpected host or path")
            next_path = parsed.path + ("?" + parsed.query if parsed.query else "")
        raise TaskError("GitHub API pagination exceeded the 10-page safety limit")

def _repo_path(request: GatewayRequest) -> str:
    owner, name = request.repository.split("/", 1)
    return f"/repos/{urllib.parse.quote(owner, safe='')}/{urllib.parse.quote(name, safe='')}"

def _segment(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 255 or value in {".", ".."}:
        raise TaskError(f"invalid {label}")
    return urllib.parse.quote(value, safe="")

def _check_bool(params: dict[str, Any], key: str, default: bool) -> bool:
    value = params.get(key, default)
    if type(value) is not bool:
        raise TaskError(f"{key} must be boolean")
    return value

def _require_object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TaskError(f"{label} must be an object")
    return value

def _result(operation: str, status: str, data: Any = None, **extra: Any) -> dict[str, Any]:
    return {"operation": operation, "status": status, "data": data, **extra}

def _validate_ruleset_strength(before: dict[str, Any] | None, after: dict[str, Any]) -> None:
    if after.get("enforcement") != "active":
        raise TaskError("ruleset enforcement must be active; evaluate/disabled modes are not accepted")
    if after.get("bypass_actors") not in (None, [], ()):
        raise TaskError("ruleset bypass actors are not supported")
    if before is None:
        return
    if before.get("enforcement") == "active" and after.get("enforcement") != "active":
        raise TaskError("ruleset enforcement cannot be weakened")
    for field in ("target", "source", "conditions"):
        if field in before and after.get(field) != before.get(field):
            raise TaskError(f"ruleset {field} cannot be broadened or replaced by this operation")
    old_rules = before.get("rules") or []
    new_rules = after.get("rules") or []
    old = {json.dumps(x, sort_keys=True, separators=(",", ":")) for x in old_rules}
    new = {json.dumps(x, sort_keys=True, separators=(",", ":")) for x in new_rules}
    if not old.issubset(new):
        raise TaskError("ruleset update may add rules but cannot remove or weaken existing rules")
    if before.get("bypass_actors") != after.get("bypass_actors"):
        raise TaskError("ruleset bypass actors cannot be changed")

def _run_name_contains_request_input(yaml_text: str, input_name: str) -> bool:
    run_name = next((line for line in yaml_text.splitlines() if line.strip().startswith("run-name:")), "")
    pattern = r"\$\{\{\s*inputs\." + re.escape(input_name) + r"\s*\}\}"
    return "workflow_dispatch:" in yaml_text and bool(re.search(pattern, run_name))

def _graphql(client: GitHubClient, query: str, variables: dict[str, Any]) -> dict[str, Any]:
    payload, _ = client.request("POST", "/graphql", {"query": query, "variables": variables})
    if not isinstance(payload, dict):
        raise TaskError("GraphQL returned a non-object response")
    errors = payload.get("errors") or []
    data = payload.get("data")
    if errors and not isinstance(data, dict):
        message = "; ".join(str(x.get("message", "GraphQL error")) for x in errors if isinstance(x, dict))
        raise GitHubAPIError(422, message or "GraphQL operation failed")
    if not isinstance(data, dict):
        raise TaskError("GraphQL response omitted data")
    return {"data": data, "errors": errors}

def execute(request: GatewayRequest, token: str) -> dict[str, Any]:
    client = GitHubClient(token)
    p = request.params
    repo = _repo_path(request)
    op = request.operation
    target_info = client.get(repo)
    if not isinstance(target_info,dict) or str(target_info.get("full_name", "")).lower() != request.repository.lower():
        raise TaskError("App token does not resolve to the requested target repository")

    if op == "workflow.dispatch":
        workflow = _segment(p["workflow"], "workflow")
        ref = p["ref"]
        request_input = p.get("request_id_input", "gateway_request_id")
        if not isinstance(request_input, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", request_input):
            raise TaskError("invalid request_id_input")
        wf = client.get(f"{repo}/actions/workflows/{workflow}")
        if not isinstance(wf, dict) or wf.get("state") != "active":
            raise TaskError("workflow is missing or disabled")
        resolved = client.get(repo + "/commits/" + _segment(ref, "workflow ref"))
        if not isinstance(resolved,dict) or not re.fullmatch(r"[0-9a-f]{40}",str(resolved.get("sha",""))):
            raise TaskError("workflow ref did not resolve to a commit")
        workflow_file = client.get(repo + "/contents/" + urllib.parse.quote(str(wf.get("path","")),safe="/") + "?ref=" + urllib.parse.quote(ref,safe=""))
        if not isinstance(workflow_file,dict) or not isinstance(workflow_file.get("content"),str):
            raise TaskError("workflow definition could not be read")
        yaml_text = base64.b64decode(workflow_file["content"]).decode("utf-8")
        if not _run_name_contains_request_input(yaml_text, request_input):
            raise TaskError("workflow must include the injected request ID in run-name for exact run correlation")
        runs_path = f"{repo}/actions/workflows/{workflow}/runs?event=workflow_dispatch"
        previous_runs = client.paginate(runs_path)
        if any(request.request_id in str(run.get("display_title") or run.get("name") or "") for run in previous_runs):
            return _result(op,"already_dispatched",{"request_id":request.request_id})
        inputs = dict(p["inputs"])
        if request_input in inputs:
            raise TaskError("request ID input is reserved and cannot be supplied by the caller")
        inputs[request_input] = request.request_id
        client.request("POST", f"{repo}/actions/workflows/{workflow}/dispatches", {"ref": ref, "inputs": inputs})
        time.sleep(2)
        # The API returns 204. Correlation is only authoritative if the target workflow
        # exposes the injected request ID in its run-name; otherwise return dispatched
        # without inventing a run ID.
        runs = client.paginate(runs_path)
        candidates = [r for r in runs if r.get("head_branch") == ref and
                      request.request_id in str(r.get("display_title") or r.get("name") or "")]
        candidates.sort(key=lambda r: str(r.get("created_at", "")), reverse=True)
        if candidates:
            run = candidates[0]
            return _result(op, "dispatched", {"run_id": run.get("id"), "run_url": run.get("html_url"),
                             "head_sha": run.get("head_sha"), "head_branch": run.get("head_branch")})
        return _result(op, "dispatched_unmatched", {"workflow_id": wf.get("id"), "ref": ref},
                       warning="Dispatch accepted; the target workflow did not expose a correlatable run name.")

    if op in {"workflow.run.get", "workflow.run.cancel"}:
        run_id = p["run_id"]
        if op.endswith(".cancel"):
            client.request("POST", f"{repo}/actions/runs/{run_id}/cancel")
        run = client.get(f"{repo}/actions/runs/{run_id}")
        if not isinstance(run, dict):
            raise TaskError("workflow run response is invalid")
        jobs = client.paginate(f"{repo}/actions/runs/{run_id}/jobs")
        return _result(op, "ok", {"run_id": run_id, "status": run.get("status"),
            "conclusion": run.get("conclusion"), "head_sha": run.get("head_sha"),
            "head_branch": run.get("head_branch"), "html_url": run.get("html_url"),
            "jobs": [{"name":j.get("name"),"status":j.get("status"),"conclusion":j.get("conclusion")} for j in jobs]})

    if op.startswith("rest.labels."):
        if op.endswith(".list"):
            return _result(op, "ok", client.paginate(repo + "/labels"))
        name = _segment(p["name"], "label name")
        if op.endswith(".create"):
            body = {"name": p["name"], "color": p["color"], "description": p.get("description", "")}
            result, _ = client.request("POST", repo + "/labels", body)
        elif op.endswith(".update"):
            body = {k:p[k] for k in ("new_name","color","description") if k in p}
            result, _ = client.request("PATCH", repo + "/labels/" + name, body)
        else:
            client.request("DELETE", repo + "/labels/" + name)
            result = None
        readback = client.get(repo + "/labels/" + _segment(p.get("new_name",p["name"]), "label name")) if not op.endswith(".delete") else None
        return _result(op, "ok", readback if readback is not None else result)

    if op == "rest.refs.delete":
        ref = p["ref"]
        if not ref.startswith("heads/") or ref == "heads/":
            raise TaskError("only one named branch ref may be deleted")
        branch = ref[len("heads/"):]
        branch_q = urllib.parse.quote(branch, safe="")
        repository = client.get(repo)
        if branch == repository.get("default_branch"):
            raise TaskError("default branch cannot be deleted")
        current = client.get(repo + "/git/ref/" + urllib.parse.quote(ref, safe="/"))
        if current.get("object", {}).get("sha") != p["expected_sha"]:
            raise TaskError("branch SHA changed; refusing stale deletion")
        try:
            client.get(repo + "/branches/" + branch_q + "/protection")
            raise TaskError("protected branch cannot be deleted")
        except GitHubAPIError as exc:
            if exc.status != 404:
                raise TaskError("branch protection state is inaccessible; refusing deletion") from exc
        rulesets = client.paginate(repo + "/rulesets?includes_parents=true")
        full_ref = "refs/heads/" + branch
        for ruleset in rulesets:
            if ruleset.get("target") != "branch" or ruleset.get("enforcement") != "active":
                continue
            ref_conditions = ((ruleset.get("conditions") or {}).get("ref_name") or {})
            includes = ref_conditions.get("include") or []
            excludes = ref_conditions.get("exclude") or []
            def matches(pattern: str) -> bool:
                if pattern == "~ALL": return True
                if pattern == "~DEFAULT_BRANCH": return branch == repository.get("default_branch")
                return fnmatch.fnmatchcase(full_ref, pattern)
            if (not includes or any(matches(x) for x in includes)) and not any(matches(x) for x in excludes):
                raise TaskError("branch may be protected by an active repository ruleset")
        open_prs = client.paginate(repo + "/pulls?state=open&per_page=100")
        if any((pr.get("head") or {}).get("ref") == branch or (pr.get("base") or {}).get("ref") == branch for pr in open_prs):
            raise TaskError("branch is referenced by an open pull request")
        # GitHub's delete-ref API has no atomic expected-SHA precondition.
        latest = client.get(repo + "/git/ref/" + urllib.parse.quote(ref, safe="/"))
        if latest.get("object", {}).get("sha") != p["expected_sha"]:
            raise TaskError("branch SHA changed immediately before deletion")
        client.request("DELETE", repo + "/git/refs/" + urllib.parse.quote(ref, safe="/"))
        try:
            client.get(repo + "/git/ref/" + urllib.parse.quote(ref, safe="/"))
        except GitHubAPIError as exc:
            if exc.status == 404:
                return _result(op, "ok", {"deleted_ref": ref, "previous_sha": p["expected_sha"]})
            raise
        raise TaskError("branch ref still exists after deletion")

    if op.startswith("rest.tags."):
        if op.endswith(".list"):
            return _result(op, "ok", client.paginate(repo + "/tags"))
        tag = _segment(p["tag"], "tag")
        ref = "tags/" + p["tag"]
        ref_path = repo + "/git/ref/" + urllib.parse.quote(ref, safe="/")
        if op.endswith(".create"):
            try:
                client.get(ref_path)
                raise TaskError("tag already exists; tags are immutable by default")
            except GitHubAPIError as exc:
                if exc.status != 404:
                    raise
            tag_obj = {"tag":p["tag"],"message":p["message"],"object":{"type":"commit","sha":p["target_sha"]}}
            if "tagger_name" in p or "tagger_email" in p:
                if not p.get("tagger_name") or not p.get("tagger_email"):
                    raise TaskError("tagger_name and tagger_email must be supplied together")
                tag_obj["tagger"]={"name":p["tagger_name"],"email":p["tagger_email"],"date":time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime())}
            created, _ = client.request("POST", repo + "/git/tags", tag_obj)
            ref_created, _ = client.request("POST", repo + "/git/refs", {"ref":"refs/tags/"+p["tag"],"sha":created["sha"]})
            return _result(op, "ok", {"tag":p["tag"],"tag_object_sha":created["sha"],"ref":ref_created})
        current = client.get(ref_path)
        if current.get("object",{}).get("sha") != p["expected_sha"]:
            raise TaskError("tag ref SHA changed; refusing deletion")
        releases = client.paginate(repo + "/releases")
        if any(item.get("tag_name") == p["tag"] for item in releases):
            raise TaskError("tag is referenced by a GitHub Release and cannot be deleted")
        client.request("DELETE", repo + "/git/refs/" + urllib.parse.quote(ref, safe="/"))
        try:
            client.get(ref_path)
        except GitHubAPIError as exc:
            if exc.status == 404:
                return _result(op, "ok", {"deleted_tag":p["tag"],"previous_sha":p["expected_sha"]})
            raise
        raise TaskError("tag still exists after deletion")

    if op.startswith("rest.releases."):
        if op.endswith(".list"):
            return _result(op, "ok", client.paginate(repo + "/releases"))
        if op.endswith(".create"):
            body = {"tag_name":p["tag_name"],"name":p["name"],"draft":_check_bool(p,"draft",True),
                    "prerelease":_check_bool(p,"prerelease",False)}
            for key in ("body","target_commitish"):
                if key in p: body[key]=p[key]
            existing=client.paginate(repo+"/releases")
            if any(x.get("tag_name")==p["tag_name"] for x in existing):
                raise TaskError("a release already exists for this tag")
            result,_=client.request("POST",repo+"/releases",body)
            return _result(op,"ok",result)
        release_id=p["release_id"]
        path=repo+"/releases/"+str(release_id)
        if op.endswith(".asset_upload"):
            raw=base64.b64decode(p["content_base64"],validate=True)
            if len(raw)>24_000: raise TaskError("release asset exceeds 24 KB")
            name=_segment(p["name"],"asset name")
            query=urllib.parse.urlencode({"name":p["name"]})
            result,_=client.request("POST",f"/repos/{request.repository}/releases/{release_id}/assets?{query}",
                host=UPLOAD_API,content_type=p["content_type"],raw=raw)
            return _result(op,"ok",result)
        if op.endswith(".publish"):
            result,_=client.request("PATCH",path,{"draft":False})
        elif op.endswith(".delete"):
            client.request("DELETE",path); result=None
        else:
            body={k:p[k] for k in ("name","body","draft","prerelease") if k in p}
            result,_=client.request("PATCH",path,body)
        if result is None: return _result(op,"ok",{"release_id":release_id,"deleted":True})
        readback=client.get(path)
        return _result(op,"ok",readback)

    if op == "rest.check_runs.list":
        sha=p["sha"]
        checks=client.paginate(repo+f"/commits/{sha}/check-runs")
        normalized=[]
        for check in checks:
            annotations=client.paginate(repo+f"/check-runs/{check['id']}/annotations")
            normalized.append({"id":check.get("id"),"name":check.get("name"),"status":check.get("status"),
                "conclusion":check.get("conclusion"),"started_at":check.get("started_at"),
                "completed_at":check.get("completed_at"),"html_url":check.get("html_url"),
                "output":check.get("output"),"annotations":annotations})
        return _result(op,"ok",{"sha":sha,"check_runs":normalized})

    if op == "rest.deployments.list":
        query={k:p[k] for k in ("ref","environment","task") if k in p}
        suffix=("?"+urllib.parse.urlencode(query)) if query else ""
        return _result(op,"ok",client.paginate(repo+"/deployments"+suffix))
    if op == "rest.deployment_statuses.list":
        return _result(op,"ok",client.paginate(repo+f"/deployments/{p['deployment_id']}/statuses"))
    if op == "rest.environments.list":
        return _result(op,"ok",client.paginate(repo+"/environments"))

    if op == "rest.repository.metadata.get":
        return _result(op,"ok",client.get(repo))
    if op == "rest.repository.metadata.update":
        if not set(p).intersection({"description","topics"}):
            raise TaskError("metadata update must include description and/or topics")
        if "description" in p and (p["description"] is not None and (not isinstance(p["description"],str) or len(p["description"])>350)):
            raise TaskError("description must be null or at most 350 characters")
        if "topics" in p and (not isinstance(p["topics"],list) or len(p["topics"])>20 or len(set(p["topics"]))!=len(p["topics"]) or any(not isinstance(x,str) or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,48}[a-z0-9])?",x) for x in p["topics"])):
            raise TaskError("topics must be up to 20 unique lowercase kebab-case strings")
        if "description" in p: client.request("PATCH",repo,{"description":p["description"]})
        if "topics" in p: client.request("PUT",repo+"/topics",{"names":p["topics"]})
        return _result(op,"ok",{"repository":client.get(repo),"topics":client.get(repo+"/topics").get("names",[])})

    if op.startswith("rest.rulesets.") or op == "rest.branch_protection.get":
        if op.endswith(".list"):
            return _result(op,"ok",client.paginate(repo+"/rulesets?includes_parents=true"))
        if op == "rest.branch_protection.get":
            return _result(op,"ok",client.get(repo+"/branches/"+_segment(p["branch"],"branch")+"/protection"))
        if op.endswith(".get"):
            return _result(op,"ok",client.get(repo+"/rulesets/"+str(p["ruleset_id"])))
        ruleset=p["ruleset"]
        _require_object(ruleset,"ruleset")
        allowed_ruleset={"name","target","enforcement","conditions","rules","bypass_actors"}
        required_ruleset={"name","target","enforcement","conditions","rules"}
        if set(ruleset)-allowed_ruleset or required_ruleset-set(ruleset):
            raise TaskError("ruleset payload has unsupported or missing fields")
        if op.endswith(".create"):
            _validate_ruleset_strength(None,ruleset)
            result,_=client.request("POST",repo+"/rulesets",ruleset)
            return _result(op,"ok",client.get(repo+"/rulesets/"+str(result["id"])))
        before=client.get(repo+"/rulesets/"+str(p["ruleset_id"]))
        candidate=dict(before)
        candidate.update(ruleset)
        _validate_ruleset_strength(before,candidate)
        result,_=client.request("PUT",repo+"/rulesets/"+str(p["ruleset_id"]),ruleset)
        return _result(op,"ok",client.get(repo+"/rulesets/"+str(p["ruleset_id"])))

    if op.startswith("rest.actions.secrets."):
        if op.endswith(".list"):
            return _result(op,"ok",client.paginate(repo+"/actions/secrets"))
        name=_segment(p["name"],"secret name")
        if op.endswith(".get"):
            return _result(op,"ok",client.get(repo+"/actions/secrets/"+name),plaintext_returned=False)
        if op.endswith(".delete"):
            client.request("DELETE",repo+"/actions/secrets/"+name)
            return _result(op,"ok",{"name":p["name"],"deleted":True,"plaintext_returned":False})
        raise TaskError("secret value writes are disabled because Issue bodies persist plaintext")

    if op.startswith("rest.actions.variables."):
        if op.endswith(".list"):
            return _result(op,"ok",client.paginate(repo+"/actions/variables"))
        name=_segment(p["name"],"variable name")
        path=repo+"/actions/variables/"+name
        if op.endswith(".get"):
            return _result(op,"ok",client.get(path))
        if op.endswith(".create"):
            result,_=client.request("POST",repo+"/actions/variables",{"name":p["name"],"value":p["value"]})
        elif op.endswith(".update"):
            result,_=client.request("PATCH",path,{"name":p["name"],"value":p["value"]})
        else:
            client.request("DELETE",path); result={"name":p["name"],"deleted":True}
        return _result(op,"ok",result)

    if op == "rest.pull_request.review_comment.create":
        pr_number=p["pull_number"]
        pr=client.get(repo+f"/pulls/{pr_number}")
        if pr.get("head",{}).get("sha") != p["commit_id"]:
            raise TaskError("review comment commit_id is not the current PR head SHA")
        files=client.paginate(repo+f"/pulls/{pr_number}/files")
        file=next((x for x in files if x.get("filename")==p["path"]),None)
        if file is None or not file.get("patch"):
            raise TaskError("review path is not a changed text file with an available patch")
        if type(p["line"]) is not int or p["line"]<=0 or p["side"] not in {"LEFT","RIGHT"}:
            raise TaskError("invalid review line or side")
        patch_lines=file["patch"].splitlines()
        old_line=new_line=None
        valid=False
        for line in patch_lines:
            if line.startswith("@@"):
                m=re.search(r"-(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))?",line)
                if m: old_line=int(m.group(1)); new_line=int(m.group(3))
                continue
            if old_line is None or new_line is None: continue
            if line.startswith("+") and not line.startswith("+++"):
                if p["side"]=="RIGHT" and new_line==p["line"]: valid=True
                new_line+=1
            elif line.startswith("-") and not line.startswith("---"):
                if p["side"]=="LEFT" and old_line==p["line"]: valid=True
                old_line+=1
            else:
                if p["side"]=="RIGHT" and new_line==p["line"]: valid=True
                if p["side"]=="LEFT" and old_line==p["line"]: valid=True
                old_line+=1; new_line+=1
        if not valid: raise TaskError("review line is not present in the current diff")
        marker=f"\n\n<!-- gateway-request-id:{request.request_id} -->"
        body=p["body"]+marker
        payload={"commit_id":p["commit_id"],"path":p["path"],"line":p["line"],"side":p["side"],"body":body}
        for key in ("start_line","start_side"):
            if key in p: payload[key]=p[key]
        existing=client.paginate(repo+f"/pulls/{pr_number}/comments")
        if any(f"gateway-request-id:{request.request_id}" in str(x.get("body","")) for x in existing):
            return _result(op,"already_applied",{"request_id":request.request_id})
        result,_=client.request("POST",repo+f"/pulls/{pr_number}/comments",payload)
        return _result(op,"ok",result)

    if op.startswith("rest.milestones."):
        if op.endswith(".list"):
            return _result(op,"ok",client.paginate(repo+"/milestones?state=all"))
        if op.endswith(".create"):
            payload={k:p[k] for k in ("title","description","due_on","state") if k in p}
            result,_=client.request("POST",repo+"/milestones",payload)
            return _result(op,"ok",client.get(repo+"/milestones/"+str(result["number"])))
        number=p["milestone_number"]
        path=repo+"/milestones/"+str(number)
        if op.endswith(".delete"):
            milestone=client.get(path)
            if int(milestone.get("open_issues",0))>0:
                raise TaskError("cannot delete a milestone while open issues remain assigned")
            client.request("DELETE",path)
            return _result(op,"ok",{"milestone_number":number,"deleted":True})
        payload={k:p[k] for k in ("title","description","due_on","state") if k in p}
        result,_=client.request("PATCH",path,payload)
        return _result(op,"ok",client.get(path))

    if op.startswith("graphql.projects."):
        org=p["organization"]
        org_info=client.get("/orgs/"+_segment(org,"organization"))
        if not isinstance(org_info,dict): raise TaskError("organization could not be verified")
        if op == "graphql.projects.list":
            query="query($login:String!,$first:Int!,$after:String){organization(login:$login){projectsV2(first:$first,after:$after){nodes{id number title shortDescription url closed}pageInfo{hasNextPage endCursor}}}}"
            result=_graphql(client,query,{"login":org,"first":min(int(p.get("first",50)),100),"after":p.get("after")})
            return _result(op,"ok",result)
        if op == "graphql.projects.fields":
            query="query($login:String!,$number:Int!){organization(login:$login){projectV2(number:$number){id number title fields(first:100){nodes{... on ProjectV2FieldCommon{id name dataType} ... on ProjectV2SingleSelectField{id name options{id name}} ... on ProjectV2IterationField{id name configuration{iterations{id title startDate duration}}}}}}}}"
            return _result(op,"ok",_graphql(client,query,{"login":org,"number":int(p["project_number"])}))
        if op == "graphql.projects.add_item":
            lookup="query($login:String!,$number:Int!){organization(login:$login){projectV2(number:$number){id}}}"
            project_data=_graphql(client,lookup,{"login":org,"number":int(p["project_number"])})
            project_id=project_data["data"]["organization"]["projectV2"]["id"]
            query="mutation($project:ID!,$content:ID!){addProjectV2Item(input:{projectId:$project,contentId:$content}){item{id}}}"
            return _result(op,"ok",_graphql(client,query,{"project":project_id,"content":p["content_node_id"]}))
        if op == "graphql.projects.update_field":
            project_check="query($login:String!){organization(login:$login){projectsV2(first:100){nodes{id}}}}"
            visible=_graphql(client,project_check,{"login":org})
            visible_ids={x.get("id") for x in visible["data"]["organization"]["projectsV2"]["nodes"]}
            if p["project_id"] not in visible_ids:
                raise TaskError("project_id does not belong to the requested organization")
            value=_require_object(p["value"],"ProjectV2 field value")
            if len(value)!=1 or set(value)-{"text","number","date","singleSelectOptionId","iterationId"}:
                raise TaskError("ProjectV2 field value must contain exactly one supported typed value")
            query="mutation($project:ID!,$item:ID!,$field:ID!,$value:ProjectV2FieldValue!){updateProjectV2ItemFieldValue(input:{projectId:$project,itemId:$item,fieldId:$field,value:$value}){projectV2Item{id}}}"
            return _result(op,"ok",_graphql(client,query,{"project":p["project_id"],"item":p["item_id"],"field":p["field_id"],"value":value}))
        project_check="query($login:String!){organization(login:$login){projectsV2(first:100){nodes{id}}}}"
        visible=_graphql(client,project_check,{"login":org})
        visible_ids={x.get("id") for x in visible["data"]["organization"]["projectsV2"]["nodes"]}
        if p["project_id"] not in visible_ids:
            raise TaskError("project_id does not belong to the requested organization")
        query="mutation($project:ID!,$item:ID!){deleteProjectV2Item(input:{projectId:$project,itemId:$item}){deletedItemId}}"
        return _result(op,"ok",_graphql(client,query,{"project":p["project_id"],"item":p["item_id"]}))

    raise TaskError("operation has no registered executor")

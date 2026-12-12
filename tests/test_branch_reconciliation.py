import unittest

from scripts.github_repository_bootstrap.branch_reconciliation import reconcile_inventory


SHA_A = "a" * 40
SHA_B = "b" * 40
SHA_C = "c" * 40


def snapshot(*, branch_complete=True, pr_complete=True, branches=None, observations=None, head_sha=SHA_A, head_repo="owner/repo"):
    return {
        "schema_version": 1,
        "repository": {
            "full_name": "owner/repo",
            "default_branch": "main",
            "default_branch_sha": SHA_C,
        },
        "branch_inventory": {
            "complete": branch_complete,
            "pages": [{"page": 1, "returned_count": len(branches or []), "next_cursor": None, "error": None}],
            "branches": branches or [],
        },
        "pull_request_inventory": {
            "complete": pr_complete,
            "pages": [{"page": 1, "returned_count": 1, "next_cursor": None, "error": None}],
            "pull_requests": [{
                "number": 12,
                "state": "open",
                "head_repository_full_name": head_repo,
                "head_ref": "feature/example",
                "head_sha": head_sha,
                "base_repository_full_name": "owner/repo",
                "base_ref": "main",
                "base_sha": SHA_C,
                "draft": False,
                "review_state": None,
                "mergeable": True,
                "updated_at": None,
            }],
        },
        "direct_ref_observations": observations or [],
    }


class BranchInventoryReconciliationTests(unittest.TestCase):
    def branch(self, sha=SHA_A, repository="owner/repo"):
        return {"repository_full_name": repository, "ref": "refs/heads/feature/example", "sha": sha, "protected": False}

    def direct(self, status="resolved", sha=SHA_A, repository="owner/repo", error=None):
        return {"repository_full_name": repository, "ref": "feature/example", "status": status, "sha": sha, "error": error}

    def test_matched_branch_and_direct_ref(self):
        result = reconcile_inventory(snapshot(branches=[self.branch()], observations=[self.direct()]))
        self.assertEqual(result["pr_head_rows"][0]["state"], "MATCHED")
        self.assertEqual(result["summary"]["reconciliation_counts"]["MATCHED"], 1)

    def test_pr_head_resolved_when_branch_inventory_omits_head(self):
        result = reconcile_inventory(snapshot(observations=[self.direct()]))
        self.assertEqual(result["pr_head_rows"][0]["state"], "PR_HEAD_RESOLVED")

    def test_explicit_not_found_is_unresolved_and_reported_as_ref_absent(self):
        result = reconcile_inventory(snapshot(observations=[self.direct(status="not_found", sha=None)]))
        row = result["pr_head_rows"][0]
        self.assertEqual(row["state"], "UNRESOLVED")
        self.assertEqual(row["reason"], "REF_ABSENT")
        self.assertTrue(row["ref_absent"])

    def test_failed_direct_lookup_is_not_reported_as_absent(self):
        result = reconcile_inventory(snapshot(observations=[self.direct(status="failed", sha=None, error="timeout")]))
        row = result["pr_head_rows"][0]
        self.assertEqual(row["state"], "UNRESOLVED")
        self.assertEqual(row["reason"], "DIRECT_REF_LOOKUP_FAILED")
        self.assertFalse(row["ref_absent"])
        self.assertEqual(row["direct_ref_observations"][0]["error"], "timeout")
        self.assertEqual(row["base_ref"], "main")
        self.assertFalse(row["draft"])

    def test_disagreeing_sha_values_are_stale(self):
        result = reconcile_inventory(snapshot(branches=[self.branch(SHA_B)], observations=[self.direct()]))
        self.assertEqual(result["pr_head_rows"][0]["state"], "STALE")

    def test_incomplete_pagination_prevents_absence_inference(self):
        result = reconcile_inventory(snapshot(branch_complete=False, observations=[self.direct()]))
        self.assertFalse(result["inventory_complete"])
        self.assertEqual(result["pr_head_rows"][0]["state"], "INVENTORY_INCOMPLETE")

    def test_fork_head_is_resolved_only_by_direct_lookup(self):
        result = reconcile_inventory(snapshot(
            head_repo="fork/repo",
            observations=[self.direct(repository="fork/repo")],
        ))
        self.assertEqual(result["pr_head_rows"][0]["state"], "PR_HEAD_RESOLVED")
        self.assertEqual(result["pr_head_rows"][0]["head_repository_full_name"], "fork/repo")

    def test_missing_direct_observation_is_unresolved(self):
        result = reconcile_inventory(snapshot(branches=[self.branch()]))
        self.assertEqual(result["pr_head_rows"][0]["state"], "UNRESOLVED")
        self.assertEqual(result["pr_head_rows"][0]["reason"], "DIRECT_REF_MISSING")

    def test_output_is_deterministic(self):
        source = snapshot(branches=[self.branch()], observations=[self.direct()])
        self.assertEqual(reconcile_inventory(source), reconcile_inventory(source))


if __name__ == "__main__":
    unittest.main()

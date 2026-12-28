from __future__ import annotations

import threading
import time
import unittest

from gateway.batch_sharding import (
    BatchShardingError,
    build_worker_shards,
    execute_target_groups_concurrently,
    validate_worker_shard_groups,
)


def group(index: int, owner: str = "octo", requests: int = 1) -> dict:
    repository = f"{owner}/repo-{index:03d}"
    return {
        "repository": repository,
        "owner": owner,
        "repository_name": f"repo-{index:03d}",
        "worker_id": f"batch-17702-{index:03d}",
        "target_index": index,
        "request_ids": [f"request-{index:03d}-{item:03d}" for item in range(1, requests + 1)],
    }


class BatchWorkerShardingTests(unittest.TestCase):
    def test_one_hundred_targets_are_sharded_across_four_workers(self):
        shards = build_worker_shards([group(index) for index in range(1, 101)], max_workers=4)
        self.assertEqual(len(shards), 4)
        self.assertEqual([len(shard["target_groups"]) for shard in shards], [25, 25, 25, 25])
        self.assertEqual(sum(len(shard["repositories"]) for shard in shards), 100)
        self.assertEqual({shard["owner"] for shard in shards}, {"octo"})

    def test_one_hundred_targets_can_use_five_manifest_requested_workers(self):
        shards = build_worker_shards([group(index) for index in range(1, 101)], max_workers=5)
        self.assertEqual(len(shards), 5)
        self.assertEqual([len(shard["target_groups"]) for shard in shards], [20, 20, 20, 20, 20])
        self.assertEqual(sum(len(shard["repositories"]) for shard in shards), 100)
        self.assertEqual({shard["owner"] for shard in shards}, {"octo"})

    def test_sharding_is_deterministic_independent_of_input_order(self):
        groups = [group(index) for index in range(1, 18)]
        forward = build_worker_shards(groups, max_workers=4)
        reverse = build_worker_shards(list(reversed(groups)), max_workers=4)
        self.assertEqual(forward, reverse)

    def test_all_subrequests_for_one_target_remain_in_one_indivisible_group(self):
        groups = [group(1, requests=12), group(2), group(3)]
        shards = build_worker_shards(groups, max_workers=2)
        located = [
            (shard["shard_index"], target)
            for shard in shards
            for target in shard["target_groups"]
            if target["repository"] == "octo/repo-001"
        ]
        self.assertEqual(len(located), 1)
        self.assertEqual(located[0][1]["request_ids"], group(1, requests=12)["request_ids"])

    def test_each_shard_token_scope_is_exactly_its_assigned_repositories(self):
        shards = build_worker_shards([group(index) for index in range(1, 10)], max_workers=3)
        for shard in shards:
            self.assertEqual(
                shard["repositories"],
                [target["repository_name"] for target in shard["target_groups"]],
            )
            self.assertEqual(validate_worker_shard_groups(shard["target_groups"]), "octo")

    def test_independent_target_groups_run_concurrently_with_stable_result_order(self):
        groups = [group(index) for index in range(1, 5)]
        lock = threading.Lock()
        active = 0
        maximum_active = 0

        def execute(target_group):
            nonlocal active, maximum_active
            with lock:
                active += 1
                maximum_active = max(maximum_active, active)
            time.sleep(0.03)
            with lock:
                active -= 1
            return target_group["repository"]

        results = execute_target_groups_concurrently(
            groups,
            max_workers=2,
            execute_group=execute,
        )
        self.assertEqual(results, [item["repository"] for item in groups])
        self.assertEqual(maximum_active, 2)

    def test_target_group_executor_rejects_duplicate_repository_groups(self):
        groups = [group(1), group(2)]
        groups[1]["repository"] = groups[0]["repository"]
        groups[1]["owner"] = groups[0]["owner"]
        groups[1]["repository_name"] = groups[0]["repository_name"]
        with self.assertRaises(BatchShardingError):
            execute_target_groups_concurrently(
                groups,
                max_workers=2,
                execute_group=lambda target_group: target_group["repository"],
            )

    def test_target_group_executor_rejects_concurrency_above_five(self):
        with self.assertRaisesRegex(BatchShardingError, "between 1 and 5"):
            execute_target_groups_concurrently(
                [group(1)],
                max_workers=6,
                execute_group=lambda target_group: target_group["repository"],
            )

    def test_one_worker_is_used_when_only_one_target_group_exists(self):
        shards = build_worker_shards([group(1)], max_workers=4)
        self.assertEqual(len(shards), 1)
        self.assertEqual(shards[0]["repositories"], ["repo-001"])

    def test_rejects_multiple_installation_owners(self):
        with self.assertRaisesRegex(BatchShardingError, "multiple owners"):
            build_worker_shards([group(1, "octo"), group(2, "other")], max_workers=2)

    def test_rejects_duplicate_repository_worker_index_and_request_identity(self):
        cases = []
        duplicate_repository = [group(1), dict(group(2), repository="octo/repo-001", repository_name="repo-001")]
        duplicate_worker = [group(1), dict(group(2), worker_id="batch-17702-001")]
        duplicate_index = [group(1), dict(group(2), target_index=1)]
        duplicate_request = [group(1), dict(group(2), request_ids=["request-001-001"])]
        for groups in (duplicate_repository, duplicate_worker, duplicate_index, duplicate_request):
            with self.subTest(groups=groups):
                with self.assertRaises(BatchShardingError):
                    build_worker_shards(groups, max_workers=2)

    def test_rejects_invalid_repository_components_and_worker_identity(self):
        invalid_repository = dict(group(1), repository="octo/repo/extra")
        invalid_owner = dict(group(1), owner="octo;echo")
        invalid_worker = dict(group(1), worker_id="")
        invalid_request = dict(group(1), request_ids=[""])
        for invalid in (invalid_repository, invalid_owner, invalid_worker, invalid_request):
            with self.subTest(invalid=invalid):
                with self.assertRaises(BatchShardingError):
                    build_worker_shards([invalid], max_workers=1)

    def test_rejects_invalid_worker_bounds(self):
        for value in (0, -1, 21, True, 1.5):
            with self.subTest(value=value):
                with self.assertRaises(BatchShardingError):
                    build_worker_shards([group(1)], max_workers=value)

    def test_worker_validation_rejects_cross_owner_shard(self):
        with self.assertRaisesRegex(BatchShardingError, "multiple owners"):
            validate_worker_shard_groups([group(1, "octo"), group(2, "other")])


if __name__ == "__main__":
    unittest.main()

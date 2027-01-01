from __future__ import annotations
import json
from pathlib import Path
import unittest
from gateway.api_contract import BOOTSTRAP_INITIAL_ADOPTION_APPLY_SOURCE_COMMITS, BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_SOURCE_COMMIT, BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_V1_0_13_SOURCE_COMMIT, BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_V1_0_12_SOURCE_COMMIT, BOOTSTRAP_LEGACY_SOURCE_COMMIT, BOOTSTRAP_OLDER_RELEASE_SOURCE_COMMIT, BOOTSTRAP_PREVIOUS_RELEASE_SOURCE_COMMIT, BOOTSTRAP_THIRD_RELEASE_SOURCE_COMMIT, BOOTSTRAP_SELF_ADOPTION_ENGINE_COMMIT, BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT, BOOTSTRAP_SOURCE_COMMIT, BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS, BOOTSTRAP_TEMPLATE_PREVIEW_SOURCE_COMMITS, BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT, BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMITS, parse_request, template_update_idempotency_key
from gateway.task import TaskError

ROOT = Path(__file__).resolve().parents[1]

SOURCE=BOOTSTRAP_SOURCE_COMMIT
SELF_SOURCE=BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT
BASE="b"*40
DIGEST="c"*64

def make(params):
    return "gateway-request:v1\n"+json.dumps({
        "schema_version":1,"request_id":"bootstrap-adopt-0001",
        "operation":"bootstrap.adoption","target":{"repository":"example/project"},
        "params":params})

def make_self(params, repository="mojtaba-arvin/github-repository-bootstrap"):
    return "gateway-request:v1\n"+json.dumps({
        "schema_version":1,"request_id":"bootstrap-self-0001",
        "operation":"bootstrap.self_adoption","target":{"repository":repository},
        "params":params})

class BootstrapAdoptionContractTests(unittest.TestCase):
    def test_preview_is_read_only(self):
        req=parse_request(make({"contract_version":1,"operation":"preview",
            "source_commit":SOURCE,"profile":"standard-agent"}))
        self.assertEqual(req.spec.capability_id,"GH-021")
        self.assertEqual(req.permissions,{"contents":"read","issues":"read","pull_requests":"read"})
        self.assertFalse(req.spec.high_risk)

    def test_branch_enforcement_catalog_matches_runtime_contract(self):
        catalog = json.loads(
            (ROOT / "docs/reference/gateway/github-app-capabilities.json").read_text(encoding="utf-8")
        )
        capability = next(item for item in catalog["capabilities"] if item["id"] == "GH-021")
        apply = capability["parameters"]["apply"]
        self.assertEqual(apply["permissions"], {
            "contents": "write", "workflows": "write", "issues": "write",
            "pull_requests": "write", "checks": "read",
        })
        enforcement = apply["branch_enforcement"]
        self.assertEqual(enforcement["bootstrap_policy_source"]["commit"], "5a30badfdba3ed268e0ccee7d67c653dbd9289eb")
        self.assertEqual(enforcement["enterprise_organization"]["mode"], "RULESET")
        self.assertEqual(enforcement["personal_or_non_enterprise"]["mode"], "POST_CREATE_CLEANUP")
        self.assertFalse(enforcement["personal_or_non_enterprise"]["pre_create_blocking"])
        human = (ROOT / ".github/agent-capabilities.md").read_text(encoding="utf-8")
        self.assertIn("Initial branch enforcement", human)
        self.assertIn("POST_CREATE_CLEANUP_VERIFIED", human)

    def test_apply_has_minimum_write_permissions(self):
        req=parse_request(make({"contract_version":1,"operation":"apply",
            "source_commit":SOURCE,"profile":"standard-agent",
            "destination_base_sha":BASE,"plan_digest":DIGEST,
            "idempotency_key":"adoption-run-0001"}))
        self.assertEqual(req.permissions,{
            "contents":"write","workflows":"write","issues":"write","pull_requests":"write",
            "checks":"read",
        })
        self.assertTrue(req.spec.high_risk)

    def test_legacy_initial_adoption_source_is_apply_only_and_bound(self):
        with self.assertRaises(TaskError):
            parse_request(make({"contract_version":1,"operation":"preview",
                "source_commit":BOOTSTRAP_LEGACY_SOURCE_COMMIT,"profile":"standard-agent"}))
        request = parse_request(make({"contract_version":1,"operation":"apply",
            "source_commit":BOOTSTRAP_LEGACY_SOURCE_COMMIT,"profile":"standard-agent",
            "destination_base_sha":BASE,"plan_digest":DIGEST,
            "idempotency_key":"legacy-adoption-apply-01"}))
        self.assertEqual(request.params["source_commit"], BOOTSTRAP_LEGACY_SOURCE_COMMIT)
        self.assertEqual(request.params["destination_base_sha"], BASE)
        self.assertEqual(request.params["plan_digest"], DIGEST)


    def test_previous_initial_adoption_releases_are_apply_only_and_bound(self):
        for source_commit, key in (
            (BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_V1_0_13_SOURCE_COMMIT, "previous-v1-0-13-apply-01"),
            (BOOTSTRAP_PREVIOUS_RELEASE_SOURCE_COMMIT, "previous-release-apply-01"),
            (BOOTSTRAP_OLDER_RELEASE_SOURCE_COMMIT, "older-release-apply-01"),
        ):
            with self.subTest(source_commit=source_commit):
                with self.assertRaises(TaskError):
                    parse_request(make({"contract_version":1,"operation":"preview",
                        "source_commit":source_commit,"profile":"standard-agent"}))
                request = parse_request(make({"contract_version":1,"operation":"apply",
                    "source_commit":source_commit,"profile":"standard-agent",
                    "destination_base_sha":BASE,"plan_digest":DIGEST,
                    "idempotency_key":key}))
                self.assertEqual(request.params["source_commit"], source_commit)
                self.assertEqual(request.params["destination_base_sha"], BASE)
                self.assertEqual(request.params["plan_digest"], DIGEST)

    def test_preview_rejects_apply_fields(self):
        with self.assertRaises(TaskError):
            parse_request(make({"contract_version":1,"operation":"preview",
                "source_commit":SOURCE,"profile":"standard-agent",
                "idempotency_key":"not-allowed-01"}))

    def test_apply_rejects_invalid_sha_and_missing_idempotency(self):
        params={"contract_version":1,"operation":"apply","source_commit":"A"*40,
            "profile":"standard-agent","destination_base_sha":BASE,
            "plan_digest":DIGEST,"idempotency_key":"adoption-run-0001"}
        with self.assertRaises(TaskError): parse_request(make(params))
        params["source_commit"]=SOURCE
        params.pop("idempotency_key")
        with self.assertRaises(TaskError): parse_request(make(params))

    def test_unapproved_but_well_formed_source_sha_is_rejected(self):
        with self.assertRaises(TaskError):
            parse_request(make({"contract_version":1,"operation":"preview",
                "source_commit":"a"*40,"profile":"standard-agent"}))

    def test_exact_consumer_bootstrap_pin_is_accepted_and_main_pin_rejected(self):
        self.assertEqual(SOURCE, "b00b2acac7c59a15b074aa71c5a049b4d317ac7b")
        self.assertEqual(BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_V1_0_12_SOURCE_COMMIT, "052716a23467266e4e081dc3482a72f58100dde3")
        self.assertEqual(BOOTSTRAP_PREVIOUS_RELEASE_SOURCE_COMMIT, "1b409e11345615b2a363d42bc8df2fd6697b01ea")
        self.assertEqual(BOOTSTRAP_OLDER_RELEASE_SOURCE_COMMIT, "55603992cf3fcc220fe5971596797dc6523fb47f")
        self.assertEqual(BOOTSTRAP_THIRD_RELEASE_SOURCE_COMMIT, "9c9ee1d4e5d7c2e9502c37b5c2a2d93808f3cc4e")
        self.assertEqual(BOOTSTRAP_LEGACY_SOURCE_COMMIT, "5a970416f0ad503f5f91aca231ab87ec5e30e6cb")
        for retired_release in (
            BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_V1_0_13_SOURCE_COMMIT,
            BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_V1_0_12_SOURCE_COMMIT,
            "ff348abf385b83321c51c683806499839613e701",
            BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_SOURCE_COMMIT,
            "1b409e11345615b2a363d42bc8df2fd6697b01ea",
            "55603992cf3fcc220fe5971596797dc6523fb47f",
            "9c9ee1d4e5d7c2e9502c37b5c2a2d93808f3cc4e",
        ):
            with self.subTest(retired_release=retired_release), self.assertRaises(TaskError):
                parse_request(make({"contract_version":1,"operation":"preview",
                    "source_commit":retired_release,"profile":"standard-agent"}))
        with self.assertRaises(TaskError):
            parse_request(make({"contract_version":1,"operation":"preview",
                "source_commit":"cf77438ce8bf0e04de75a2867ab0aa1fe6f07a0b","profile":"standard-agent"}))
        with self.assertRaises(TaskError):
            parse_request(make({"contract_version":1,"operation":"preview",
                "source_commit":"4040a805eb4c13d8afc17ee1abb45a559dde147f","profile":"standard-agent"}))
        with self.assertRaises(TaskError):
            parse_request(make({"contract_version":1,"operation":"preview",
                "source_commit":"e597e3b94f4dc3a84abd6f992c8d8df012e1c7f3","profile":"standard-agent"}))

    def test_previous_v1_0_12_initial_adoption_pin_is_apply_only(self):
        previous = BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_V1_0_12_SOURCE_COMMIT
        with self.assertRaises(TaskError):
            parse_request(make({"contract_version":1,"operation":"preview",
                "source_commit":previous,"profile":"standard-agent"}))
        req = parse_request(make({"contract_version":1,"operation":"apply",
            "source_commit":previous,"profile":"standard-agent",
            "destination_base_sha":BASE,"plan_digest":DIGEST,
            "idempotency_key":"bootstrap-adopt-compat-0001"}))
        self.assertEqual(req.spec.capability_id,"GH-021")

    def test_previous_bootstrap_source_pins_are_rejected(self):
        for retired_source in (
            "1a38143b67a67ce3e5b8cba417973d2eb1b8f842",
            "9bee2f3464e1bb4bda70cad61837f477bd06a062",
            "d1d49a1bdfe250069b7a1202e9780b59cc767eb3",
            "4819a1f1a4d10f9632678e656eea251578b2dc50",
            "3d14d6fa47bd3ef0190957a09b965668e217d1b5",
            "ed6550cb41cd28c903de6b2293613904cbcccd61",
            "603c210ad5330e5d8c6e81d7336b3c2f82aeccc4",
            "604104d67db2b75e0e70e792d840b3db7c4b4533",
            "b0022e0f41b89c1aca5b31681bb7d0f24c999652",
            "249950ff6854e23864ad0bd71ef1534c3ea58e7e",
            "810b970fa14fffd0ecef4514a656e3d43bf49e88",
            "7d7b9ed4d6fd8e01acdb2267f2e5c4e5401709c6",
            "c56e18560c34a741be2b771f5fe98271614e4653",
            "030b36cc5170342a007be446c551118444805bc4",
            "096f5ca04ec6ffdd53940f9bbfd146ae3082d9d5",
        ):
            with self.subTest(source_commit=retired_source), self.assertRaises(TaskError):
                parse_request(make({"contract_version":1,"operation":"preview",
                    "source_commit":retired_source,"profile":"standard-agent"}))

    def test_changelog_distinguishes_initial_adoption_from_existing_template_update(self):
        changelog = (Path(__file__).resolve().parents[1] / "CHANGELOG.md").read_text()
        self.assertIn("GH-021 initial adoption (destinations without a schema-v2 manifest)", changelog)
        self.assertIn("Bootstrap v1.0.12 release commit `052716a23467266e4e081dc3482a72f58100dde3`", changelog)
        self.assertIn("Advance GH-021 initial-adoption Preview/Apply to immutable Bootstrap v1.2.1 release commit `b00b2acac7c59a15b074aa71c5a049b4d317ac7b`", changelog)
        self.assertIn("Advance GH-021 initial-adoption Preview/Apply to immutable Bootstrap v1.0.13 release commit `876d8c1164c120be2a3c0fba8c6c67045ab32bc2`", changelog)
        self.assertIn("GH-021 existing-adopter Template Update (schema-v2 manifests)", changelog)
        self.assertIn("Bootstrap v1.0.13 release commit `876d8c1164c120be2a3c0fba8c6c67045ab32bc2`", changelog)
        self.assertNotIn("Promote GH-021 initial-adoption and existing-adopter Template Update to", changelog)

    def test_human_capability_catalog_matches_executable_bootstrap_pin(self):
        catalog = (Path(__file__).resolve().parents[1] / ".github" / "agent-capabilities.md").read_text()
        self.assertIn(f"`source_commit={SOURCE}`", catalog)
        self.assertIn(f"immutable Bootstrap v1.2.1 release commit `{SOURCE}`", catalog)
        self.assertIn(f"the previous Bootstrap v1.0.13 release commit `{BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_V1_0_13_SOURCE_COMMIT}` is accepted only for already-bound Apply requests", catalog)
        self.assertIn(f"the previous Bootstrap v1.0.12 release commit `{BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_V1_0_12_SOURCE_COMMIT}` is accepted only for already-bound Apply requests", catalog)
        self.assertIn(f"prior Bootstrap v0.2.18 release commit `{BOOTSTRAP_PREVIOUS_RELEASE_SOURCE_COMMIT}`", catalog)
        self.assertIn(f"prior Bootstrap v0.2.17 release commit `{BOOTSTRAP_OLDER_RELEASE_SOURCE_COMMIT}`", catalog)
        self.assertIn(f"prior Bootstrap v0.2.16 release commit `{BOOTSTRAP_THIRD_RELEASE_SOURCE_COMMIT}`", catalog)
        self.assertIn(f"legacy Bootstrap v0.1.0-dev.19 commit `{BOOTSTRAP_LEGACY_SOURCE_COMMIT}`", catalog)
        self.assertNotIn("3d8288cf57b31ab246a545bb4ec1f973a4940737", catalog)
        self.assertNotIn("4819a1f1a4d10f9632678e656eea251578b2dc50", catalog)
        self.assertNotIn("3d14d6fa47bd3ef0190957a09b965668e217d1b5", catalog)
        self.assertNotIn("ed6550cb41cd28c903de6b2293613904cbcccd61", catalog)
        self.assertNotIn("810b970fa14fffd0ecef4514a656e3d43bf49e88", catalog)
        self.assertNotIn("7d7b9ed4d6fd8e01acdb2267f2e5c4e5401709c6", catalog)
        self.assertNotIn("096f5ca04ec6ffdd53940f9bbfd146ae3082d9d5", catalog)
        self.assertNotIn("603c210ad5330e5d8c6e81d7336b3c2f82aeccc4", catalog)
        self.assertNotIn("604104d67db2b75e0e70e792d840b3db7c4b4533", catalog)
        self.assertNotIn("b0022e0f41b89c1aca5b31681bb7d0f24c999652", catalog)
        self.assertNotIn("249950ff6854e23864ad0bd71ef1534c3ea58e7e", catalog)
        self.assertIn(f"Bootstrap v1.2.4 Release commit `{SELF_SOURCE}`", catalog)
        self.assertIn(f"immutable Bootstrap commit `{BOOTSTRAP_SELF_ADOPTION_ENGINE_COMMIT}`", catalog)

    def test_machine_capability_catalog_matches_initial_adoption_pin_and_apply_compatibility(self):
        catalog_path = ROOT / "docs" / "reference" / "gateway" / "github-app-capabilities.json"
        catalog = json.loads(catalog_path.read_text())
        capability = next(item for item in catalog["capabilities"] if item["id"] == "GH-021")
        self.assertEqual(capability["parameters"]["preview"]["values"]["source_commit"], SOURCE)
        self.assertEqual(capability["parameters"]["apply"]["values"]["source_commit"], SOURCE)
        self.assertEqual(
            set(capability["parameters"]["apply"]["compatibility_source_commits"]),
            set(BOOTSTRAP_INITIAL_ADOPTION_APPLY_SOURCE_COMMITS) - {SOURCE},
        )

    def test_machine_readable_schema_matches_the_executable_source_pin(self):
        schema_path = Path(__file__).resolve().parents[1] / "schemas" / "gateway-request-v1.schema.json"
        schema = json.loads(schema_path.read_text())
        variants = schema["allOf"][0]["then"]["properties"]["params"]["oneOf"]
        self.assertEqual(variants[0]["properties"]["source_commit"]["const"], SOURCE)
        self.assertEqual(variants[1]["properties"]["source_commit"]["default"], SOURCE)
        self.assertEqual(set(variants[1]["properties"]["source_commit"]["enum"]), {SOURCE, BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_V1_0_13_SOURCE_COMMIT, BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_V1_0_12_SOURCE_COMMIT, "ff348abf385b83321c51c683806499839613e701", BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_SOURCE_COMMIT, BOOTSTRAP_PREVIOUS_RELEASE_SOURCE_COMMIT, BOOTSTRAP_OLDER_RELEASE_SOURCE_COMMIT, BOOTSTRAP_THIRD_RELEASE_SOURCE_COMMIT, BOOTSTRAP_LEGACY_SOURCE_COMMIT})


    def test_self_adoption_preview_is_read_only_and_target_bound(self):
        self.assertEqual(SELF_SOURCE, "5a30badfdba3ed268e0ccee7d67c653dbd9289eb")
        req=parse_request(make_self({"contract_version":1,"operation":"preview",
            "source_commit":SELF_SOURCE,"candidate_commit":"d"*40}))
        self.assertEqual(req.spec.capability_id,"GH-021")
        self.assertEqual(req.permissions,{"contents":"read"})
        self.assertFalse(req.spec.high_risk)

    def test_self_adoption_apply_uses_minimum_permissions_and_accepts_newer_destination(self):
        req=parse_request(make_self({"contract_version":1,"operation":"apply",
            "source_commit":SELF_SOURCE,"candidate_commit":"d"*40,
            "destination_base_sha":BASE,"plan_digest":DIGEST,
            "idempotency_key":"self-adoption-0001"}))
        self.assertEqual(req.permissions,{"contents":"write","pull_requests":"write"})
        self.assertNotIn("issues", req.permissions)
        self.assertTrue(req.spec.high_risk)
        self.assertNotIn("workflows",req.permissions)

    def test_self_adoption_rejects_wrong_target_source_and_candidate(self):
        params={"contract_version":1,"operation":"preview","source_commit":SELF_SOURCE,"candidate_commit":"d"*40}
        with self.assertRaises(TaskError):
            parse_request(make_self(params,repository="example/project"))
        with self.assertRaises(TaskError):
            parse_request(make_self(dict(params,source_commit="a"*40)))
        with self.assertRaises(TaskError):
            parse_request(make_self(dict(params,source_commit="c56e18560c34a741be2b771f5fe98271614e4653")))
        with self.assertRaises(TaskError):
            parse_request(make_self(dict(params,source_commit="030b36cc5170342a007be446c551118444805bc4")))
        with self.assertRaises(TaskError):
            parse_request(make_self(dict(params,source_commit="e597e3b94f4dc3a84abd6f992c8d8df012e1c7f3")))
        with self.assertRaises(TaskError):
            parse_request(make_self(dict(params,candidate_commit=SELF_SOURCE)))

    def test_self_adoption_apply_rejects_malformed_destination_sha(self):
        params={"contract_version":1,"operation":"apply","source_commit":SELF_SOURCE,
            "candidate_commit":"d"*40,"destination_base_sha":"not-a-sha",
            "plan_digest":DIGEST,"idempotency_key":"self-adoption-0001"}
        with self.assertRaises(TaskError):
            parse_request(make_self(params))

    def test_self_adoption_machine_schema_is_strict_and_pinned(self):
        schema_path=Path(__file__).resolve().parents[1]/"schemas"/"gateway-request-v1.schema.json"
        schema=json.loads(schema_path.read_text())
        self.assertIn("bootstrap.self_adoption",schema["properties"]["operation"]["enum"])
        branch=next(item for item in schema["allOf"] if item.get("if",{}).get("properties",{}).get("operation",{}).get("const")=="bootstrap.self_adoption")
        self.assertEqual(branch["then"]["properties"]["target"]["properties"]["repository"]["const"],"mojtaba-arvin/github-repository-bootstrap")
        variants=branch["then"]["properties"]["params"]["oneOf"]
        self.assertEqual(variants[0]["properties"]["source_commit"]["const"],SELF_SOURCE)
        self.assertEqual(variants[1]["properties"]["destination_base_sha"]["type"],"string")
        self.assertEqual(variants[1]["properties"]["destination_base_sha"]["pattern"],"^[0-9a-f]{40}$")

    def test_profile_and_unknown_source_fields_fail_closed(self):
        with self.assertRaises(TaskError):
            parse_request(make({"contract_version":1,"operation":"preview",
                "source_commit":SOURCE,"profile":"custom","source_repository":"attacker/repo"}))



    def test_gh021_engines_share_release_source_but_keep_self_adoption_engine_separate(self):
        self.assertEqual(BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT, "5a30badfdba3ed268e0ccee7d67c653dbd9289eb")
        self.assertIn("9e297a267ea102606bc31cdea201d23c57e8c0a8", BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS)
        self.assertIn("73cb813f298f8d1a7a72ec80e6c1bf401ac341ff", BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS)
        self.assertIn("ff348abf385b83321c51c683806499839613e701", BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS)
        self.assertIn("ff348abf385b83321c51c683806499839613e701", BOOTSTRAP_INITIAL_ADOPTION_APPLY_SOURCE_COMMITS)
        self.assertIn("8b6f06de5f2eff53c1d1ed139a394e072af20885", BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS)
        self.assertIn("f15d9003f51495a3998a972b7306a77f71852492", BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS)
        self.assertIn("1eefd7daca9214dc1599807ba7b4048c9aa5fc3c", BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS)
        self.assertIn(BOOTSTRAP_PREVIOUS_RELEASE_SOURCE_COMMIT, BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS)
        self.assertIn(BOOTSTRAP_OLDER_RELEASE_SOURCE_COMMIT, BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS)
        self.assertIn(BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT, BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMITS)
        self.assertIn("069145619687583c7f3bf0143cf6dc9c0007e9d5", BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMITS - {BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT})
        self.assertIn("ce6a95f57bb04c658e725558e0dcfad3318d522d", BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMITS - {BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT})
        self.assertEqual(BOOTSTRAP_SOURCE_COMMIT, "b00b2acac7c59a15b074aa71c5a049b4d317ac7b")
        self.assertEqual(BOOTSTRAP_LEGACY_SOURCE_COMMIT, "5a970416f0ad503f5f91aca231ab87ec5e30e6cb")
        self.assertEqual(BOOTSTRAP_SELF_ADOPTION_ENGINE_COMMIT, "222f4cfe13f1a578d95fa112c4ba5ab5efca501a")
        self.assertEqual(BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT, "5a30badfdba3ed268e0ccee7d67c653dbd9289eb")
        self.assertNotEqual(BOOTSTRAP_SELF_ADOPTION_ENGINE_COMMIT, BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT)
        self.assertEqual(BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT, BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT)
        self.assertEqual(BOOTSTRAP_SOURCE_COMMIT, "b00b2acac7c59a15b074aa71c5a049b4d317ac7b")
        self.assertNotEqual(BOOTSTRAP_SOURCE_COMMIT, BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT)
        self.assertEqual(BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT, BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT)
        schema_text = (Path(__file__).resolve().parents[1] / "schemas/gateway-request-v1.schema.json").read_text(encoding="utf-8")
        self.assertEqual(schema_text.count(BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT), 13)
        self.assertEqual(schema_text.count("8d41897a096cb8377b26150914ca40a962114134"), 2)


    def test_schema_source_defaults_match_each_bootstrap_operation_contract(self):
        schema = json.loads((ROOT / "schemas/gateway-request-v1.schema.json").read_text(encoding="utf-8"))
        catalog = json.loads((ROOT / "docs/reference/gateway/github-app-capabilities.json").read_text(encoding="utf-8"))
        template_update = next(item for item in catalog["capabilities"] if item["id"] == "GH-021")["parameters"]["template_update"]
        primary = template_update["preview"]["values"]["source_commit"]
        accepted = template_update["accepted_source_commits"]
        self.assertEqual(template_update["apply"]["values"]["source_commit"], primary)
        self.assertIn("ef7512189ca516b2279925cfe361324f11c33aa6", accepted)
        self.assertIn("8d648c91cca290e0b238747093491fce6d87f764", accepted)
        self.assertNotEqual(primary, "ef7512189ca516b2279925cfe361324f11c33aa6")

        def variants_for(operation):
            contract = next(item for item in schema["allOf"] if item["if"]["properties"]["operation"]["const"] == operation)
            return contract["then"]["properties"]["params"]["oneOf"]

        adoption = variants_for("bootstrap.adoption")
        preview_source = adoption[0]["properties"]["source_commit"]
        self.assertEqual(preview_source["const"], BOOTSTRAP_SOURCE_COMMIT)
        self.assertEqual(preview_source["default"], BOOTSTRAP_SOURCE_COMMIT)
        apply_source = adoption[1]["properties"]["source_commit"]
        self.assertEqual(apply_source["default"], BOOTSTRAP_SOURCE_COMMIT)
        self.assertEqual(set(apply_source["enum"]), {BOOTSTRAP_SOURCE_COMMIT, BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_V1_0_13_SOURCE_COMMIT, BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_V1_0_12_SOURCE_COMMIT, "ff348abf385b83321c51c683806499839613e701", BOOTSTRAP_INITIAL_ADOPTION_PREVIOUS_SOURCE_COMMIT, BOOTSTRAP_PREVIOUS_RELEASE_SOURCE_COMMIT, BOOTSTRAP_OLDER_RELEASE_SOURCE_COMMIT, BOOTSTRAP_THIRD_RELEASE_SOURCE_COMMIT, BOOTSTRAP_LEGACY_SOURCE_COMMIT})
        for index in (2, 3):
            source = adoption[index]["properties"]["source_commit"]
            self.assertEqual(source["default"], primary)
            self.assertEqual(set(source["enum"]), set(accepted))
            self.assertIn("ef7512189ca516b2279925cfe361324f11c33aa6", source["enum"])

        self_adoption_doc = next(item for item in catalog["capabilities"] if item["id"] == "GH-021")["parameters"]["self_adoption"]
        self.assertEqual(self_adoption_doc["engine"]["commit"], BOOTSTRAP_SELF_ADOPTION_ENGINE_COMMIT)
        self.assertEqual(self_adoption_doc["preview"]["values"]["source_commit"], BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT)
        self.assertEqual(self_adoption_doc["apply"]["values"]["source_commit"], BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT)
        self.assertIn("destination default-branch SHA", self_adoption_doc["apply"]["constraints"]["destination_base_sha"])

        self_adoption = variants_for("bootstrap.self_adoption")
        for variant in self_adoption:
            source = variant["properties"]["source_commit"]
            self.assertEqual(source["const"], SELF_SOURCE)
            self.assertEqual(source["default"], SELF_SOURCE)

    def test_template_update_accepts_primary_preview_and_bound_compatibility_sources_only(self):
        primary = parse_request(make({
            "contract_version": 1,
            "operation": "template_update_preview",
            "source_commit": BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,
        }))
        self.assertEqual(primary.params["source_commit"], BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT)
        existing_pr = {
            "pull_request_number": 281,
            "tracking_issue_number": 272,
            "head_branch": "docs/bootstrap-template-update",
            "head_sha": "a" * 40,
        }
        self.assertEqual(
            BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS,
            BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMITS - {BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT},
        )
        for source in sorted(BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS):
            with self.subTest(unbound_source=source), self.assertRaisesRegex(TaskError, "compatibility-only"):
                parse_request(make({
                    "contract_version": 1,
                    "operation": "template_update_preview",
                    "source_commit": source,
                }))
            with self.subTest(bound_source=source):
                request = parse_request(make({
                    "contract_version": 1,
                    "operation": "template_update_preview",
                    "source_commit": source,
                    "existing_pr": existing_pr,
                }))
                self.assertEqual(request.params["source_commit"], source)
        for source in ("f" * 40, "0" * 40, "f86f6faaf069fbe7cd93a09f551dd294aa63e5cb"):
            with self.subTest(unapproved_source=source), self.assertRaises(TaskError):
                parse_request(make({
                    "contract_version": 1,
                    "operation": "template_update_preview",
                    "source_commit": source,
                }))

    def test_preview_only_consumer_source_authorizes_preview_but_not_apply(self):
        self.assertTrue(BOOTSTRAP_TEMPLATE_PREVIEW_SOURCE_COMMITS.isdisjoint(
            BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMITS
        ))
        source = next(iter(BOOTSTRAP_TEMPLATE_PREVIEW_SOURCE_COMMITS))
        preview_request = parse_request(make({
            "contract_version": 1,
            "operation": "template_update_preview",
            "source_commit": source,
        }))
        self.assertEqual(preview_request.params["source_commit"], source)
        apply_params = {
            "contract_version": 1,
            "operation": "template_update_apply",
            "source_commit": source,
            "destination_base_sha": BASE,
            "plan_digest": DIGEST,
        }
        apply_params["idempotency_key"] = template_update_idempotency_key(
            "example/project", source, BASE, DIGEST
        )
        with self.assertRaisesRegex(TaskError, "source revision for this mode"):
            parse_request(make(apply_params))

    def test_template_update_apply_preserves_compatibility_source_for_exact_plan_binding(self):
        source = sorted(BOOTSTRAP_TEMPLATE_UPDATE_COMPATIBILITY_SOURCE_COMMITS)[0]
        params = {
            "contract_version": 1,
            "operation": "template_update_apply",
            "source_commit": source,
            "destination_base_sha": BASE,
            "plan_digest": DIGEST,
        }
        params["idempotency_key"] = template_update_idempotency_key(
            "example/project", source, BASE, DIGEST
        )
        request = parse_request(make(params))
        self.assertEqual(request.params["source_commit"], source)
        self.assertEqual(request.params["plan_digest"], DIGEST)

    def test_machine_readable_catalog_matches_template_update_allowlist(self):
        catalog = json.loads((ROOT / "docs/reference/gateway/github-app-capabilities.json").read_text(encoding="utf-8"))
        capability = next(item for item in catalog["capabilities"] if item["id"] == "GH-021")
        template_update = capability["parameters"]["template_update"]
        self.assertEqual(set(template_update["accepted_source_commits"]), set(BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMITS))
        rollout_preview = capability["parameters"]["consumer_rollout_preview"]
        self.assertEqual(set(rollout_preview["preview_only_source_commits"]), set(BOOTSTRAP_TEMPLATE_PREVIEW_SOURCE_COMMITS))
        self.assertTrue(set(template_update["accepted_source_commits"]).isdisjoint(rollout_preview["preview_only_source_commits"]))
        self.assertEqual(template_update["preview"]["values"]["source_commit"], BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT)
        self.assertEqual(template_update["apply"]["values"]["source_commit"], BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT)

    def test_previous_dev31_and_dev32_template_update_pins_are_rejected(self):
        for old_source, label in (
            ("1f655b0debb08bab408102753e2f2216e0d1dab5", "dev31"),
            ("28edc2a0ce83f8130cbd0b57afe374a945fa3c68", "dev32"),
        ):
            with self.subTest(source=label), self.assertRaises(TaskError):
                parse_request(make({
                    "contract_version": 1,
                    "operation": "template_update_preview",
                    "source_commit": old_source,
                }))
            with self.subTest(source=label), self.assertRaises(TaskError):
                parse_request(make({
                    "contract_version": 1,
                    "operation": "template_update_apply",
                    "source_commit": old_source,
                    "destination_base_sha": "a" * 40,
                    "plan_digest": "b" * 64,
                    "idempotency_key": f"old-{label}-template-update",
                }))

    def test_previous_dev19_template_update_pin_is_rejected_but_legacy_and_self_pins_remain_valid(self):
        with self.assertRaises(TaskError):
            parse_request(make({
                "contract_version": 1,
                "operation": "template_update_preview",
                "source_commit": "5a970416f0ad503f5f91aca231ab87ec5e30e6cb",
            }))
        legacy = parse_request(make({
            "contract_version": 1,
            "operation": "preview",
            "source_commit": BOOTSTRAP_SOURCE_COMMIT,
            "profile": "standard-agent",
        }))
        self.assertEqual(legacy.spec.capability_id, "GH-021")
        self_adoption = parse_request(make_self({
            "contract_version": 1,
            "operation": "preview",
            "source_commit": BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT,
            "candidate_commit": "d" * 40,
        }))
        self.assertEqual(self_adoption.spec.capability_id, "GH-021")

    def test_previous_dev17_and_fix_only_pins_are_rejected_for_both_gh021_engines(self):
        for old_source in (
            "40481a644958c39b9935d717647999e2520e97c4",
            "191f776df1b5bede31b7545e9c68fc57355db9c6",
        ):
            with self.subTest(source=old_source):
                with self.assertRaises(TaskError):
                    parse_request(make({
                        "contract_version": 1,
                        "operation": "template_update_preview",
                        "source_commit": old_source,
                    }))
                with self.assertRaises(TaskError):
                    parse_request(make_self({
                        "contract_version": 1,
                        "operation": "preview",
                        "source_commit": old_source,
                        "candidate_commit": "d" * 40,
                    }))

    def test_previous_dev15_source_is_rejected_for_template_update_and_self_adoption(self):
        old_source = "757a1aac4a350d3125272675c0ca0b05ad462411"
        with self.assertRaises(TaskError):
            parse_request(make({
                "contract_version": 1,
                "operation": "template_update_preview",
                "source_commit": old_source,
            }))
        with self.assertRaises(TaskError):
            parse_request(make_self({
                "contract_version": 1,
                "operation": "preview",
                "source_commit": old_source,
                "candidate_commit": "d" * 40,
            }))

    def test_previous_dev14_source_is_rejected_for_template_update_and_self_adoption(self):
        old_source = "2a02a846e872370336116fe1234aedba3dcf6504"
        with self.assertRaises(TaskError):
            parse_request(make({
                "contract_version": 1,
                "operation": "template_update_preview",
                "source_commit": old_source,
            }))
        with self.assertRaises(TaskError):
            parse_request(make_self({
                "contract_version": 1,
                "operation": "preview",
                "source_commit": old_source,
                "candidate_commit": "d" * 40,
            }))

    def test_previous_dev12_source_is_rejected_for_template_update_and_self_adoption(self):
        old_source = "81f72f0ed35a626a66d4daff6e6b3c4bbeaddcd8"
        with self.assertRaises(TaskError):
            parse_request(make({
                "contract_version": 1,
                "operation": "template_update_preview",
                "source_commit": old_source,
            }))
        with self.assertRaises(TaskError):
            parse_request(make_self({
                "contract_version": 1,
                "operation": "preview",
                "source_commit": old_source,
                "candidate_commit": "d" * 40,
            }))

    def test_existing_adoption_pr_template_update_schema_is_pinned_and_strict(self):
        schema_path = Path(__file__).resolve().parents[1] / "schemas" / "gateway-request-v1.schema.json"
        schema = json.loads(schema_path.read_text())
        adoption = next(item for item in schema["allOf"] if item.get("if", {}).get("properties", {}).get("operation", {}).get("const") == "bootstrap.adoption")
        variants = adoption["then"]["properties"]["params"]["oneOf"]
        preview = next(item for item in variants if item["properties"]["operation"]["const"] == "template_update_preview")
        apply = next(item for item in variants if item["properties"]["operation"]["const"] == "template_update_apply")
        expected_sources = [
    "5a30badfdba3ed268e0ccee7d67c653dbd9289eb",
    "8c2fb383426f0c8123d285a7e80034011f2c8adf",
    "2a4f666e054a3973f2c461c8621ea45b2e12068e",
    "b00b2acac7c59a15b074aa71c5a049b4d317ac7b",
    "b1fe300e15876651e47d5302eb70f2abca2c988c",
    "b4832535dfa02725f0585025fc3cc428d3c0d104",
    "944e2a687ca46dd47eab3f801056e1f9c04024bc",
    "ce28d987559fa8225a08a7e8b2f1f96afce467cb",
    "c1ea065304317d91d117c3d1da6080a5161f1417",
    "75fb12ba67215479cb8a706900b64f2b5318c1fc",
    "9e297a267ea102606bc31cdea201d23c57e8c0a8",
    "20bbb2863a341c8cf78095afef59fff6f3b9f6b7",
    "876d8c1164c120be2a3c0fba8c6c67045ab32bc2",
    "052716a23467266e4e081dc3482a72f58100dde3",
    "ff348abf385b83321c51c683806499839613e701",
    "73cb813f298f8d1a7a72ec80e6c1bf401ac341ff",
    "8b6f06de5f2eff53c1d1ed139a394e072af20885",
    "7851d6633de8749b8567cd02bcc12e2fa36025fd",
    "92b040156a49e87f9dce5b8cb03bfb64d4ae9659",
    "6cfed00429b8ee662978b7f9fe3f1369268173db",
    "4aef0587d5adb5b06a1f2405c0f9f803ea65346d",
    "dfafe3aabcf6e17a655f77eae0b8ecfdede77199",
    "1eefd7daca9214dc1599807ba7b4048c9aa5fc3c",
    "6dba46f05c1137346650f5a624454d1c5b3a14c7",
    "5ee42534d48b3a4ce0ded5daf30e669754735dee",
    "41b015994c617fd1921d79c96daf1fc04fef08c6",
    "c8778886fda3d490cb95e9d02bfe25fad79b6031",
    "f15d9003f51495a3998a972b7306a77f71852492",
    "1b409e11345615b2a363d42bc8df2fd6697b01ea",
    "55603992cf3fcc220fe5971596797dc6523fb47f",
    "9c9ee1d4e5d7c2e9502c37b5c2a2d93808f3cc4e",
    "ce6a95f57bb04c658e725558e0dcfad3318d522d",
    "069145619687583c7f3bf0143cf6dc9c0007e9d5",
    "b1056ee6f0f9f7af55bd55ea49e5792b4967845e",
    "d6a3224b288fbc5ee1afef74d691b22894589c59",
    "13371ad7e87c9536f518e5b344ea23f3d8a01a6a",
    "a4ce7368e78392e6fb118a5a893864ba653e2762",
    "3e0f4d0ade3872075fd6fc37a27ff02b5dcc9d5e",
    "7004bd60698fdb575a26720dfd09a1871d97d3a5",
    "dd88da09f93df369efea093e99c3cc1a148c1951",
    "31d246ebba12330a221ae92edbd27c2a1fa2e53d",
    "76f2b3281fd198b71b26c7bc55b3d3bd3490c86a",
    "e395d8b0fc1d78371b4bf6d27788b05575667fe0",
    "2398ec4005e3a87c88fa6e07af683da70174623d",
    "39b749e51aeef586c893a0ffdf7b48bf69c0f819",
    "855b8b796a7ecb782570266475470bb7037714dc",
    "7611a5c81fa3740fc9f0304093738dcd28a6dde4",
    "8d41897a096cb8377b26150914ca40a962114134",
    "7cff4fc14c81933641b7f87359b30574382e6f47",
    "653aa7f005ee95a56cbf709ace7608cde36ac82a",
    "84514874908d5c7c8ef37d07a4058dd477c853fe",
    "3a46eef64de7932054916dcfe3acda0c2f6ae392",
    "f915df7610efad69b31a718ff2a5350e41de9617",
    "7bd2cdee2d3b89c762b50ed0cc1c8e611951138f",
    "e38363c597a69a708dc7bc90bfa69c313297e523",
    "bff8eb83638b51bce4c0461a912366bf074322fc",
    "47134b8ad0ead59fcb87e240bb7b8686db746754",
    "72f917ac2071e26f844f4fe1925f4413095052fc",
    "55535d6d903129dbbea218d9b4f1e005da16bf8f",
    "ef7512189ca516b2279925cfe361324f11c33aa6",
    "8d648c91cca290e0b238747093491fce6d87f764",
    "d353cfce18f9e16836dd86541a3119de4c73392a",
    "e6bae7a2be0bb20ce78536e1da6869564685a3db"
]
        self.assertEqual(set(preview["properties"]["source_commit"]["enum"]), set(expected_sources))
        self.assertEqual(set(apply["properties"]["source_commit"]["enum"]), set(expected_sources))
        self.assertEqual(preview["properties"]["source_commit"]["default"], BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT)
        self.assertEqual(apply["properties"]["source_commit"]["default"], BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT)
        self.assertIn("b1056ee6f0f9f7af55bd55ea49e5792b4967845e", expected_sources)
        existing_pr = preview["properties"]["existing_pr"]
        self.assertFalse(existing_pr["additionalProperties"])
        self.assertEqual(
            existing_pr["required"],
            ["pull_request_number", "tracking_issue_number", "head_branch", "head_sha"],
        )
        self.assertIn("existing_pr", apply["properties"])

    def test_existing_adoption_pr_template_update_permissions_are_read_only_then_minimal_write(self):
        context = {
            "pull_request_number": 398,
            "tracking_issue_number": 397,
            "head_branch": "chore/issue-397-bootstrap-adoption",
            "head_sha": "d" * 40,
        }
        preview = parse_request(make({
            "contract_version": 1,
            "operation": "template_update_preview",
            "source_commit": BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,
            "existing_pr": context,
        }))
        self.assertEqual(preview.permissions, {"contents": "read", "issues": "read", "pull_requests": "read", "administration": "read"})
        base = "b" * 40
        digest = "c" * 64
        apply = parse_request(make({
            "contract_version": 1,
            "operation": "template_update_apply",
            "source_commit": BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT,
            "destination_base_sha": base,
            "plan_digest": digest,
            "existing_pr": context,
            "idempotency_key": template_update_idempotency_key(
                "example/project", BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT, base, digest, context
            ),
        }))
        self.assertEqual(apply.permissions, {"contents": "write", "workflows": "write", "issues": "read", "pull_requests": "read", "administration": "read"})


    def test_gateway_specific_bootstrap_paths_are_explicitly_owner_managed(self):
        root = Path(__file__).resolve().parents[1]
        manifest = json.loads((root / "bootstrap-manifest.json").read_text(encoding="utf-8"))
        decision = (root / "docs/operations/bootstrap-ownership-exceptions.md").read_text(encoding="utf-8")
        paths = (
            ".agents/skills/branch-lifecycle/SKILL.md",
            ".agents/skills/branch-lifecycle/references/branch-disposition-playbook.md",
            "docs/architecture/template-maintenance.md",
        )
        for path in paths:
            with self.subTest(path=path):
                entry = manifest["desired_state"]["managed_paths"][path]
                self.assertEqual(entry, {"owner": "owner-managed"})
                self.assertIn(f"`{path}`", decision)
        self.assertIn("GH-005", decision)
        self.assertIn("GH-021", decision)
        self.assertIn("No default archive", decision)


if __name__=="__main__":
    unittest.main()


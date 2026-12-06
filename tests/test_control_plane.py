from __future__ import annotations
import json, unittest
from gateway.control_plane import build_preview, parse_request
from gateway.task import TaskError

def body(data): return "agent-admin:v1\n" + json.dumps(data, separators=(",", ":"))

class ControlPlaneTests(unittest.TestCase):
    def test_seed_request_is_fixed(self):
        data={"schema_version":1,"request_id":"seed-20261206-001","operation":"repository.publish_template_seed"}
        self.assertEqual(parse_request(body(data)).operation, data["operation"])
        seed_preview=build_preview(parse_request(body(data)),event_id="123456789",actor_id=6056661,before_state={"target_exists":False})
        self.assertEqual(seed_preview["preview"]["after"]["description"],"Reusable, public-safe GitHub project template and bootstrap manifest.")
        with self.assertRaises(TaskError): parse_request(body({**data,"name":"other"}))

    def test_create_requires_explicit_public_or_private_and_mit(self):
        data={"schema_version":1,"request_id":"create-20261206-001","operation":"repository.create_from_template",
              "name":"example-project","description":"Example","visibility":"public","license":"MIT"}
        self.assertEqual(parse_request(body(data)).visibility,"public")
        for bad in ({**data,"visibility":"internal"},{**data,"license":"GPL-3.0"},{**data,"extra":True},
                    {k:v for k,v in data.items() if k!="visibility"}):
            with self.assertRaises(TaskError): parse_request(body(bad))

    def test_metadata_is_owner_scoped_and_rejects_arbitrary_api_fields(self):
        data={"schema_version":1,"request_id":"meta-20261206-001","operation":"repository.update_metadata",
              "repository":"mojtaba-arvin/example","description":"New","topics":["github","automation"]}
        self.assertEqual(parse_request(body(data)).repository,"mojtaba-arvin/example")
        for bad in ({**data,"repository":"someone-else/example"},{**data,"url":"https://evil"},
                    {**data,"method":"DELETE"},{**data,"topics":["BAD_TOPIC"]},{**data,"topics":["x","x"]}):
            with self.assertRaises(TaskError): parse_request(body(bad))

    def test_unknown_operations_fail_closed(self):
        with self.assertRaises(TaskError):
            parse_request(body({"schema_version":1,"request_id":"delete-20261206-001","operation":"repository.delete"}))

    def test_digest_binds_actor_event_and_before_state(self):
        req=parse_request(body({"schema_version":1,"request_id":"meta-20261206-002","operation":"repository.update_metadata",
                                "repository":"mojtaba-arvin/example","description":"new"}))
        before={"description":"old","topics":["old"]}
        base=build_preview(req,event_id="123456789",actor_id=6056661,before_state=before)
        self.assertEqual(base["digest"],build_preview(req,event_id="123456789",actor_id=6056661,before_state=before)["digest"])
        self.assertNotEqual(base["digest"],build_preview(req,event_id="123456789",actor_id=6056662,before_state=before)["digest"])
        self.assertNotEqual(base["digest"],build_preview(req,event_id="987654321",actor_id=6056661,before_state=before)["digest"])
        self.assertNotEqual(base["digest"],build_preview(req,event_id="123456789",actor_id=6056661,before_state={"description":"other","topics":["old"]})["digest"])

    def test_metadata_preview_preserves_unrequested_fields(self):
        req=parse_request(body({"schema_version":1,"request_id":"meta-20261206-003","operation":"repository.update_metadata",
                                "repository":"mojtaba-arvin/github-agent-gateway","description":"new description"}))
        result=build_preview(req,event_id="123456789",actor_id=6056661,
                             before_state={"description":"old description","topics":["existing-topic"]})
        self.assertEqual(result["preview"]["after"],{"description":"new description","topics":["existing-topic"]})

    def test_create_preview_requires_verified_absence(self):
        req=parse_request(body({"schema_version":1,"request_id":"create-20261206-002","operation":"repository.create_from_template",
                                "name":"example","description":"Example","visibility":"public","license":"MIT"}))
        self.assertEqual(build_preview(req,event_id="123",actor_id=6056661,before_state={"target_exists":False})["preview"]["resource"],
                         "mojtaba-arvin/example")
        with self.assertRaises(TaskError): build_preview(req,event_id="123",actor_id=6056661,before_state={"target_exists":True})

if __name__ == "__main__": unittest.main()

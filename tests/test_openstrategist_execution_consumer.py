import unittest
from scripts.consume_openstrategist_execution import (\n    ConsumerError, ensure_execution_id_not_recorded, select_existing_downstream_run, validate_plan,\n)

class ConsumerValidationTests(unittest.TestCase):
    def plan(self, disposition="denied"):
        return {
            "schema_version":"1.1","execution_id":"execution:sha256:"+"a"*64,
            "decision_id":"decision-current","proposal_id":"proposal-current","action":"workflow.dispatch",
            "repository":{"id":1484734686,"full_name":"mojtaba-arvin/openstrategist","owner_id":6056661},
            "actor":{"id":6056661,"login":"mojtaba-arvin"},"base_sha":"b"*40,
            "disposition":disposition,"decision":{"allowed":disposition!="denied","reason":"measurement_window_expired"},
            "route":"none" if disposition=="denied" else "gateway","gateway_request":None,
            "audit":{"gateway_request_id":"preflight-12345678","repository_id":1484734686}
        }
    def test_denied_plan_has_no_route_or_request(self):
        self.assertEqual(validate_plan(self.plan(),None,"preflight-12345678","b"*40),"denied")
    def test_denied_plan_without_decision_record_id_is_still_recordable(self):
        plan=self.plan(); plan["decision_id"]=None
        self.assertEqual(validate_plan(plan,None,"preflight-12345678","b"*40),"denied")
    def test_denied_plan_with_request_is_rejected(self):
        plan=self.plan(); plan["gateway_request"]={}
        with self.assertRaises(ConsumerError):
            validate_plan(plan,{"request":{}},"preflight-12345678","b"*40)
    def test_wrong_request_id_is_rejected(self):
        with self.assertRaises(ConsumerError):
            validate_plan(self.plan(),None,"other-request-123456","b"*40)
    def test_wrong_repository_is_rejected(self):
        plan=self.plan(); plan["repository"]["id"]=1
        with self.assertRaises(ConsumerError):
            validate_plan(plan,None,"preflight-12345678","b"*40)

if __name__=="__main__":
    unittest.main()

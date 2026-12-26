import unittest

from scripts.check_commit_message import validate


class CanonicalCommitTermTests(unittest.TestCase):
    def test_canonical_technical_terms_keep_their_official_spelling(self):
        subjects = (
            "fix(lifecycle): correct queue GraphQL readback scope",
            "fix(lifecycle): guard observer evidence outputs outside Actions",
            "test(lifecycle): provide HTTP status in queue response fixtures",
            "test(actions-policy): pin narrow PR actor and event scope",
            "ci: run canonical Python unit suite on pull requests",
            "fix(bootstrap): reconcile Bootstrap source pins v1-1-3",
        )
        for subject in subjects:
            with self.subTest(subject=subject):
                self.assertEqual(validate(subject), [])

    def test_unapproved_title_case_is_still_rejected(self):
        self.assertTrue(validate("fix(lifecycle): Correct queue behavior"))


if __name__ == "__main__":
    unittest.main()

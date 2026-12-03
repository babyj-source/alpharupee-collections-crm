from django.test import SimpleTestCase

from loans.los_mongo import field_types, is_sensitive, shape, valid_path


class LosMongoHelpersTests(SimpleTestCase):
    def test_field_types_show_names_and_types_not_values(self):
        doc = {"_id": 1, "stage": "ESIGN_PENDING", "applicant": {"mobile": "9999999999", "age": 31},
               "docs": [{"type": "PAN", "status": "done"}], "note": None}
        t = field_types(doc)
        self.assertEqual(t["stage"], {"str"})
        self.assertEqual(t["applicant.age"], {"int"})
        self.assertEqual(t["docs[].status"], {"str"})
        self.assertEqual(t["note"], {"NoneType"})
        self.assertNotIn("ESIGN_PENDING", str(t))
        self.assertNotIn("9999999999", str(t))

    def test_shape_merges_documents(self):
        s = shape([{"a": 1}, {"a": "x", "b": 2}])
        self.assertEqual(s["a"], (2, ["int", "str"]))
        self.assertEqual(s["b"], (1, ["int"]))

    def test_depth_option_goes_deeper_and_still_shows_no_values(self):
        doc = {"a": {"b": {"c": {"d": {"e": 5}}}}}
        self.assertNotIn("a.b.c.d.e", field_types(doc))
        deep = field_types(doc, max_depth=6)
        self.assertEqual(deep["a.b.c.d.e"], {"int"})
        self.assertIn("a.b.c.d.e", shape([doc], 6))

    def test_personal_looking_names_are_refused(self):
        for bad in ("panNumber", "applicant.mobile", "aadhaar_status", "customer_name", "phoneNo", "email", "bankAccountNo"):
            self.assertTrue(is_sensitive(bad), bad)
        for ok in ("stage", "status", "offerStatus", "esign_status", "kyc.step", "bankVerificationStatus"):
            self.assertFalse(is_sensitive(ok), ok)

    def test_only_plain_paths_are_allowed(self):
        self.assertTrue(valid_path("kyc.step"))
        for bad in ("", "$where", ".a", "a..b", "a b", "a;b", "x" * 100):
            self.assertFalse(valid_path(bad), bad)

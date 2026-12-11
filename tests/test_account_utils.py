import re
import unittest

from werkzeug.security import check_password_hash

from account_utils import generate_iesc_credentials, generate_iesc_password


class _EmptyQuery:
    def where(self, *_args, **_kwargs):
        return self

    def limit(self, _count):
        return self

    def get(self):
        return []


class _FakeDatabase:
    def collection(self, name):
        if name != "users":
            raise AssertionError("Credential generator should only check usernames.")
        return _EmptyQuery()


class CredentialGenerationTests(unittest.TestCase):
    def test_username_uses_numeric_iesc_domain(self):
        credentials = generate_iesc_credentials(_FakeDatabase())
        self.assertRegex(credentials["username"], r"^\d{8}@iesc\.edu\.pk$")

    def test_password_is_random_and_hash_matches(self):
        first = generate_iesc_password()
        second = generate_iesc_password()
        self.assertEqual(14, len(first))
        self.assertNotEqual(first, second)
        credentials = generate_iesc_credentials(_FakeDatabase())
        self.assertTrue(check_password_hash(credentials["password_hash"], credentials["password"]))


if __name__ == "__main__":
    unittest.main()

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
    def test_username_and_id_follow_iesc_format(self):
        credentials = generate_iesc_credentials(_FakeDatabase())
        self.assertRegex(credentials["username"], r"^\d{6}@iesc\.edu\.pk$")
        self.assertEqual("IESC-1000", credentials["iesc_id"])

    def test_password_is_six_characters_with_required_character_types(self):
        for _ in range(20):
            password = generate_iesc_password()
            self.assertEqual(6, len(password))
            self.assertRegex(password, r"[A-Z]")
            self.assertRegex(password, r"[a-z]")
            self.assertRegex(password, r"\d")
        credentials = generate_iesc_credentials(_FakeDatabase())
        self.assertTrue(check_password_hash(credentials["password_hash"], credentials["password"]))

    def test_password_encryption_round_trip(self):
        from account_utils import encrypt_iesc_password, decrypt_iesc_password
        encrypted = encrypt_iesc_password("A1bcD2", "test-secret")
        self.assertNotEqual("A1bcD2", encrypted)
        self.assertEqual("A1bcD2", decrypt_iesc_password(encrypted, "test-secret"))
        self.assertEqual("", decrypt_iesc_password(encrypted, "wrong-secret"))


if __name__ == "__main__":
    unittest.main()

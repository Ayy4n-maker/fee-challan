"""Secure generation of IESC login credentials for new learner and faculty accounts."""
import secrets
import string

from werkzeug.security import generate_password_hash


def generate_iesc_password():
    """Create a strong random password suitable for manual sharing."""
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(14))


def generate_iesc_credentials(db):
    """Return a unique numeric IESC username and a one-time display password.

    Only the password hash is intended to be persisted. The plaintext password
    is returned to the calling request solely for immediate admin display.
    """
    for _ in range(30):
        username = f"{secrets.randbelow(90_000_000) + 10_000_000}@iesc.edu.pk"
        matches = (
            db.collection("users")
            .where("username", "==", username)
            .limit(1)
            .get()
        )
        if not matches:
            password = generate_iesc_password()
            return {
                "username": username,
                "password": password,
                "password_hash": generate_password_hash(password),
            }
    raise RuntimeError("Could not generate a unique IESC username. Please try again.")

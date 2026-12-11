"""Generate and protect IESC LMS account credentials."""
import base64
import hashlib
import re
import secrets
import string

from cryptography.fernet import Fernet
from werkzeug.security import generate_password_hash


def _credential_cipher(secret_key):
    if not secret_key:
        raise RuntimeError("A strong SECRET_KEY is required to protect account credentials.")
    key_bytes = secret_key if isinstance(secret_key, bytes) else str(secret_key).encode("utf-8")
    derived_key = base64.urlsafe_b64encode(hashlib.sha256(key_bytes).digest())
    return Fernet(derived_key)


def encrypt_iesc_password(password, secret_key):
    """Encrypt a password for the admin-only account list; never store it in clear text."""
    return _credential_cipher(secret_key).encrypt(password.encode("utf-8")).decode("ascii")


def decrypt_iesc_password(token, secret_key):
    """Decrypt an admin-visible credential protected by the app SECRET_KEY."""
    if not token:
        return ""
    try:
        return _credential_cipher(secret_key).decrypt(str(token).encode("ascii")).decode("utf-8")
    except Exception:
        # A missing/rotated key or malformed token must not break the whole account list.
        return ""


def generate_iesc_password():
    """Create a random six-character password with upper, lower and numeric characters."""
    chars = [
        secrets.choice(string.ascii_uppercase),
        secrets.choice(string.ascii_lowercase),
        secrets.choice(string.digits),
    ]
    alphabet = string.ascii_letters + string.digits
    chars.extend(secrets.choice(alphabet) for _ in range(3))
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def generate_iesc_credentials(db):
    """Return a unique six-digit username, global IESC ID and one-time plaintext password."""
    users_ref = db.collection("users")
    existing_users = users_ref.get()
    used_ids = set()
    max_id = 999
    for user_doc in existing_users:
        data = user_doc.to_dict() or {}
        username = str(data.get("username") or "")
        match = re.fullmatch(r"(\d{6})@iesc\.edu\.pk", username)
        if match:
            used_ids.add(match.group(1))
        id_match = re.fullmatch(r"IESC-(\d+)", str(data.get("iesc_id") or ""))
        if id_match:
            max_id = max(max_id, int(id_match.group(1)))

    username = None
    for _ in range(100):
        candidate = f"{secrets.randbelow(900000) + 100000}@iesc.edu.pk"
        if candidate[:6] not in used_ids:
            matches = users_ref.where("username", "==", candidate).limit(1).get()
            if not matches:
                username = candidate
                break
    if not username:
        raise RuntimeError("Could not generate a unique six-digit IESC username. Please try again.")

    password = generate_iesc_password()
    return {
        "iesc_id": f"IESC-{max_id + 1}",
        "username": username,
        "password": password,
        "password_hash": generate_password_hash(password),
    }

import base64
import hashlib
import hmac
import os
from dataclasses import dataclass
from typing import Optional

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from eth_account import Account

Account.enable_unaudited_hdwallet_features()


@dataclass(frozen=True)
class WalletMaterial:
    address: str
    private_key: str
    mnemonic: str


def _master_key() -> bytes:
    raw = os.getenv("MASTER_KEY", "").strip()
    if not raw:
        raise RuntimeError("MASTER_KEY is not set")
    try:
        decoded = bytes.fromhex(raw)
        return decoded if len(decoded) == 32 else hashlib.sha256(raw.encode()).digest()
    except ValueError:
        return hashlib.sha256(raw.encode()).digest()


def encrypt_secret(plaintext: str) -> str:
    nonce = os.urandom(12)
    cipher = AESGCM(_master_key())
    ciphertext = cipher.encrypt(nonce, plaintext.encode(), None)
    return base64.urlsafe_b64encode(nonce + ciphertext).decode()


def decrypt_secret(encoded: str) -> str:
    payload = base64.urlsafe_b64decode(encoded.encode())
    nonce, ciphertext = payload[:12], payload[12:]
    return AESGCM(_master_key()).decrypt(nonce, ciphertext, None).decode()


def generate_wallet() -> WalletMaterial:
    account, mnemonic = Account.create_with_mnemonic()
    return WalletMaterial(
        address=account.address,
        private_key=account.key.hex(),
        mnemonic=mnemonic,
    )


def wallet_from_private_key(private_key: str, mnemonic: Optional[str] = None) -> WalletMaterial:
    account = Account.from_key(private_key.strip())
    return WalletMaterial(
        address=account.address,
        private_key=account.key.hex(),
        mnemonic=mnemonic or "",
    )


def wallet_from_mnemonic(mnemonic: str) -> WalletMaterial:
    account = Account.from_mnemonic(mnemonic.strip())
    return WalletMaterial(
        address=account.address,
        private_key=account.key.hex(),
        mnemonic=mnemonic.strip(),
    )


def hash_passphrase(passphrase: str, salt: Optional[bytes] = None) -> str:
    salt = salt or os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", passphrase.encode(), salt, 250_000)
    return f"{base64.b64encode(salt).decode()}:{base64.b64encode(digest).decode()}"


def verify_passphrase(passphrase: str, stored_hash: str) -> bool:
    salt_b64, digest_b64 = stored_hash.split(":", 1)
    salt = base64.b64decode(salt_b64)
    expected = base64.b64decode(digest_b64)
    actual = hashlib.pbkdf2_hmac("sha256", passphrase.encode(), salt, 250_000)
    return hmac.compare_digest(actual, expected)

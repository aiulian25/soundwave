"""2FA utility functions"""

import pyotp
import qrcode
import io
import base64
import hashlib
import secrets
import time
from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.core.cache import cache
from django.contrib.auth.hashers import make_password, check_password
from datetime import datetime, timezone

TIME_STEP_SECONDS = 30
# A code is accepted one step either side of now, for clocks that disagree.
ACCEPTED_STEP_DRIFTS = (-1, 0, 1)
# The oldest step still accepted is this many before the newest one.
OLDER_STEPS_STILL_ACCEPTED = len(ACCEPTED_STEP_DRIFTS) - 1
# Longer than any step stays acceptable, so a used code is remembered for as long as it matters.
USED_STEP_LIFETIME_SECONDS = TIME_STEP_SECONDS * (len(ACCEPTED_STEP_DRIFTS) + 1)


def _fernet():
    """Fernet built from a dedicated TOTP_ENC_KEY if set, else DJANGO_SECRET_KEY.

    APP-03: rotating the underlying key makes existing encrypted TOTP secrets
    undecryptable (affected users must re-enroll 2FA). Use a dedicated TOTP_ENC_KEY
    to decouple 2FA from Django secret-key rotation.
    """
    key_material = (getattr(settings, 'TOTP_ENC_KEY', '') or settings.SECRET_KEY).encode()
    fernet_key = base64.urlsafe_b64encode(hashlib.sha256(key_material).digest())
    return Fernet(fernet_key)


def encrypt_secret(plain):
    """Encrypt a TOTP secret for storage. Returns the original on empty input."""
    if not plain:
        return plain
    return _fernet().encrypt(plain.encode()).decode()


def decrypt_secret(token):
    """Decrypt a stored TOTP secret.

    Falls back to returning the value unchanged if it is not a valid Fernet token
    (e.g. a legacy plaintext secret not yet converted by the data migration), so
    verification never hard-breaks mid-deploy.
    """
    if not token:
        return token
    try:
        return _fernet().decrypt(token.encode()).decode()
    except (InvalidToken, ValueError, TypeError):
        return token


def hash_backup_code(code):
    """Hash a single backup code for storage (one-way)."""
    return make_password(code)


def hash_backup_codes(codes):
    """Hash a list of raw backup codes for storage."""
    return [hash_backup_code(code) for code in codes]


def verify_and_consume_backup_code(user, code):
    """Check a backup code against the user's stored hashes.

    On a match, removes that hash (single-use) and returns True. The caller is
    responsible for saving the user. Does not match plaintext, so unconverted
    legacy codes simply fail closed (the data migration hashes existing codes).
    """
    if not code or not user.backup_codes:
        return False
    for stored in list(user.backup_codes):
        if isinstance(stored, str) and '$' in stored and check_password(code, stored):
            user.backup_codes.remove(stored)
            return True
    return False


def generate_totp_secret():
    """Generate a new TOTP secret"""
    return pyotp.random_base32()


def get_totp_uri(secret, username, issuer='SoundWave'):
    """Generate TOTP URI for QR code"""
    totp = pyotp.TOTP(secret)
    return totp.provisioning_uri(name=username, issuer_name=issuer)


def generate_qr_code(uri):
    """Generate QR code image as base64 string"""
    qr = qrcode.QRCode(
        version=1,
        error_correction=qrcode.constants.ERROR_CORRECT_L,
        box_size=10,
        border=4,
    )
    qr.add_data(uri)
    qr.make(fit=True)
    
    img = qr.make_image(fill_color="black", back_color="white")
    
    # Convert to base64
    buffer = io.BytesIO()
    img.save(buffer, format='PNG')
    buffer.seek(0)
    img_base64 = base64.b64encode(buffer.getvalue()).decode()
    
    return f"data:image/png;base64,{img_base64}"


def _matching_time_step(totp, code):
    """The time step whose code this is, among those accepted now, or None."""
    now = time.time()
    current_step = totp.timecode(datetime.fromtimestamp(now, timezone.utc))
    for drift in ACCEPTED_STEP_DRIFTS:
        if pyotp.utils.strings_equal(str(code), totp.at(now, counter_offset=drift)):
            return current_step + drift
    return None


def _used_step_key(account_id, time_step):
    return f'two_factor_used_step:{account_id}:{time_step}'


def verify_account_totp(user, code):
    """Whether this is a current authenticator code for the account that it has not used before.

    An accepted code, and every older one still within the clock tolerance, is refused from
    then on, so a code that was seen being used is of no further use to whoever saw it.
    """
    if not user.two_factor_secret or not code:
        return False
    time_step = _matching_time_step(pyotp.TOTP(decrypt_secret(user.two_factor_secret)), code)
    if time_step is None:
        return False
    # add() stores only if absent, so of two requests sending one code only one is accepted.
    if not cache.add(_used_step_key(user.pk, time_step), True, USED_STEP_LIFETIME_SECONDS):
        return False
    cache.set_many(
        {_used_step_key(user.pk, time_step - age): True for age in range(1, OLDER_STEPS_STILL_ACCEPTED + 1)},
        USED_STEP_LIFETIME_SECONDS,
    )
    return True


def generate_backup_codes(count=10):
    """Generate backup codes"""
    codes = []
    for _ in range(count):
        code = '-'.join([
            secrets.token_hex(2).upper(),
            secrets.token_hex(2).upper(),
            secrets.token_hex(2).upper()
        ])
        codes.append(code)
    return codes

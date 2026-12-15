import os
import jwt
import re
from datetime import datetime, timedelta, timezone
from dateutil.parser import parse


addons_path = os.path.join(os.path.dirname(os.path.abspath(__file__))).replace('jwt_provider2', '')

regex = r"^[a-z0-9!#$%&'*+\/=?^_`{|}~-]+(?:\.[a-z0-9!#$%&'*+\/=?^_`{|}~-]+)*@(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$"

def is_valid_email(email):
    return re.search(regex, email)


def to_date(pg_time_string):
    return parse(pg_time_string)


def get_path(*paths):
    ''' Make a path
    '''
    return os.path.join(addons_path, *paths)

DEFAULT_SECRET_KEY = "EULOFuhetJ+CUdzE6PRBH6SEqn6RdvXVesGQw4wyImM="

# ---------------------------------------------------------------------------
# ACCESS TOKEN VALIDITY - single source of truth.
# Used for BOTH the JWT "exp" claim and the DB "expires" field, so the two
# can never disagree again. Change it here only.
# ---------------------------------------------------------------------------
ACCESS_TOKEN_VALIDITY = timedelta(days=1)


def token_expiry_utc():
    '''
    Return (issued_at, expires_at) as timezone-aware UTC datetimes.
    '''
    issued_at = datetime.now(timezone.utc)
    return issued_at, issued_at + ACCESS_TOKEN_VALIDITY

def key():
    return os.environ.get('ODOO_JWT_KEY') or DEFAULT_SECRET_KEY


def sign_token(payload):
    '''
    Generally sign a jwt token
    '''
    token = jwt.encode(
        payload,
        key(),
        algorithm='HS256'
    )
    return token


def decode_token(token):
    '''
    decode a given jwt token.

    Return the payload on success or raise exceptions on failure.

    '''
    # ======================= VALIDATION (JWT layer) ==========================
    # jwt.decode() is the actual cryptographic check. It:
    #   1. verifies the HS256 signature with key()   -> jwt.InvalidSignatureError
    #   2. compares the "exp" claim with UTC now     -> jwt.ExpiredSignatureError
    #   3. rejects malformed tokens                  -> jwt.DecodeError
    # It does NOT look at the DB "expires" field - only at "exp" inside the token.
    return jwt.decode(token, key(), algorithms=['HS256'])
    # =========================================================================

from __future__ import annotations

import contextvars
import json
import logging
import threading
from dataclasses import dataclass, field
from typing import Any

import firebase_admin
from firebase_admin import credentials, firestore
from google.auth.credentials import AnonymousCredentials, Credentials
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token as google_id_token

from .config import settings

logger = logging.getLogger(__name__)

APP_NAME = "haku"

# The signed-in user's raw Firebase ID token. The request middleware fills
# this in, and the token-backed Firestore client reads it for every RPC.
_request_token: contextvars.ContextVar[str] = contextvars.ContextVar(
    "haku_firebase_id_token", default=""
)


def set_request_token(token: str) -> contextvars.Token:
    return _request_token.set((token or "").strip())


def reset_request_token(token: contextvars.Token) -> None:
    _request_token.reset(token)


class AuthError(Exception):
    status_code = 401
    code = "AUTH_ERROR"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class AuthRequired(AuthError):
    status_code = 401
    code = "AUTH_REQUIRED"


class AuthInvalid(AuthError):
    status_code = 401
    code = "AUTH_INVALID"


class AuthUnavailable(AuthError):
    status_code = 503
    code = "AUTH_UNAVAILABLE"


class AdminRequired(AuthError):
    status_code = 403
    code = "ADMIN_REQUIRED"


class _AnonymousCredential(credentials.Base):
    """Enough of a credential for token verification.

    Firebase ID token verification needs only the project ID and Google's
    public certificates. It does not need a service-account private key.
    Firestore and the Admin Auth API still require real credentials.
    """

    def get_credential(self) -> AnonymousCredentials:
        return AnonymousCredentials()


class _RequestTokenCredential(Credentials):
    """Firestore credential backed by the current request's Firebase ID token.

    This is the no-service-account fallback. Firestore security rules decide
    what the token is allowed to read and write, so the token can never touch
    another user's documents.
    """

    def __init__(self) -> None:
        super().__init__()
        self.expiry = None

    @property
    def valid(self) -> bool:
        return bool(_request_token.get())

    @property
    def expired(self) -> bool:
        return False

    def refresh(self, request: Any) -> None:
        return None

    def apply(self, headers: dict[str, str], token: str | None = None) -> None:
        value = (token or _request_token.get() or "").strip()
        if value:
            headers["authorization"] = f"Bearer {value}"


@dataclass(frozen=True)
class AuthUser:
    uid: str
    email: str
    name: str
    picture: str = ""
    claims: dict[str, Any] = field(default_factory=dict)
    is_admin: bool = False


_app: Any | None = None
_app_lock = threading.Lock()
_certificate_checked = False
_certificate: credentials.Certificate | None = None


def _load_certificate() -> credentials.Certificate | None:
    global _certificate, _certificate_checked
    if _certificate_checked:
        return _certificate
    _certificate_checked = True

    try:
        if settings.firebase_service_account_json:
            _certificate = credentials.Certificate(
                json.loads(settings.firebase_service_account_json)
            )
        elif (
            settings.firebase_service_account_path
            and settings.firebase_service_account_path.exists()
        ):
            _certificate = credentials.Certificate(
                str(settings.firebase_service_account_path)
            )
    except Exception:
        logger.exception("Could not read the Firebase service account.")
        _certificate = None

    if _certificate is not None:
        logger.info("Firebase Admin credentials loaded.")
    else:
        logger.warning(
            "Firebase Admin credentials are missing. Auth verification will work, "
            "but profiles, chats, and admin key usage will use local SQLite."
        )
    return _certificate


def credentials_available() -> bool:
    return _load_certificate() is not None


def get_firebase_app() -> Any | None:
    global _app
    with _app_lock:
        if _app is not None:
            return _app

        try:
            credential = _load_certificate() or _AnonymousCredential()
            _app = firebase_admin.initialize_app(
                credential,
                {"projectId": settings.firebase_project_id},
                name=APP_NAME,
            )
        except ValueError:
            try:
                _app = firebase_admin.get_app(APP_NAME)
            except ValueError:
                logger.exception("Could not initialize Firebase Admin.")
                return None
        except Exception:
            logger.exception("Could not initialize Firebase Admin.")
            return None

        return _app


def get_firestore_client() -> Any | None:
    if not credentials_available():
        return None
    app = get_firebase_app()
    if app is None:
        return None
    try:
        return firestore.client(app=app)
    except Exception:
        logger.exception("Could not create the Firestore client.")
        return None


_token_client: Any | None = None
_token_client_lock = threading.Lock()


def get_request_firestore_client() -> Any | None:
    """Firestore client that authenticates with each request's ID token."""
    global _token_client
    with _token_client_lock:
        if _token_client is not None:
            return _token_client
        try:
            from google.cloud import firestore as google_firestore

            _token_client = google_firestore.Client(
                project=settings.firebase_project_id,
                credentials=_RequestTokenCredential(),
            )
        except Exception:
            logger.exception("Could not create the token-backed Firestore client.")
            return None
        return _token_client


def is_admin_email(email: str, claims: dict[str, Any] | None = None) -> bool:
    if claims and claims.get("admin") is True:
        return True
    normalized = (email or "").strip().lower()
    return bool(normalized) and normalized in {
        value.lower() for value in settings.admin_emails
    }


def user_from_claims(claims: dict[str, Any]) -> AuthUser:
    uid = str(claims.get("uid") or claims.get("sub") or "").strip()
    email = str(claims.get("email") or "").strip()
    name = str(claims.get("name") or "").strip() or email
    return AuthUser(
        uid=uid,
        email=email,
        name=name,
        picture=str(claims.get("picture") or ""),
        claims=claims,
        is_admin=is_admin_email(email, claims),
    )


# Google's Firebase verifier accepts a clock skew. Local machines (and WSL)
# are sometimes a few seconds behind Google's clock, which makes a freshly
# issued token look like it was "used too early". Thirty seconds is enough for
# normal drift without weakening the one-hour token lifetime.
_CLOCK_SKEW_SECONDS = 30


def verify_id_token(token: str) -> AuthUser:
    if not token:
        raise AuthRequired("Sign in to continue.")

    app = get_firebase_app()
    if app is None:
        raise AuthUnavailable(
            "Firebase authentication is not configured on the server."
        )

    try:
        claims = google_id_token.verify_firebase_token(
            token,
            google_requests.Request(),
            audience=settings.firebase_project_id,
            clock_skew_in_seconds=_CLOCK_SKEW_SECONDS,
        )
    except ValueError as exc:
        message = str(exc).lower()
        if "expired" in message:
            raise AuthInvalid("Your session expired. Sign in again.") from exc
        logger.warning("Firebase rejected the ID token: %s", exc)
        raise AuthInvalid("That sign-in could not be verified. Sign in again.") from exc
    except Exception as exc:
        logger.exception("Firebase token verification is unavailable.")
        raise AuthUnavailable(
            "Firebase authentication is temporarily unavailable."
        ) from exc

    user = user_from_claims(claims)
    if not user.uid:
        raise AuthInvalid("That sign-in did not include a user id.")
    return user


def mask_key(key: str) -> str:
    value = (key or "").strip()
    if len(value) <= 8:
        return "••••"
    return f"••••{value[-6:]}"

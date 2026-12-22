"""Verify bearer JWTs against explicitly configured OIDC issuer/audience/JWKS."""
import asyncio
from dataclasses import dataclass
import time
from urllib.parse import urlparse

import httpx
import jwt


class AuthenticationError(Exception):
    def __init__(self, code="UNAUTHENTICATED", status=401):
        self.code, self.http_status = code, status
        super().__init__(code)


@dataclass(frozen=True)
class VerifiedIdentity:
    issuer: str
    subject: str
    display_name: str | None = None


class OIDCVerifier:
    def __init__(self, settings, *, transport=None):
        self.settings = settings
        self.transport = transport
        self.keys = {}
        self.expires_at = 0
        self.lock = asyncio.Lock()

    def _configured(self):
        s = self.settings
        if not all((s.oidc_issuer, s.oidc_audience, s.oidc_jwks_url)):
            raise AuthenticationError("AUTHENTICATION_NOT_CONFIGURED", 503)
        for value in (s.oidc_issuer, s.oidc_jwks_url):
            parsed = urlparse(value)
            if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
                raise AuthenticationError("AUTHENTICATION_NOT_CONFIGURED", 503)

    async def _refresh(self):
        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=self.settings.oidc_timeout_seconds,
                                         follow_redirects=False, trust_env=False) as client:
                response = await client.get(self.settings.oidc_jwks_url, headers={"Accept": "application/json"})
                response.raise_for_status()
                if len(response.content) > 1024 * 1024:
                    raise ValueError("Oversized JWKS")
                data = response.json()
            keys = {}
            if not isinstance(data.get("keys"), list) or not 1 <= len(data["keys"]) <= 100:
                raise ValueError("Invalid JWKS")
            for key in data["keys"]:
                if key.get("use", "sig") != "sig" or key.get("kty") not in ("RSA", "EC"):
                    continue
                kid = key.get("kid")
                if not isinstance(kid, str) or not kid or kid in keys or key.get("alg") not in (None, "RS256", "ES256"):
                    raise ValueError("Invalid signing key identity")
                if "key_ops" in key and "verify" not in key["key_ops"]:
                    continue
                keys[kid] = jwt.PyJWK.from_dict(key)
            if not keys:
                raise ValueError("No signing keys")
            self.keys = keys
            self.expires_at = time.monotonic() + self.settings.oidc_jwks_cache_seconds
        except (httpx.HTTPError, ValueError, KeyError, TypeError, jwt.PyJWTError) as error:
            raise AuthenticationError("AUTHENTICATION_DEPENDENCY_UNAVAILABLE", 503) from error

    async def verify(self, authorization):
        if not isinstance(authorization, str) or not authorization.startswith("Bearer "):
            raise AuthenticationError()
        token = authorization[7:]
        if not token or len(token) > 16384 or " " in token:
            raise AuthenticationError()
        self._configured()
        try:
            header = jwt.get_unverified_header(token)
            kid, algorithm = header.get("kid"), header.get("alg")
            if not isinstance(kid, str) or algorithm not in ("RS256", "ES256"):
                raise AuthenticationError()
            # Never follow token-supplied jku/x5u/issuer URLs. Unknown kids while
            # the cache is fresh are rejected instead of triggering unbounded IO.
            if time.monotonic() >= self.expires_at:
                async with self.lock:
                    if time.monotonic() >= self.expires_at:
                        await self._refresh()
            key = self.keys.get(kid)
            if key is None or key.algorithm_name != algorithm:
                raise AuthenticationError()
            claims = jwt.decode(token, key.key, algorithms=[algorithm], issuer=self.settings.oidc_issuer,
                                audience=self.settings.oidc_audience, options={"require": ["iss", "sub", "aud", "exp", "iat"]})
            subject = claims.get("sub")
            if not isinstance(subject, str) or not subject.strip() or len(subject) > 512:
                raise AuthenticationError()
            name = claims.get("name")
            return VerifiedIdentity(self.settings.oidc_issuer, subject,
                                    name[:200] if isinstance(name, str) else None)
        except (jwt.PyJWTError, ValueError, TypeError) as error:
            raise AuthenticationError() from error


class IntegrationVerifier:
    """Explicit fixed test principal, never accepted in development/production."""
    def __init__(self, settings):
        if (settings.runtime_environment != 'integration' or not settings.integration_auth_enabled
                or not settings.integration_auth_token or len(settings.integration_auth_token.get_secret_value()) < 24):
            raise ValueError('隔离测试认证需要integration环境和至少24字符独立令牌')
        self.token = settings.integration_auth_token.get_secret_value()
        self.subject = settings.integration_auth_subject

    async def verify(self, authorization):
        import hmac
        if not isinstance(authorization,str) or not hmac.compare_digest(authorization,'Bearer '+self.token):
            raise AuthenticationError()
        return VerifiedIdentity('urn:oria:integration', self.subject, '集成验收用户')

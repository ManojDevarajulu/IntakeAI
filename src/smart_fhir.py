"""Deterministic SMART on FHIR OAuth2 / PKCE Discovery Validator.

Builds and validates `.well-known/smart-configuration` manifests against SMART App
Launch Framework v2 requirements (HTTPS endpoints, PKCE S256, scopes, and capabilities).
"""

from __future__ import annotations

from typing import Any, Dict, List


_REQUIRED_FIELDS = (
    "authorization_endpoint",
    "token_endpoint",
    "capabilities",
    "code_challenge_methods_supported",
)

_CORE_SCOPES = {"openid", "fhirUser"}


def default_smart_configuration(base_url: str = "https://intake.example.org") -> Dict[str, Any]:
    """Return a compliant sample SMART App Launch v2 configuration manifest."""
    base = base_url.rstrip("/")
    return {
        "issuer": base,
        "jwks_uri": f"{base}/.well-known/jwks.json",
        "authorization_endpoint": f"{base}/oauth2/authorize",
        "token_endpoint": f"{base}/oauth2/token",
        "grant_types_supported": ["authorization_code"],
        "code_challenge_methods_supported": ["S256"],
        "scopes_supported": [
            "openid",
            "fhirUser",
            "launch",
            "launch/patient",
            "offline_access",
            "patient/Patient.rs",
            "patient/Condition.rs",
            "patient/ServiceRequest.crus",
            "patient/Coverage.rs",
        ],
        "response_types_supported": ["code"],
        "capabilities": [
            "launch-ehr",
            "launch-standalone",
            "client-public",
            "client-confidential-symmetric",
            "context-ehr-patient",
            "permission-patient",
            "sso-openid-connect",
        ],
    }


class SMARTConfigValidator:
    """Validates SMART on FHIR OAuth2 + PKCE security and discovery fields."""

    @staticmethod
    def validate(config: Dict[str, Any]) -> Dict[str, Any]:
        errors: List[str] = []
        warnings: List[str] = []

        for key in _REQUIRED_FIELDS:
            if not config.get(key):
                errors.append(f"Missing required SMART field '{key}'")

        for endpoint_key in ("authorization_endpoint", "token_endpoint"):
            val = str(config.get(endpoint_key, "")).strip()
            if val and not val.startswith("https://"):
                errors.append(f"{endpoint_key} must use HTTPS in production (got '{val}')")

        pkce = config.get("code_challenge_methods_supported") or []
        if "S256" not in pkce:
            errors.append("PKCE S256 is required in code_challenge_methods_supported (plain is insecure)")

        grants = config.get("grant_types_supported") or []
        if grants and "authorization_code" not in grants:
            errors.append("grant_types_supported must allow 'authorization_code'")

        caps = set(config.get("capabilities") or [])
        if caps and not (caps & {"launch-ehr", "launch-standalone"}):
            warnings.append("capabilities lists neither 'launch-ehr' nor 'launch-standalone'")

        scopes = set(config.get("scopes_supported") or [])
        if scopes and not (scopes & _CORE_SCOPES):
            warnings.append("scopes_supported missing OpenID/FHIR identity scopes ('openid', 'fhirUser')")

        return {
            "is_valid": len(errors) == 0,
            "errors": errors,
            "warnings": warnings,
        }

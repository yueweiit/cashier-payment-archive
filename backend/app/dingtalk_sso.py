"""Resolve a DingTalk website authorization code to an internal employee UserID."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx

from .eims_sso import SsoError, validate_origin
from .external_expenses import ExternalExpenseError, dingtalk_app_credentials, dingtalk_app_token


@dataclass(frozen=True)
class DingTalkSettings:
    app_key: str
    app_secret: str
    public_base_url: str

    @property
    def secure_cookies(self) -> bool:
        return self.public_base_url.lower().startswith("https://")


def settings() -> DingTalkSettings:
    app_key, app_secret = dingtalk_app_credentials()
    origin = os.environ.get("PAYMENT_PUBLIC_BASE_URL", "").strip().rstrip("/")
    if not (app_key and app_secret and origin):
        raise SsoError("dingtalk_not_configured")
    validate_origin(origin)
    return DingTalkSettings(app_key, app_secret, origin)


def authorize_url(config: DingTalkSettings, state: str) -> str:
    query = urlencode({
        "response_type": "code",
        "client_id": config.app_key,
        "redirect_uri": f"{config.public_base_url}/api/auth/dingtalk/callback",
        "scope": "openid",
        "prompt": "consent",
        "state": state,
    })
    return f"https://login.dingtalk.com/oauth2/auth?{query}"


def _response_object(response: httpx.Response) -> dict[str, Any]:
    response.raise_for_status()
    obj = response.json()
    if not isinstance(obj, dict):
        raise ValueError("Invalid DingTalk response")
    return obj


def _required_string(obj: dict[str, Any], key: str, error: str) -> str:
    value = obj.get(key)
    if not isinstance(value, str) or not value.strip():
        raise SsoError(error)
    return value


def employee_id_for_code(config: DingTalkSettings, code: str) -> str:
    with httpx.Client(timeout=8.0, follow_redirects=False) as client:
        try:
            token = _response_object(client.post(
                "https://api.dingtalk.com/v1.0/oauth2/userAccessToken",
                json={"clientId": config.app_key, "clientSecret": config.app_secret,
                      "grantType": "authorization_code", "code": code},
            ))
        except (httpx.HTTPError, ValueError) as exc:
            raise SsoError("dingtalk_token_failed") from exc
        access_token = _required_string(token, "accessToken", "dingtalk_token_failed")
        try:
            profile = _response_object(client.get(
                "https://api.dingtalk.com/v1.0/contact/users/me",
                headers={"x-acs-dingtalk-access-token": access_token},
            ))
        except (httpx.HTTPError, ValueError) as exc:
            raise SsoError("dingtalk_identity_failed") from exc
        union_id = _required_string(profile, "unionId", "dingtalk_identity_failed")
        try:
            corporate_token = dingtalk_app_token(client, config.app_key, config.app_secret)
            directory = _response_object(client.post(
                "https://oapi.dingtalk.com/topapi/user/getbyunionid",
                params={"access_token": corporate_token},
                json={"unionid": union_id},
            ))
        except (httpx.HTTPError, ValueError, ExternalExpenseError) as exc:
            raise SsoError("dingtalk_directory_failed") from exc

    errcode = str(directory.get("errcode"))
    if errcode == "60121":
        raise SsoError("dingtalk_not_member")
    member = directory.get("result")
    if errcode != "0" or not isinstance(member, dict):
        raise SsoError("dingtalk_directory_failed")
    contact_type = str(member.get("contact_type"))
    if contact_type == "1":
        raise SsoError("dingtalk_not_member")
    if contact_type != "0":
        raise SsoError("dingtalk_directory_failed")
    return _required_string(member, "userid", "dingtalk_directory_failed")

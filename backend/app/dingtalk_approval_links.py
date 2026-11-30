"""Validated cross-platform DingTalk approval links."""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit


APPLINK = "https://applink.dingtalk.com/page/link"
APPROVAL_PAGE = "https://aflow.dingtalk.com/dingtalk/mobile/homepage.htm"
DESKTOP_LINK = "dingtalk://dingtalkclient/page/link"
IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,200}")


def approval_applink(corp_id: str | None, instance_id: str | None) -> str | None:
    if not all(isinstance(value, str) and IDENTIFIER.fullmatch(value) for value in (corp_id, instance_id)):
        return None
    # Shape of the instance URL in DingTalk's bpms_instance_change event.
    params = urlencode({
        "corpid": corp_id, "dd_share": "false", "showmenu": "false", "dd_progress": "false",
        "back": "native", "procInstId": instance_id, "taskId": "", "swfrom": "isv",
        "dinghash": "approval", "dtaction": "os",
    })
    target = f"{APPROVAL_PAGE}?{params}#approval"
    return f"{APPLINK}?{urlencode({'url': target, 'targetDesktop': 'popupWindow'})}"


def cached_approval_links(url: str | None, instance_id: str | None) -> tuple[str | None, str | None]:
    """Validate the saved AppLink and derive the desktop client link for the same instance."""
    if not url or not url.startswith(APPLINK + "?url="):
        return None, None
    try:
        target, = parse_qs(urlsplit(url).query)["url"]
        query = urlsplit(target).query
        corp_id, = parse_qs(query)["corpid"]
    except (ValueError, KeyError):
        return None, None
    if approval_applink(corp_id, instance_id) != url:
        return None, None
    desktop_target = urlunsplit((
        "https", "aflow.dingtalk.com", "/dingtalk/pc/query/pchomepage.htm", query, "/approval",
    ))
    desktop_params = urlencode({"url": desktop_target, "pc_slide": "true", "targetDesktop": "popupWindow"})
    return url, f"{DESKTOP_LINK}?{desktop_params}"

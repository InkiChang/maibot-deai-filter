"""Fail-closed extraction of a text-only personal message envelope."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


WECHAT_PLATFORM = "weixin_clawbot"


def _valid_id(value: Any) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 256 and value == value.strip() and value.isprintable()


@dataclass(frozen=True, repr=False)
class OwnerBinding:
    account_id: str
    user_id: str
    session_id: str

    @classmethod
    def from_config(cls, cfg: dict) -> OwnerBinding | None:
        sessions = cfg.get("allowed_targets")
        if not isinstance(sessions, list) or len(sessions) != 1:
            return None
        ids = (cfg.get("owner_account_id"), cfg.get("owner_user_id"), sessions[0])
        if not all(_valid_id(value) for value in ids) or len(f"{WECHAT_PLATFORM}:{ids[1]}") > 256:
            return None
        return cls(*ids)


def _contradicts_private(data: dict) -> bool:
    return (data.get("group_info") is not None or data.get("group_id") is not None
            or data.get("is_group", False) is not False or data.get("is_private", True) is not True)


def private_text_envelope(message: Any, binding: OwnerBinding) -> tuple[str, str, str, str, str] | None:
    """Authorize the host envelope before inspecting any content; no fallback to session alone."""
    if not isinstance(message, dict):
        return None
    if (message.get("platform") != WECHAT_PLATFORM or message.get("account_id") != binding.account_id
            or message.get("session_id") != binding.session_id or _contradicts_private(message)):
        return None
    info = message.get("message_info")
    # v1.4.5 serializes message_info.group_info explicitly, including None.
    # An absent discriminator is unknown, not a positive indication of private chat.
    if not isinstance(info, dict) or "group_info" not in info or _contradicts_private(info):
        return None
    user = info.get("user_info")
    if not isinstance(user, dict) or user.get("user_id") != binding.user_id:
        return None
    if any(message.get(flag, False) is not False for flag in ("is_picture", "is_emoji", "is_notify")):
        return None
    message_id = message.get("message_id")
    if not _valid_id(message_id):
        return None
    parts = message.get("raw_message")
    if not isinstance(parts, list) or not parts:
        return None
    text_parts: list[str] = []
    for part in parts:
        if not isinstance(part, dict) or part.get("type") != "text":
            return None
        data = part.get("data")
        if isinstance(data, str):
            text_parts.append(data)
        elif isinstance(data, dict) and isinstance(data.get("text"), str):
            text_parts.append(data["text"])
        else:
            return None
    text = "".join(text_parts).strip()
    if not text or len(text) > 4000:
        return None
    return WECHAT_PLATFORM, binding.user_id, binding.session_id, message_id, text

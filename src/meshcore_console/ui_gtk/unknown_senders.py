"""What the app says about DMs it holds until their sender's advert arrives."""

from __future__ import annotations

from meshcore_console.core.enums import EventType
from meshcore_console.core.models import UnknownSender


def held_message_toast(event_type: str, data: dict, senders: list[UnknownSender]) -> str | None:
    """What a toast says when a DM can't be read yet, or could be after all.
    None if that has changed since: ``senders`` are those we can't read now."""
    if event_type == EventType.MESSAGES_RECOVERED:
        count = data["count"]
        return f"{count} earlier message{'' if count == 1 else 's'} from {data['peer_name']}"
    if (data["key_prefix"], data["name"]) not in {(s.key_prefix, s.name) for s in senders}:
        return None
    if data["name"]:
        return f"{data['name']} messaged you. Add them in Peers > Pending to read it."
    return "Someone may be messaging you, but you need their advert. See Channels."


def unknown_sender_text(senders: list[UnknownSender]) -> str:
    """The notice above the channels: who we can't read yet, and what to do."""
    names = [sender.name for sender in senders if sender.name]
    lines = [f"{name} messaged you. Add them in Peers > Pending to read it." for name in names[:2]]
    if len(names) > 2:  # the notice must not push the chat off the screen
        lines.append(f"{len(names) - 2} more messaged you. See Peers > Pending.")
    prefixes = [sender.key_prefix.upper() for sender in senders if not sender.name]
    if prefixes:
        shown = ", ".join(prefixes[:3])
        if len(prefixes) > 3:
            shown += f" and {len(prefixes) - 3} more"
        lines.append(
            f"Someone may be messaging you (key starts with {shown}), "
            "but you haven't received their advert.\n"
            "Ask them to send one. Their messages will appear here when it arrives."
        )
    return "\n".join(lines)

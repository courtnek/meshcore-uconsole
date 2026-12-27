from meshcore_console.core.enums import EventType
from meshcore_console.core.models import UnknownSender
from meshcore_console.ui_gtk.unknown_senders import held_message_toast, unknown_sender_text


def test_notice_names_only_whom_it_can() -> None:
    assert unknown_sender_text([]) == ""
    text = unknown_sender_text([UnknownSender("e3"), UnknownSender("5a", name="Zed")])
    assert text.startswith("Zed messaged you.") and "key starts with E3)" in text
    many = unknown_sender_text([UnknownSender(f"0{i}") for i in range(5)])
    assert "00, 01, 02 and 2 more" in many
    named = unknown_sender_text([UnknownSender("e3", name=f"N{i}") for i in range(30)])
    assert named.count("\n") == 2 and named.endswith("28 more messaged you. See Peers > Pending.")


def test_toasts() -> None:
    late = EventType.MESSAGES_RECOVERED
    assert held_message_toast(late, {"peer_name": "Bob", "count": 1}, []) == (
        "1 earlier message from Bob"
    )
    assert held_message_toast(late, {"peer_name": "Bob", "count": 2}, []) == (
        "2 earlier messages from Bob"
    )
    unknown = EventType.UNKNOWN_SENDER
    zed, nobody = {"key_prefix": "5a", "name": "Zed"}, {"key_prefix": "5a", "name": None}
    senders = [UnknownSender("5a", name="Zed"), UnknownSender("5a")]
    assert "Zed" in held_message_toast(unknown, zed, senders)
    assert "advert" in held_message_toast(unknown, nobody, senders)
    assert held_message_toast(unknown, nobody, senders[:1]) is None  # read or named since

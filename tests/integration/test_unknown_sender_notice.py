"""Channels says when a DM can't be read yet, and stops when dismissed or resolved."""

from datetime import UTC, datetime

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw

from meshcore_console.core.models import Message, UnknownSender
from meshcore_console.mock import MockMeshcoreClient
from meshcore_console.ui_gtk.layout import Layout
from meshcore_console.ui_gtk.state import UiEventStore
from meshcore_console.ui_gtk.views.messages import MessagesView
from meshcore_console.ui_gtk.widgets import MessageBubble


def _labels(widget) -> list[str]:
    found = [widget.get_label()] if hasattr(widget, "get_label") else []
    child = widget.get_first_child()
    while child is not None:
        found += _labels(child)
        child = child.get_next_sibling()
    return [text for text in found if text]


def test_notice_follows_the_unknown_senders() -> None:
    Adw.init()
    client = MockMeshcoreClient()
    store = UiEventStore(client)
    view = MessagesView(client, store, Layout(1264))
    assert not view._unknown_notice.get_visible()

    client._unknown_senders.append(UnknownSender("e3"))
    store.emit("events-available")
    assert view._unknown_notice.get_visible() and "E3" in view._unknown_label.get_text()

    view._on_dismiss_unknown(None)
    assert not view._unknown_notice.get_visible() and client.unknown_senders() == []


def test_a_message_read_late_says_so() -> None:
    Adw.init()
    message = Message("m1", "Bob", "hi", created_at=datetime.now(UTC), recovered=True)
    bubble = MessageBubble(message, MockMeshcoreClient(), lambda *_: None)
    assert any("(read late)" in text for text in _labels(bubble))

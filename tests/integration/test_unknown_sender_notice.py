"""Channels says when a DM can't be read yet, and stops when dismissed or resolved."""

from datetime import UTC, datetime
from types import SimpleNamespace

import gi
import pytest

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, GLib

from meshcore_console.core.models import Message, UnknownSender
from meshcore_console.mock import MockMeshcoreClient
from meshcore_console.ui_gtk.layout import Layout
from meshcore_console.ui_gtk.state import UiEventStore
from meshcore_console.ui_gtk.views.messages import MessagesView
from meshcore_console.ui_gtk.widgets import MessageBubble
from meshcore_console.ui_gtk.windows.main_window import MainWindow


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


@pytest.mark.skipif(Gdk.Display.get_default() is None, reason="needs GTK display")
def test_a_waiting_toast_goes_once_the_sender_is_known(monkeypatch) -> None:
    Adw.init()
    client = MockMeshcoreClient()
    monkeypatch.setattr(MainWindow, "_autoconnect", lambda _self: False)
    window = MainWindow(application=None, service=client)
    try:
        while GLib.MainContext.default().iteration(False):
            pass
        event = {"type": "unknown_sender", "data": {"key_prefix": "e3", "name": None}}
        batches = [
            [event],
            [{"type": "messages_recovered", "data": {"peer_name": "B", "count": 1}}],
        ]
        store = SimpleNamespace(since=lambda _cursor, limit: (0, batches.pop(0)))
        monkeypatch.setattr(window, "_event_store", store)
        client._unknown_senders.append(UnknownSender("e3"))
        window._on_events_available(None)
        (toast,) = window._sender_toasts.values()
        gone = []
        toast.connect("dismissed", gone.append)
        client._unknown_senders.clear()
        window._on_events_available(None)
        assert gone == [toast] and window._sender_toasts == {}
    finally:
        window.destroy()

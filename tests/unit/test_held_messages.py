"""A DM from a node whose advert we haven't heard is held, announced and read later."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from openhop_core.node.handlers.advert import AdvertHandler
from openhop_core.protocol import LocalIdentity, PacketBuilder

from meshcore_console.core.enums import EventType
from meshcore_console.meshcore.client import MeshcoreClient
from meshcore_console.meshcore.config import runtime_config_from_settings
from meshcore_console.meshcore.db import MIGRATIONS, open_db
from meshcore_console.meshcore.held_messages import MAX_HELD, HeldMessageStore, open_direct_message
from meshcore_console.meshcore.packet_codec import packet_to_dict
from meshcore_console.meshcore.settings import MeshcoreSettings
from meshcore_console.mock import MockOpenHopCoreSession

HEARD = "2026-12-26T23:19:42+00:00"


class Session(MockOpenHopCoreSession):
    """The mock session with a real identity, and only the events a test queues."""

    def __init__(self, identity: LocalIdentity) -> None:
        super().__init__(runtime_config_from_settings(MeshcoreSettings()))
        super().drain_events(1000)
        self.identity = identity

    def get_public_key(self) -> str:
        return self.identity.get_public_key().hex()

    def open_direct_message(self, payload_hex: str, public_key: str) -> dict | None:
        return open_direct_message(self.identity, payload_hex, public_key)


@pytest.fixture
def me() -> LocalIdentity:
    return LocalIdentity()


@pytest.fixture
def db_file(tmp_path) -> str:
    return str(tmp_path / "test.db")


def start(me: LocalIdentity, db_file: str, monkeypatch) -> MeshcoreClient:
    from meshcore_console.meshcore import client as client_mod

    conn = open_db(db_file)
    monkeypatch.setattr(client_mod, "open_db", lambda *a, **k: conn)
    return MeshcoreClient(session=Session(me), require_openhop=False)


@pytest.fixture
def client(me, db_file, monkeypatch) -> MeshcoreClient:
    return start(me, db_file, monkeypatch)


def dm(sender: LocalIdentity, to: LocalIdentity, text: str, ts: int, *, attempt=0, txt_type=0):
    contact = SimpleNamespace(
        public_key=to.get_public_key().hex(), name="me", out_path=b"", out_path_len=-1
    )
    packet, _crc = PacketBuilder.create_text_message(
        contact,
        sender,
        text,
        attempt=attempt,
        message_type="flood",
        txt_type=txt_type,
        timestamp=ts,
    )
    return {"type": EventType.PACKET, "received_at": HEARD, "data": packet_to_dict(packet)}


def advert(sender: LocalIdentity, name: str) -> dict:
    heard: list[dict] = []
    events = SimpleNamespace(publish_sync=lambda _type, data: heard.append(data))
    packet = PacketBuilder.create_advert(sender, name, flags=1)
    asyncio.run(AdvertHandler(lambda _m: None, events, None)(packet))
    return {"type": EventType.MESH_NODE_DISCOVERED, "data": heard[0]}


def deliver(client: MeshcoreClient, *events: dict) -> list[dict]:
    """Feed events in, and return everything the UI is handed for them."""
    for event in events:
        client._append_event(event)
    seen = client.poll_events()
    return seen + client.poll_events()  # events raised while processing the first batch


def of_type(events: list[dict], etype: str) -> list[dict]:
    return [e["data"] for e in events if e["type"] == etype]


def stranger_like(me: LocalIdentity, *, same_byte_as: LocalIdentity) -> LocalIdentity:
    while True:
        other = LocalIdentity()
        if other.get_public_key()[0] == same_byte_as.get_public_key()[0]:
            return other


def test_an_unreadable_dm_is_announced_once(client, me) -> None:
    bob = LocalIdentity()
    first = dm(bob, me, "hi", 100)
    events = deliver(client, first, first, dm(bob, me, "hi", 100, attempt=1))

    prefix = bob.get_public_key().hex()[:2]
    assert [d["key_prefix"] for d in of_type(events, EventType.UNKNOWN_SENDER)] == [prefix]
    assert [(s.key_prefix, s.name) for s in client.unknown_senders()] == [(prefix, None)]
    assert client.list_messages() == []


def test_the_advert_unlocks_held_messages(client, me) -> None:
    bob = LocalIdentity()
    # the same message sent twice (a retry), then another
    deliver(
        client,
        dm(bob, me, "hi", 100),
        dm(bob, me, "hi", 100, attempt=1),
        dm(bob, me, "still there?", 160),
    )
    events = deliver(client, advert(bob, "Bob"))

    messages = client.list_messages()
    assert [(m.sender_id, m.body, m.recovered) for m in messages] == [
        ("Bob", "hi", True),
        ("Bob", "still there?", True),
    ]
    assert messages[0].created_at == datetime.fromisoformat(HEARD)  # when it was heard
    (channel,) = [c for c in client.list_channels() if c.kind == "dm"]
    assert (channel.peer_name, channel.unread_count) == ("Bob", 2)
    assert of_type(events, EventType.MESSAGES_RECOVERED) == [{"peer_name": "Bob", "count": 2}]
    assert client.unknown_senders() == []

    deliver(client, advert(bob, "Bob"))
    assert len(client.list_messages()) == 2  # delivered once


def test_held_messages_survive_a_restart(me, db_file, monkeypatch) -> None:
    bob = LocalIdentity()
    deliver(start(me, db_file, monkeypatch), dm(bob, me, "hi", 100))

    client = start(me, db_file, monkeypatch)
    deliver(client, advert(bob, "Bob"))
    assert [m.body for m in client.list_messages()] == ["hi"]

    again = start(me, db_file, monkeypatch)
    assert [(m.body, m.recovered) for m in again.list_messages()] == [("hi", True)]


def test_another_node_with_the_same_first_byte_unlocks_nothing(client, me) -> None:
    bob = LocalIdentity()
    twin = stranger_like(me, same_byte_as=bob)
    deliver(client, dm(bob, me, "hi", 100))
    events = deliver(client, advert(twin, "Twin"))
    assert client.list_messages() == [] and not of_type(events, EventType.MESSAGES_RECOVERED)
    assert len(client.unknown_senders()) == 1

    deliver(client, advert(bob, "Bob"))
    assert [(m.sender_id, m.body) for m in client.list_messages()] == [("Bob", "hi")]


def test_a_known_contacts_dm_is_left_to_openhop_core(client, me) -> None:
    bob = LocalIdentity()
    deliver(client, advert(bob, "Bob"))
    events = deliver(client, dm(bob, me, "hi", 100))
    assert client.unknown_senders() == [] and not of_type(events, EventType.UNKNOWN_SENDER)


def test_dms_between_others_are_ignored(client, me) -> None:
    other = LocalIdentity()
    while other.get_public_key()[0] == me.get_public_key()[0]:
        other = LocalIdentity()
    deliver(client, dm(LocalIdentity(), other, "private", 100))
    assert client.unknown_senders() == []


def test_a_pending_contact_is_named_and_adding_it_delivers(client, me) -> None:
    client._settings.auto_add_contacts = False
    bob = LocalIdentity()
    deliver(client, dm(bob, me, "hi", 100))
    events = deliver(client, advert(bob, "Bob"))
    assert [s.name for s in client.unknown_senders()] == ["Bob"]
    assert [d["name"] for d in of_type(events, EventType.UNKNOWN_SENDER)] == ["Bob"]
    assert client.list_messages() == []

    # also when the advert came first
    carol = LocalIdentity()
    deliver(client, advert(carol, "Carol"), dm(carol, me, "hello", 100))
    assert {s.name for s in client.unknown_senders()} >= {"Carol"}

    assert client.add_pending_contact(bob.get_public_key().hex())
    assert [(m.sender_id, m.body) for m in client.list_messages()] == [("Bob", "hi")]


def test_a_dismissed_sender_stays_quiet_but_is_still_recovered(client, me) -> None:
    bob = LocalIdentity()
    deliver(client, dm(bob, me, "hi", 100))
    client.dismiss_unknown_senders()
    events = deliver(client, dm(bob, me, "again", 200))
    assert client.unknown_senders() == [] and not of_type(events, EventType.UNKNOWN_SENDER)

    deliver(client, advert(bob, "Bob"))
    assert [m.body for m in client.list_messages()] == ["hi", "again"]


def test_cli_text_is_not_shown_as_chat(client, me) -> None:
    bob = LocalIdentity()
    deliver(client, dm(bob, me, "reboot", 100, txt_type=1), dm(bob, me, "ver", 101, txt_type=3))
    events = deliver(client, advert(bob, "Bob"))
    assert client.list_messages() == [] and client.unknown_senders() == []
    assert not of_type(events, EventType.MESSAGES_RECOVERED)


def test_the_store_is_bounded(tmp_path) -> None:
    store = HeldMessageStore(open_db(str(tmp_path / "test.db")))
    for i in range(MAX_HELD + 5):
        assert store.hold(f"{i:016X}", "e3", HEARD, {"payload_hex": f"{i:02x}"})
    assert not store.hold(f"{MAX_HELD:016X}", "e3", HEARD, {})  # already held
    held = store.for_sender("e3")
    assert len(held) == MAX_HELD and held[0].packet_hash == f"{5:016X}"


def test_migration_repeats_safely(tmp_path) -> None:
    path = str(tmp_path / "test.db")
    conn = open_db(path)
    conn.execute("UPDATE schema_version SET version = 12")
    conn.commit()
    conn.close()
    version = open_db(path).execute("SELECT version FROM schema_version").fetchone()[0]
    assert version == len(MIGRATIONS) == 13


def test_open_direct_message_rejects_bad_input() -> None:
    me, bob = LocalIdentity(), LocalIdentity()
    payload = dm(bob, me, "hi", 100)["data"]["payload_hex"]
    key = bob.get_public_key().hex()
    opened = open_direct_message(me, payload, key)
    assert opened and (opened["text"], opened["timestamp"], opened["txt_type"]) == ("hi", 100, 0)
    assert open_direct_message(me, payload[:6], key) is None
    assert open_direct_message(me, payload, key[:16]) is None
    assert open_direct_message(me, payload, LocalIdentity().get_public_key().hex()) is None
    assert open_direct_message(me, payload, datetime.now(UTC).isoformat()) is None

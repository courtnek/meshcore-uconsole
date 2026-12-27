"""A DM from a node whose advert we haven't heard is held, announced and read later."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from openhop_core.node.handlers.advert import AdvertHandler
from openhop_core.node.node import MeshNode
from openhop_core.protocol import LocalIdentity, PacketBuilder

from meshcore_console.core.enums import EventType
from meshcore_console.core.models import Message
from meshcore_console.meshcore import held_messages, state_store
from meshcore_console.meshcore.client import MeshcoreClient
from meshcore_console.meshcore.config import runtime_config_from_settings
from meshcore_console.meshcore.db import MIGRATIONS, open_db
from meshcore_console.meshcore.event_bridge import attach_dispatcher_callbacks
from meshcore_console.meshcore.held_messages import MAX_HELD, HeldMessageStore, open_direct_message
from meshcore_console.meshcore.packet_codec import packet_to_dict
from meshcore_console.meshcore.settings import MeshcoreSettings
from meshcore_console.meshcore.state_store import MessageStore
from meshcore_console.mock import MockOpenHopCoreSession
from meshcore_console.ui_gtk.unknown_senders import held_message_toast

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
    return {"type": EventType.UNREADABLE_DM, "received_at": HEARD, "data": packet_to_dict(packet)}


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


def test_a_dm_and_its_advert_in_one_batch(client, me) -> None:
    """The radio saw the DM before the app had made a contact of the advert."""
    bob = LocalIdentity()
    events = deliver(client, advert(bob, "Bob"), dm(bob, me, "hi", 100))
    assert [m.body for m in client.list_messages()] == ["hi"]
    assert client.unknown_senders() == [] and not of_type(events, EventType.UNKNOWN_SENDER)
    assert client._held_messages.for_sender(bob.get_public_key().hex()[:2]) == []


def hear(me: LocalIdentity, contacts: list, *packets) -> list[dict]:
    """What the app is told when openhop_core receives ``packets``."""

    class Radio:
        def set_rx_callback(self, _callback) -> None:
            pass

        def get_last_rssi(self) -> int:
            return -80

        def get_last_snr(self) -> float:
            return 5.0

    book = SimpleNamespace(contacts=contacts)
    events: list[dict] = []

    async def receive() -> None:
        node = MeshNode(Radio(), me, config={"node": {"name": "me"}}, contacts=book)
        attach_dispatcher_callbacks(node=node, emit=events.append, logger=lambda _m: None)
        for packet in packets:
            await node.dispatcher._process_received_packet(packet.write_to())

    asyncio.run(receive())
    return [e for e in events if e["type"] == EventType.UNREADABLE_DM]


def dm_packet(sender: LocalIdentity, to: LocalIdentity, *, route="flood", path=()):
    contact = SimpleNamespace(
        public_key=to.get_public_key().hex(), name="me", out_path=list(path), out_path_len=len(path)
    )
    return PacketBuilder.create_text_message(
        contact, sender, "hi", message_type=route, timestamp=100
    )[0]


def test_only_what_openhop_core_could_not_deliver_is_reported(me) -> None:
    bob = LocalIdentity()
    packet = dm_packet(bob, me)
    (event,) = hear(me, [], packet, packet)  # the second copy is a duplicate
    assert event["data"]["payload_hex"] == packet.get_payload().hex()
    assert event["data"]["wire_hex"] == packet.write_to().hex()
    assert datetime.now(UTC) - datetime.fromisoformat(event["received_at"]) < timedelta(minutes=1)

    known = SimpleNamespace(public_key=bob.get_public_key().hex(), name="Bob")
    assert hear(me, [known], packet) == []


def test_a_dm_still_on_its_way_is_not_reported(me) -> None:
    """Overheard before its last hop, it may never arrive here."""
    bob = LocalIdentity()
    on_its_way = dm_packet(bob, me, route="direct", path=[0x42])
    assert on_its_way.is_route_direct() and on_its_way.get_path_hash_count() == 1
    assert hear(me, [], on_its_way) == []
    assert len(hear(me, [], dm_packet(bob, me, route="direct"))) == 1


@pytest.mark.parametrize("payload", ["", "{me}", "{me}e3", "{me}e3aabb", "{me}e3aabb" + "00" * 15])
def test_malformed_frames_are_not_held(client, me, payload) -> None:
    payload = payload.format(me=me.get_public_key().hex()[:2])
    data = {"packet_hash": "AB" * 8, "payload_hex": payload}
    deliver(client, {"type": EventType.UNREADABLE_DM, "received_at": HEARD, "data": data})
    assert client.unknown_senders() == [] and client._held_messages.for_sender("e3") == []


def test_a_contact_added_while_disconnected_is_read_after_connecting(client, me) -> None:
    client._settings.auto_add_contacts = False
    bob = LocalIdentity()
    deliver(client, dm(bob, me, "hi", 100), advert(bob, "Bob"))
    open_dm = client._session.open_direct_message
    client._session.open_direct_message = lambda *_: None  # no identity while disconnected
    assert client.add_pending_contact(bob.get_public_key().hex())
    assert client.list_messages() == []

    client._session.open_direct_message = open_dm
    deliver(client, {"type": EventType.SESSION_CONNECTED, "data": {}})
    assert [m.body for m in client.list_messages()] == ["hi"]
    assert client.unknown_senders() == []


def test_pending_senders_with_the_same_first_byte_keep_their_names(client, me) -> None:
    client._settings.auto_add_contacts = False
    bob = LocalIdentity()
    carol = stranger_like(me, same_byte_as=bob)
    deliver(client, dm(bob, me, "hi", 100), dm(carol, me, "hello", 100))
    assert len(client.unknown_senders()) == 1  # all that is known is the byte
    deliver(client, advert(bob, "Bob"), advert(carol, "Carol"))
    assert sorted(s.name for s in client.unknown_senders()) == ["Bob", "Carol"]
    assert client.add_pending_contact(bob.get_public_key().hex())
    assert [s.name for s in client.unknown_senders()] == ["Carol"]


def test_a_notice_goes_with_its_last_held_message(client, me, monkeypatch) -> None:
    monkeypatch.setattr(held_messages, "MAX_HELD", 2)
    first, *others = (LocalIdentity() for _ in range(3))
    for sender in (first, *others):
        deliver(client, dm(sender, me, "hi", 100))
    prefixes = {s.get_public_key().hex()[:2] for s in others}
    assert {s.key_prefix for s in client.unknown_senders()} == prefixes
    assert len(client._unreadable) == 2


def test_a_readable_dm_drops_no_unread_one(client, me, monkeypatch) -> None:
    monkeypatch.setattr(held_messages, "MAX_HELD", 1)
    alice, bob = LocalIdentity(), LocalIdentity()
    deliver(client, dm(alice, me, "unread", 100))
    deliver(client, advert(bob, "Bob"), dm(bob, me, "hi", 100))
    deliver(client, advert(alice, "Alice"))
    assert [m.body for m in client.list_messages()] == ["hi", "unread"]


def test_no_toast_for_a_message_read_in_the_same_batch(client, me) -> None:
    bob = LocalIdentity()
    events = deliver(client, dm(bob, me, "hi", 100), advert(bob, "Bob"))
    toasts = [
        held_message_toast(e["type"], e["data"], client.unknown_senders())
        for e in events
        if e["type"] in (EventType.UNKNOWN_SENDER, EventType.MESSAGES_RECOVERED)
    ]
    assert [t for t in toasts if t] == ["1 earlier message from Bob"]


def test_a_pending_contact_is_named_after_a_restart(me, db_file, monkeypatch) -> None:
    bob = LocalIdentity()
    deliver(start(me, db_file, monkeypatch), dm(bob, me, "hi", 100))
    client = start(me, db_file, monkeypatch)
    client._settings.auto_add_contacts = False
    assert client.unknown_senders() == []
    events = deliver(client, advert(bob, "Bob"))
    assert [s.name for s in client.unknown_senders()] == ["Bob"]
    assert [d["name"] for d in of_type(events, EventType.UNKNOWN_SENDER)] == ["Bob"]


@pytest.mark.parametrize("advert_first", [False, True])
def test_a_contact_to_approve_survives_a_restart(me, db_file, monkeypatch, advert_first) -> None:
    bob = LocalIdentity()
    client = start(me, db_file, monkeypatch)
    client._settings.auto_add_contacts = False
    heard = advert(bob, "Bob")
    heard["data"].update(inbound_path=b"\xa1\xb2", path_len_encoded=2)
    events = [dm(bob, me, "hi", 100), heard]
    deliver(client, *(reversed(events) if advert_first else events))

    client = start(me, db_file, monkeypatch)
    client._settings.auto_add_contacts = False
    key = bob.get_public_key().hex()
    assert client.pending_contacts() == {key: "Bob"}
    assert [s.name for s in client.unknown_senders()] == ["Bob"]
    assert client.add_pending_contact(key)
    (message,) = client.list_messages()
    assert message.body == "hi" and "sender_advert" not in message.packet_data
    assert client.list_peers()[0].last_path == ["a1", "b2"]
    client = start(me, db_file, monkeypatch)
    assert client.pending_contacts() == {} and client.unknown_senders() == []


def test_a_renamed_contact_to_approve_keeps_the_new_name(me, db_file, monkeypatch) -> None:
    bob = LocalIdentity()
    client = start(me, db_file, monkeypatch)
    client._settings.auto_add_contacts = False
    first, second = advert(bob, "Bob"), advert(bob, "Robert")
    second["data"]["advert_timestamp"] = first["data"]["advert_timestamp"] + 60
    deliver(client, dm(bob, me, "hi", 100), first)
    events = deliver(client, second)
    assert not of_type(events, EventType.UNKNOWN_SENDER)
    again = start(me, db_file, monkeypatch)
    assert list(again.pending_contacts().values()) == ["Robert"]


def test_a_dismissed_sender_stays_quiet_when_the_store_is_full(client, me, monkeypatch) -> None:
    monkeypatch.setattr(held_messages, "MAX_HELD", 1)
    bob = LocalIdentity()
    deliver(client, dm(bob, me, "hi", 100))
    client.dismiss_unknown_senders()
    events = deliver(client, dm(bob, me, "again", 200))
    assert client.unknown_senders() == [] and not of_type(events, EventType.UNKNOWN_SENDER)


def test_a_recovered_message_keeps_its_place_after_a_restart(me, db_file, monkeypatch) -> None:
    client = start(me, db_file, monkeypatch)
    bob, carol = LocalIdentity(), LocalIdentity()
    deliver(client, dm(bob, me, "early", 100), advert(carol, "Carol"))
    now = {"contact_pubkey": carol.get_public_key().hex(), "sender_name": "Carol"}
    live = {**now, "message_text": "live", "txt_type": 0, "timestamp": 200}
    deliver(client, {"type": EventType.MESH_MESSAGE_NEW, "data": live}, advert(bob, "Bob"))
    shown = [m.body for m in client.list_messages()]
    assert shown == ["live", "early"]
    assert [m.body for m in start(me, db_file, monkeypatch).list_messages()] == shown


def test_a_dm_processed_after_the_disconnect_is_held(client, me, monkeypatch) -> None:
    """The last events are handled when the session, and our identity, are gone."""
    bob = LocalIdentity()
    session = client._session
    with monkeypatch.context() as gone:
        gone.setattr(session, "get_public_key", lambda: None)
        gone.setattr(session, "open_direct_message", lambda *_: None)
        deliver(client, dm(bob, me, "hi", 100))
    deliver(client, advert(bob, "Bob"))
    assert [m.body for m in client.list_messages()] == ["hi"]


def test_dms_between_others_are_ignored(me) -> None:
    other = LocalIdentity()
    while other.get_public_key()[0] == me.get_public_key()[0]:
        other = LocalIdentity()
    assert hear(me, [], dm_packet(LocalIdentity(), other)) == []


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
        added, dropped = store.hold(f"{i:016X}", "e3", HEARD, {"payload_hex": f"{i:02x}"})
        assert added and dropped == ([f"{i - MAX_HELD:016X}"] if i >= MAX_HELD else [])
    assert store.hold(f"{MAX_HELD:016X}", "e3", HEARD, {}) == (False, [])  # already held
    held = store.for_sender("e3")
    assert len(held) == MAX_HELD and held[0].packet_hash == f"{5:016X}"


def test_a_message_read_late_is_kept_in_a_full_thread(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(state_store, "MAX_MESSAGES", 2)
    store = MessageStore(open_db(str(tmp_path / "test.db")))
    heard = datetime.fromisoformat(HEARD)
    for name, age in (("a", 0), ("b", 0), ("late", 5)):
        store.append(Message(name, "Bob", name, created_at=heard - timedelta(days=age)))
    assert [m.message_id for m in store.get_all()] == ["b", "late"]


def test_migration_from_v12(tmp_path) -> None:
    path = str(tmp_path / "test.db")
    conn = open_db(path)
    conn.execute("DROP TABLE held_messages")
    conn.execute("ALTER TABLE messages DROP COLUMN recovered")
    v12_insert = (
        "INSERT INTO messages (message_id, sender_id, body, channel_id, created_at, is_outgoing) "
        f"VALUES (?, 'Bob', 'hi', 'public', '{HEARD}', 0)"
    )
    conn.execute(v12_insert, ("old",))
    conn.execute("UPDATE schema_version SET version = 12")
    conn.commit()
    conn.close()

    conn = open_db(path)
    assert HeldMessageStore(conn).hold("AB", "e3", HEARD, {}) == (True, [])
    conn.execute(v12_insert, ("after a downgrade",))
    assert [m.recovered for m in MessageStore(conn).get_all()] == [False, False]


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

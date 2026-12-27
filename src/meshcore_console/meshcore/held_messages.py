"""Direct messages from nodes whose advert we have not heard yet.

A DM names its sender by the first byte of their key only, and opening it needs
the whole key, which adverts carry.  openhop_core drops a DM that no contact's
key opens; it is kept here, still encrypted, until the sender's advert arrives.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from openhop_core.protocol import LocalIdentity

# Anyone can send us packets nobody can open, so the table stays small.
MAX_HELD = 200


@dataclass(slots=True, frozen=True)
class HeldMessage:
    packet_hash: str
    received_at: str
    data: dict


class HeldMessageStore:
    """Undecrypted DM packets backed by SQLite, oldest dropped first."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def hold(
        self, packet_hash: str, sender_prefix: str, received_at: str, data: dict
    ) -> tuple[bool, list[str]]:
        """Keep a packet: whether it is new, and the hashes of those dropped for it."""
        added = self._conn.execute(
            "INSERT OR IGNORE INTO held_messages (packet_hash, sender_prefix, received_at, data) "
            "VALUES (?, ?, ?, ?)",
            (packet_hash, sender_prefix, received_at, json.dumps(data, default=str)),
        ).rowcount
        dropped = self._conn.execute(
            "SELECT packet_hash FROM held_messages ORDER BY id DESC LIMIT -1 OFFSET ?", (MAX_HELD,)
        ).fetchall()
        self.remove([row[0] for row in dropped])
        return added > 0, [row[0] for row in dropped]

    def sender_prefixes(self) -> set[str]:
        return {
            row[0] for row in self._conn.execute("SELECT DISTINCT sender_prefix FROM held_messages")
        }

    def for_sender(self, sender_prefix: str) -> list[HeldMessage]:
        """Packets whose sender's key starts with this byte (hex), oldest first."""
        rows = self._conn.execute(
            "SELECT packet_hash, received_at, data FROM held_messages "
            "WHERE sender_prefix = ? ORDER BY id",
            (sender_prefix,),
        ).fetchall()
        held = [HeldMessage(row[0], row[1], json.loads(row[2])) for row in rows]
        for message in held:
            message.data.pop("sender_advert", None)
        return held

    def name_sender(self, packet_hash: str, advert: dict) -> None:
        """Keep the advert of a contact waiting to be added whose key opens this."""
        self._conn.execute(
            "UPDATE held_messages SET data = json_set(data, '$.sender_advert', json(?)) "
            "WHERE packet_hash = ?",
            (json.dumps(advert, default=str), packet_hash),
        )
        self._conn.commit()

    def sender_adverts(self) -> dict[str, dict]:
        """The adverts kept by name_sender(), by packet hash."""
        rows = self._conn.execute(
            "SELECT packet_hash, json_extract(data, '$.sender_advert') FROM held_messages "
            "WHERE json_extract(data, '$.sender_advert') IS NOT NULL ORDER BY id"
        ).fetchall()
        return {row[0]: json.loads(row[1]) for row in rows}

    def remove(self, packet_hashes: list[str]) -> None:
        self._conn.executemany(
            "DELETE FROM held_messages WHERE packet_hash = ?", [(h,) for h in packet_hashes]
        )
        self._conn.commit()


def is_dm_payload(payload_hex: str) -> bool:
    """Dest hash, source hash, 2-byte MAC and at least one whole AES block."""
    size = len(payload_hex) // 2 - 4
    return size >= 16 and size % 16 == 0


def open_direct_message(identity: LocalIdentity, payload_hex: str, public_key: str) -> dict | None:
    """Decrypt a TXT_MSG payload with a possible sender's key; None if it isn't theirs.

    Returns the fields of openhop_core's new-message event that depend on the
    text.  Layout: dest hash, source hash, MAC + ciphertext; inside, a 4-byte
    timestamp, flags (type in the upper 6 bits), then the text up to a NUL.
    """
    from nacl.exceptions import CryptoError
    from openhop_core.protocol import CryptoUtils, Identity
    from openhop_core.protocol.constants import TXT_TYPE_SIGNED_PLAIN

    try:
        payload, key = bytes.fromhex(payload_hex), bytes.fromhex(public_key)
        if len(key) != 32:
            return None
        secret = Identity(key).calc_shared_secret(identity.get_private_key())
        plain = CryptoUtils.mac_then_decrypt(secret[:16], secret, payload[2:])
    except (ValueError, CryptoError):  # not this sender's, or not a usable key
        return None
    if len(plain) < 5:
        return None
    txt_type, body, author = plain[4] >> 2, plain[5:], b""
    if txt_type == TXT_TYPE_SIGNED_PLAIN:
        author, body = body[:4], body[4:]
    return {
        "timestamp": int.from_bytes(plain[:4], "little"),
        "txt_type": txt_type,
        "sender_prefix": author.hex(),
        "text": body.split(b"\0", 1)[0].decode("utf-8", "replace"),
    }

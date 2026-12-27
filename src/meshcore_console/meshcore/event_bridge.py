from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from meshcore_console.core.enums import EventType, PayloadType
from meshcore_console.core.types import (
    EmitCallback,
    EventServiceProtocol,
    EventSubscriberProtocol,
    LoggerCallback,
    MeshNodeProtocol,
)


def attach_event_service_subscriber(
    *,
    event_service: EventServiceProtocol,
    event_subscriber_base: type[EventSubscriberProtocol],
    emit: EmitCallback,
    logger: LoggerCallback,
) -> EventSubscriberProtocol:
    class QueueSubscriber(event_subscriber_base):  # type: ignore[misc,valid-type]
        async def handle_event(self, event_type: str, data: dict[str, Any]) -> None:
            emit({"type": event_type, "data": data})

    subscriber = QueueSubscriber()
    event_service.subscribe_all(subscriber)
    logger("registered EventService global subscriber")
    return subscriber


def attach_dispatcher_callbacks(
    *,
    node: MeshNodeProtocol,
    emit: EmitCallback,
    logger: LoggerCallback,
) -> None:
    from .packet_codec import packet_to_dict

    dispatcher = node.dispatcher

    async def on_packet(packet: Any, raw_data: bytes) -> None:
        data = packet_to_dict(packet)
        data["wire_hex"] = raw_data.hex()
        logger(
            "packet rx "
            f"type={data.get('payload_type_name')}({data.get('payload_type')}) "
            f"rssi={data.get('rssi')} snr={data.get('snr')} "
            f"sender={data.get('sender_name') or data.get('sender_id') or '?'}"
        )
        emit({"type": "packet", "data": data})

    async def on_raw_packet(
        packet: Any, raw_data: bytes, analysis: dict[str, Any] | None = None
    ) -> None:
        data = packet_to_dict(packet)
        raw_hex = raw_data.hex()
        logger(
            "raw packet rx "
            f"type={data.get('payload_type_name')}({data.get('payload_type')}) "
            f"bytes={len(raw_data)} raw={raw_hex[:64]}..."
        )
        emit(
            {
                "type": "raw_packet",
                "data": {
                    **data,
                    "raw_hex": raw_hex,
                    "raw_hex_preview": raw_hex[:64],
                    "analysis": analysis or {},
                },
            }
        )

    async def on_handled_packet(packet: Any) -> None:
        """A DM to us (to our first key byte) that no contact's key opened.  openhop_core calls this after its
        routing and duplicate checks and after its handler, which marks the
        packets it could decrypt."""
        in_transit = packet.is_route_direct() and packet.get_path_hash_count() > 0
        if in_transit or packet.is_marked_do_not_retransmit():
            return
        data = packet_to_dict(packet)
        if data.get("payload_type_name") != PayloadType.TXT_MSG:
            return
        if packet.get_payload()[:1] != node.identity.get_public_key()[:1]:
            return
        data["wire_hex"] = packet.write_to().hex()
        received_at = datetime.now(UTC).isoformat()
        emit({"type": EventType.UNREADABLE_DM, "received_at": received_at, "data": data})

    dispatcher.set_packet_received_callback(on_handled_packet)

    # The analyzer wants every copy heard, so "packet" events come from the raw
    # callback, which runs before the duplicate check.

    async def _on_raw_packet_combined(
        packet: Any, raw_data: bytes, analysis: dict[str, Any] | None = None
    ) -> None:
        await on_packet(packet, raw_data)
        await on_raw_packet(packet, raw_data, analysis)

    dispatcher.set_raw_packet_callback(_on_raw_packet_combined)
    logger("registered dispatcher raw packet callback")

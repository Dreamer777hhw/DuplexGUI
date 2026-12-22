from __future__ import annotations
from typing import Any

class CanonicalEventTransport:
    transport_id = "canonical_text_v1"
    def deliver(self, event: dict[str, Any]) -> dict[str, Any]:
        payload = event.get("payload", {})
        modality = "environment" if event.get("modality") == "environment" else "text"
        return {"event_id": event.get("event_id"), "modality": modality,
                "text": payload.get("reference_transcript", payload.get("text", "")),
                "ambient_observation": payload.get("ambient_observation")}

class AudioFileTransport:
    transport_id = "frozen_audio_file_v1"
    def deliver(self, event: dict[str, Any]) -> dict[str, Any]:
        path = event.get("payload", {}).get("audio_path")
        if not path:
            raise ValueError(f"event {event.get('event_id')} has no audio_path")
        return {"event_id": event.get("event_id"), "modality": "audio", "audio_path": path,
                "language": event.get("payload", {}).get("language")}

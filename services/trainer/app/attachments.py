import base64
from typing import Dict, List, Optional

from ..evaluator import EVALUATOR_HISTORY_WINDOW


class AttachmentsMixin:
    """Images and PDFs attached to chat messages: storing them, and windowing them for the model."""

    # Shared by _record_tutor_message/_record_concept_chat_message: one row per attachment, in
    # send order. message_id is globally unique (new_id(), unscoped by table), so this one table
    # serves both parents without a discriminator column.
    def _insert_message_attachments(self, conn, message_id: str, attachments: List[Dict]) -> None:
        for position, attachment in enumerate(attachments):
            conn.execute(
                "INSERT INTO message_attachments (message_id, position, path, media_type, filename) VALUES (?, ?, ?, ?, ?)",
                (message_id, position, attachment["path"], attachment["media_type"], attachment.get("filename")),
            )

    # Lightweight attachment refs (path/media_type/filename) for a message, in send order -- what
    # the API response and the frontend need. Does not read the asset bytes themselves.
    def _attachments_for_message_id(self, message_id: str) -> List[Dict]:
        rows = self.store.all(
            "SELECT path, media_type, filename FROM message_attachments WHERE message_id = ? ORDER BY position",
            (message_id,),
        )
        return [dict(row) for row in rows]

    # Writes uploaded images/PDFs to the content-addressed asset store, if any were sent.
    def _store_attachments(self, attachments: Optional[List[Dict]]) -> List[Dict]:
        stored = []
        for attachment in attachments or []:
            data = base64.b64decode(attachment["data_base64"])
            asset = self.git_writer.write_asset(data, attachment["media_type"])
            stored.append({**asset, "filename": attachment.get("filename")})
        return stored

    # Resolves attachment bytes for the same trailing window of messages the tutor will actually
    # resend as text (TUTOR_HISTORY_WINDOW/CONCEPT_CHAT_HISTORY_WINDOW) -- older attachments age out
    # of real model visibility exactly like older text does, bounding re-sent byte volume. Items
    # from any message other than current_message_id are tagged "historical" so the gateway can
    # label them for the model (they're not necessarily about the literal latest message).
    def _windowed_attachment_payloads(self, messages: List[Dict], current_message_id: str, window: int) -> List[Dict]:
        attachments = []
        for message in messages[-window:]:
            is_current = message["message_id"] == current_message_id
            for payload in self._attachment_payloads_for_message_id(message["message_id"]):
                attachments.append(payload if is_current else {**payload, "historical": True})
        return attachments

    # Every file sent in the messages the evaluator reads (the last EVALUATOR_HISTORY_WINDOW) --
    # handed over as reference material so a graded answer that leaned on an attached image/PDF
    # isn't judged blind to it. A file sent more than once (same content, same asset path) goes once.
    def _evaluator_attachments(self, tutor_messages: List[Dict]) -> List[Dict]:
        attachments = []
        seen = set()
        for message in tutor_messages[-EVALUATOR_HISTORY_WINDOW:]:
            for attachment in self._attachments_for_message_id(message["message_id"]):
                if attachment["path"] in seen:
                    continue
                seen.add(attachment["path"])
                attachments.append(
                    {
                        "media_type": attachment["media_type"],
                        "data_base64": base64.b64encode(self.git_writer.read_asset(attachment["path"])).decode("ascii"),
                        "filename": attachment.get("filename"),
                    }
                )
        return attachments

    # Reconstructs {media_type, data_base64, filename} payloads for the gateway from a message's
    # persisted attachment refs, so a background job thread (which only has the message's DB row,
    # not the original request) can still hand the bytes to the model.
    def _attachment_payloads_for_message_id(self, message_id: str) -> List[Dict]:
        payloads = []
        for attachment in self._attachments_for_message_id(message_id):
            data = self.git_writer.read_asset(attachment["path"])
            payloads.append(
                {
                    "media_type": attachment["media_type"],
                    "data_base64": base64.b64encode(data).decode("ascii"),
                    "filename": attachment.get("filename"),
                }
            )
        return payloads

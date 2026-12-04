import functools
import logging
import mimetypes
import os
from typing import Optional, Protocol, Tuple

import requests

log = logging.getLogger("wa_client")


class WhatsAppError(Exception):
    """Kegagalan kirim/terima WhatsApp. Pesannya tidak pernah memuat URL atau token."""


def normalize_phone(chat_id: str) -> str:
    """'6281234567890@c.us' -> '6281234567890'"""
    return chat_id.split("@")[0] if chat_id else ""


def to_chat_id(phone: str) -> str:
    return phone if phone.endswith("@c.us") else f"{phone}@c.us"


class WhatsAppClient(Protocol):
    # Mengembalikan id pesan dari provider (kalau ada) supaya status pengiriman bisa dilacak.
    def send_text(self, to: str, text: str) -> Optional[str]: ...
    def send_file(self, to: str, path: str, caption: str = "") -> Optional[str]: ...


class ConsoleClient:
    """Mencetak ke terminal dan mencatat semua yang dikirim (dipakai test dan /webhook/simulate)."""

    def __init__(self, max_records: Optional[int] = None):
        self.sent = []
        self.max_records = max_records  # client yang dipakai bersama (get_client) harus dibatasi
        self._counter = 0

    def _record(self, item: dict) -> str:
        self._counter += 1
        item["id"] = f"console-{self._counter}"
        self.sent.append(item)
        if self.max_records and len(self.sent) > self.max_records:
            del self.sent[:-self.max_records]
        return item["id"]

    def send_text(self, to: str, text: str) -> Optional[str]:
        print(f"[WA -> {to}] {text}")
        return self._record({"type": "text", "to": to, "text": text})

    def send_file(self, to: str, path: str, caption: str = "") -> Optional[str]:
        print(f"[WA -> {to}] FILE {path} | {caption}")
        return self._record({"type": "file", "to": to, "path": path, "caption": caption})


class GreenApiClient:
    def __init__(self, base_url=None, instance_id=None, token=None):
        self.base_url = (base_url or os.getenv("GREEN_API_URL", "")).rstrip("/")
        self.instance_id = instance_id or os.getenv("GREEN_API_ID")
        self.token = token or os.getenv("GREEN_API_TOKEN")
        self.session = requests.Session()

    def _url(self, method: str, *extra: str) -> str:
        base = f"{self.base_url}/waInstance{self.instance_id}/{method}/{self.token}"
        return "/".join([base, *extra])

    def _request(self, http_method: str, url: str, **kwargs):
        # URL Green API memuat token. Exception bawaan requests menyertakan URL itu,
        # lalu ikut tersimpan di log, audit, dan respons API. Karena itu dibungkus.
        try:
            r = self.session.request(http_method, url, **kwargs)
        except requests.RequestException as e:
            raise WhatsAppError(f"koneksi ke Green API gagal ({type(e).__name__})") from None
        if not r.ok:
            body = (r.text or "")[:200]
            if self.token:
                body = body.replace(self.token, "***")
            raise WhatsAppError(f"Green API HTTP {r.status_code}: {body}")
        return r

    @staticmethod
    def _message_id(r) -> Optional[str]:
        try:
            data = r.json()
        except ValueError:
            return None
        return data.get("idMessage") if isinstance(data, dict) else None

    def send_text(self, to: str, text: str) -> Optional[str]:
        r = self._request("POST", self._url("sendMessage"),
                          json={"chatId": to_chat_id(to), "message": text}, timeout=30)
        return self._message_id(r)

    def send_file(self, to: str, path: str, caption: str = "") -> Optional[str]:
        mime = mimetypes.guess_type(path)[0] or "application/octet-stream"
        with open(path, "rb") as f:
            r = self._request("POST", self._url("sendFileByUpload"),
                              data={"chatId": to_chat_id(to), "caption": caption},
                              files={"file": (os.path.basename(path), f, mime)}, timeout=120)
        return self._message_id(r)

    def receive_notification(self, timeout: int = 20) -> Optional[dict]:
        r = self._request("GET", self._url("receiveNotification"),
                          params={"receiveTimeout": timeout}, timeout=timeout + 10)
        return r.json()

    def delete_notification(self, receipt_id) -> None:
        try:
            self._request("DELETE", self._url("deleteNotification", str(receipt_id)), timeout=15)
        except WhatsAppError as e:
            log.warning("deleteNotification gagal: %s", e)


@functools.lru_cache(maxsize=1)
def get_client() -> WhatsAppClient:
    provider = os.getenv("WA_PROVIDER", "console").lower()
    if provider == "greenapi":
        return GreenApiClient()
    return ConsoleClient(max_records=200)


def parse_incoming(body: dict) -> Optional[Tuple[str, str]]:
    if not body or body.get("typeWebhook") != "incomingMessageReceived":
        return None
    sender_data = body.get("senderData", {})
    if str(sender_data.get("chatId", "")).endswith("@g.us"):
        return None
    sender = sender_data.get("sender", "")
    md = body.get("messageData", {})
    kind = md.get("typeMessage")
    if kind == "textMessage":
        text = md.get("textMessageData", {}).get("textMessage")
    elif kind == "extendedTextMessage":
        text = md.get("extendedTextMessageData", {}).get("text")
    else:
        return None
    if not sender or not text:
        return None
    return sender, text

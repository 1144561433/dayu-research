"""Task-neutral, receipt-backed notifications. No authorization is implied."""
from .core import NotificationError, read_receipt, send_once
from .imessage import IMessageTransport
from .transport import Transport, TransportResult

__all__ = ["NotificationError", "read_receipt", "send_once", "IMessageTransport",
           "Transport", "TransportResult"]

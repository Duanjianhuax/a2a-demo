"""A2A JSON-RPC error codes (v1.0.1 §error codes).

The A2A-specific codes live in the JSON-RPC implementation-defined server range
(-32000 .. -32099). We use exactly the specification's numbers so an official
client maps them back to the right error type. Do not invent -32000-style codes
to masquerade as protocol errors (see README, hard constraints).
"""

from __future__ import annotations


class A2AError(Exception):
    """Base A2A JSON-RPC error carrying an official code + HTTP status."""

    code: int = -32603
    http_status: int = 500
    kind: str = "InternalError"

    def __init__(self, message: str, data: dict | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.data = data

    def to_error_object(self) -> dict:
        err: dict = {"code": self.code, "message": self.message}
        # A2A carries structured detail under google.rpc ErrorInfo @type so the
        # official SDK can lift it into the typed exception's `data`.
        if self.data:
            err["data"] = [
                {
                    "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                    "reason": self.kind,
                    "metadata": self.data,
                }
            ]
        return err


class TaskNotFoundError(A2AError):
    code = -32001
    http_status = 404
    kind = "TaskNotFoundError"


class TaskNotCancelableError(A2AError):
    code = -32002
    http_status = 400
    kind = "TaskNotCancelableError"


class PushNotificationNotSupportedError(A2AError):
    code = -32003
    http_status = 400
    kind = "PushNotificationNotSupportedError"


class UnsupportedOperationError(A2AError):
    code = -32004
    http_status = 400
    kind = "UnsupportedOperationError"


class ContentTypeNotSupportedError(A2AError):
    code = -32005
    http_status = 400
    kind = "ContentTypeNotSupportedError"


class InvalidAgentResponseError(A2AError):
    code = -32006
    http_status = 500
    kind = "InvalidAgentResponseError"


class ExtendedAgentCardNotConfiguredError(A2AError):
    code = -32007
    http_status = 400
    kind = "ExtendedAgentCardNotConfiguredError"


class ExtensionSupportRequiredError(A2AError):
    code = -32008
    http_status = 400
    kind = "ExtensionSupportRequiredError"


class VersionNotSupportedError(A2AError):
    code = -32009
    http_status = 400
    kind = "VersionNotSupportedError"


class JSONParseError(A2AError):
    code = -32700
    http_status = 400
    kind = "JSONParseError"


class InvalidRequestError(A2AError):
    code = -32600
    http_status = 400
    kind = "InvalidRequestError"


class MethodNotFoundError(A2AError):
    code = -32601
    http_status = 404
    kind = "MethodNotFoundError"


class InvalidParamsError(A2AError):
    code = -32602
    http_status = 400
    kind = "InvalidParamsError"


class InternalError(A2AError):
    code = -32603
    http_status = 500
    kind = "InternalError"

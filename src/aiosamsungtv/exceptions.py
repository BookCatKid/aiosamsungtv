"""Exceptions raised by :mod:`aiosamsungtv`."""

from __future__ import annotations

from enum import IntEnum, StrEnum


class SamsungTVError(Exception):
    """Base class for every error raised by this library.

    ``ambiguous`` is true when a control request may have been delivered even
    though the client did not receive a confirmation.
    """

    def __init__(self, *args: object, ambiguous: bool = False) -> None:
        super().__init__(*args)
        self.ambiguous = ambiguous


class TVConnectionError(SamsungTVError):
    """The TV could not be reached, or an open connection was lost."""


class AuthenticationError(SamsungTVError):
    """The TV rejected or timed out a pairing request."""

    def __init__(
        self,
        *args: object,
        method: str | None = None,
        code: int | None = None,
        data: str | None = None,
        ambiguous: bool = False,
    ) -> None:
        super().__init__(*args, ambiguous=ambiguous)
        self.method = method
        self.code = code
        self.data = data


class ProtocolError(SamsungTVError):
    """The TV answered with something the client did not understand."""


class UnsupportedFeatureError(SamsungTVError):
    """The TV or firmware does not support the requested feature."""


class IpControlErrorKind(StrEnum):
    """How a JSON-RPC error should be handled by callers."""

    MODE_LOCKED = "mode_locked"
    UNSUPPORTED = "unsupported"
    UNAVAILABLE = "unavailable"
    PROTOCOL = "protocol"
    UNKNOWN = "unknown"


def ip_error_kind(code: int | None) -> IpControlErrorKind:
    if code in (-32000, -32002, -32003):
        return IpControlErrorKind.MODE_LOCKED
    if code == -32001:
        return IpControlErrorKind.UNSUPPORTED
    if code == -32601:
        return IpControlErrorKind.UNAVAILABLE
    if code in (-32004, -32600, -32602, -32603, -32700):
        return IpControlErrorKind.PROTOCOL
    return IpControlErrorKind.UNKNOWN


class IpControlError(SamsungTVError):
    """A JSON-RPC call on the IP Control interface failed."""

    def __init__(
        self,
        method: str,
        code: int | None,
        message: str,
        *,
        data: str | None = None,
        ambiguous: bool = False,
    ) -> None:
        self.method = method
        self.code = code
        self.message = message
        self.data = data
        detail = f"{message} ({data})" if data and data != message else message
        super().__init__(f"{method} failed: [{code}] {detail}", ambiguous=ambiguous)

    @property
    def kind(self) -> IpControlErrorKind:
        return ip_error_kind(self.code)


class MobileBFFError(SamsungTVError):
    """A MobileBFF request returned an error or an unexpected response."""


class UpnpError(SamsungTVError):
    """A UPnP/DMR action or subscription failed."""


class ArtErrorCode(IntEnum):
    """Art app inner error codes."""

    NO_ERROR = 0
    SYSTEM_FAIL = -1
    NO_PERMISSION = -2
    NO_MEMORY = -3
    FILE_NOT_FOUND = -4
    DB_ERROR = -5
    REQUEST_PARSE_FAIL = -6
    INVALID_PARAMETER = -7
    SSO_REQUIRED = -8
    NOT_SUPPORTED_API = -9
    TEMPORARILY_UNAVAILABLE = -10
    INSUFFICIENT_SPACE = -11
    CHECKOUT_IN_PROGRESS = -12
    PREVIEW_NOT_STARTED = -13
    INSUFFICIENT_SYSTEM_SPACE = -14


class ArtError(SamsungTVError):
    """Art app ``error`` response."""

    def __init__(
        self,
        code: int,
        *,
        request_id: str | None = None,
        request_data: str | None = None,
    ) -> None:
        try:
            name = ArtErrorCode(code).name
        except ValueError:
            name = "UNKNOWN"
        self.code = code
        self.name = name
        self.request_id = request_id
        self.request_data = request_data
        super().__init__(f"Art request failed: [{code}] {name}")


class DialError(SamsungTVError):
    """A DIAL request failed or returned an unexpected response."""

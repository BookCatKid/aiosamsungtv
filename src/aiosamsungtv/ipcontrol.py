"""Samsung IP Control: HTTPS JSON-RPC on port 1516.

One JSON-RPC method per request. Pairing uses ``createAccessToken`` which
shows an approval prompt on the TV. Subsequent calls carry the token as
``params.AccessToken``.

The command registry contains all command-map entries from the IP Control
library, their property types, helper classes and known parameter keys. Most
commands act as getters without extra params and as setters when their key is
supplied.
"""

from __future__ import annotations

import contextlib
import itertools
import json
import logging
import ssl
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from importlib import resources
from typing import Any

import aiohttp

from .capabilities import RefusalCache
from .exceptions import AuthenticationError, IpControlError, ProtocolError, TVConnectionError
from .models import ChannelInfo, DeviceInformation, ExternalSpeaker, TvStateInfo, VideoStateInfo

LOGGER = logging.getLogger(__name__)

_TOKEN_KEY = "AccessToken"
_UNSET = object()

#: Friendly ``remoteKeyControl`` names mapped to TV key codes.
#: Extracted from ``InputControlHelper::_generateKeyMap`` (37 entries).
REMOTE_KEYS: Mapping[str, str] = {
    "power": "KEY_POWER",
    "cursorUp": "KEY_UP",
    "cursorDn": "KEY_DOWN",
    "cursorLeft": "KEY_LEFT",
    "cursorRight": "KEY_RIGHT",
    "menu": "KEY_MENU",
    "firstScreen": "KEY_HOME",
    "enter": "KEY_OK",
    "fastforward": "KEY_FF",
    "rewind": "KEY_REWIND",
    "play": "KEY_PLAY",
    "stop": "KEY_STOP",
    "pause": "KEY_PAUSE",
    "return": "KEY_RETURN",
    "exit": "KEY_EXIT",
    "number1": "KEY_1",
    "number2": "KEY_2",
    "number3": "KEY_3",
    "number4": "KEY_4",
    "number5": "KEY_5",
    "number6": "KEY_6",
    "number7": "KEY_7",
    "number8": "KEY_8",
    "number9": "KEY_9",
    "number0": "KEY_0",
    "caption": "KEY_CAPTION",
    "dash": "KEY_MINUS",
    "red": "KEY_RED",
    "green": "KEY_GREEN",
    "yellow": "KEY_YELLOW",
    "blue": "KEY_BLUE",
    "ambient": "KEY_AMBIENT",
    "channelUp": "KEY_CHUP",
    "channelDn": "KEY_CHDOWN",
    "volumeUp": "KEY_VOLUP",
    "volumeDn": "KEY_VOLDOWN",
    "multiview": "KEY_MULTI_VIEW",
}


@dataclass(frozen=True, slots=True)
class IpCommand:
    """One IP Control command-map entry from the TV binary."""

    name: str
    property_type: int | None
    group: str
    helper: str = ""
    keys: tuple[str, ...] = ()
    value_type: str = "unknown"
    choices: tuple[str, ...] = ()
    range: tuple[int, int] | None = None
    required: bool = False
    read_only: bool = False
    action: bool = False
    notes: str = ""
    unconfirmed: bool = False

    @property
    def key(self) -> str | None:
        """The single parameter/result key, when the command has exactly one."""

        return self.keys[0] if len(self.keys) == 1 else None


def _load_commands() -> dict[str, IpCommand]:
    raw = resources.files(__package__).joinpath("data/ip_commands.json").read_text(encoding="utf-8")
    data = json.loads(raw)
    commands: dict[str, IpCommand] = {}
    for entry in data["commands"]:
        value_range = entry.get("range")
        name = entry["name"]
        if name in commands:
            raise ValueError(f"Duplicate IP Control command {name}")
        commands[name] = IpCommand(
            name=name,
            unconfirmed=entry.get("unconfirmed", False),
            property_type=None if entry.get("property_type") is None else int(entry["property_type"]),
            group=str(entry["group"]),
            helper=str(entry.get("helper") or ""),
            keys=tuple(str(key) for key in entry.get("keys", [])),
            value_type=str(entry.get("value_type") or "unknown"),
            choices=tuple(str(choice) for choice in entry.get("choices", [])),
            range=(int(value_range[0]), int(value_range[1])) if value_range else None,
            required=bool(entry.get("required", False)),
            read_only=bool(entry.get("read_only", False)),
            action=bool(entry.get("action", False)),
            notes=str(entry.get("notes") or ""),
        )
    return commands


#: Q80T ``MDEFHandler::_generate*CommandMap`` commands plus documented
#: newer/AV/HTV methods (``property_type`` is ``None`` when not assigned by the
#: Q80T enum).
IP_COMMANDS: Mapping[str, IpCommand] = _load_commands()


def ip_command(name: str) -> IpCommand:
    """Return the :class:`IpCommand` for ``name`` or raise ``ValueError``."""

    try:
        return IP_COMMANDS[name]
    except KeyError as exc:
        raise ValueError(f"unknown IP Control command {name!r}") from exc


def _ssl_context() -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    # The TV's IP Control endpoint negotiates a 1024-bit DH key. OpenSSL 3 at
    # the default security level rejects it with DH_KEY_TOO_SMALL.
    context.set_ciphers("DEFAULT:@SECLEVEL=1")
    return context


_SSL_CONTEXT = _ssl_context()


class IpControl:
    """HTTPS JSON-RPC client for Samsung's IP Control service."""

    def __init__(
        self,
        host: str,
        *,
        token: str | None = None,
        port: int = 1516,
        alternate_ports: Iterable[int] | None = None,
        on_port: Callable[[int], None] | None = None,
        timeout: float = 10.0,
        on_token: Callable[[str], None] | None = None,
        refusal_cache: RefusalCache | None = None,
    ) -> None:
        self.host = host
        self.port = port
        if alternate_ports is None:
            alternate_ports = (1515,) if port == 1516 else ()
        self.ports = tuple(dict.fromkeys((port, *alternate_ports)))
        self.on_port = on_port
        self.timeout = timeout
        self.token = token
        self.on_token = on_token
        self.refusal_cache = refusal_cache
        self._session: aiohttp.ClientSession | None = None
        self._ids = itertools.count(1)

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    async def __aenter__(self) -> IpControl:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    async def request(self, method: str, *, timeout: float | None = None, **params: Any) -> Any:
        """Call one JSON-RPC method and return its ``result``.

        Raises :class:`IpControlError` for JSON-RPC errors and
        :class:`TVConnectionError` when the TV cannot be reached.
        """

        body: dict[str, Any] = {"jsonrpc": "2.0", "id": next(self._ids), "method": method}
        call_params = dict(params)
        token_sent = bool(self.token) and method != "createAccessToken"
        if self.refusal_cache is not None and method != "createAccessToken":
            cached = self.refusal_cache.lookup(method, params)
            if cached is not None:
                raise cached
        if token_sent:
            call_params = {_TOKEN_KEY: self.token, **call_params}
        if call_params:
            body["params"] = call_params
        request_timeout = self.timeout if timeout is None else timeout
        ports = (self.port, *(port for port in self.ports if port != self.port))
        status = 0
        text = ""
        last_error: Exception | None = None
        ambiguous = False
        for port in ports:
            url = f"https://{self.host}:{port}/"
            try:
                async with self._get_session().post(
                    url,
                    json=body,
                    headers={"Accept": "application/json"},
                    ssl=_SSL_CONTEXT,
                    timeout=aiohttp.ClientTimeout(total=request_timeout),
                ) as response:
                    status = response.status
                    text = await response.text()
            except (aiohttp.ClientError, TimeoutError, OSError) as exc:
                last_error = exc
                if not isinstance(exc, aiohttp.ClientConnectorError):
                    ambiguous = True
                    # No reply does not imply the TV missed a write or pairing request.
                    if params or method == "createAccessToken":
                        raise TVConnectionError(
                            f"IP Control {method} lost its reply", ambiguous=True
                        ) from exc
                continue
            if port != self.port:
                self.port = port
                if self.on_port is not None:
                    self.on_port(port)
            break
        else:
            raise TVConnectionError(
                f"IP Control request {method} failed: {last_error!r}", ambiguous=ambiguous
            ) from last_error
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise IpControlError(method, None, f"HTTP {status}: {text[:160]}", ambiguous=True) from exc
        if not isinstance(data, dict):
            raise ProtocolError(f"IP Control {method} returned {type(data).__name__}", ambiguous=True)
        error = data.get("error")
        if error is not None or ("code" in data and "result" not in data) or status != 200:
            if isinstance(error, dict):
                code = error.get("code")
                message = str(error.get("message") or error)
                raw_data = error.get("data")
            else:
                code = data.get("code")
                message = str(data.get("message") or f"HTTP {status}")
                raw_data = data.get("data")
            reason = None if raw_data is None else str(raw_data)
            if code in (-32010, -32011) or (code == -32700 and token_sent):
                raise AuthenticationError(
                    f"IP Control {method} failed: [{code}] {message}; call pair_ip_control() to pair again",
                    method=method,
                    code=code if isinstance(code, int) else None,
                    data=reason,
                )
            error = IpControlError(method, code, message, data=reason)
            if self.refusal_cache is not None:
                self.refusal_cache.record(method, params, error)
            raise error
        if "id" in data and str(data["id"]) != str(body["id"]):
            raise ProtocolError(f"IP Control {method} returned a different request ID", ambiguous=True)
        if "result" not in data:
            raise ProtocolError(f"IP Control {method} omitted result", ambiguous=True)
        if self.refusal_cache is not None:
            if params or method == "createAccessToken":
                # A successful setting change can unlock dependent controls.
                self.refusal_cache.clear()
            else:
                self.refusal_cache.clear(method, params)
        return data["result"]

    async def call(self, command: str, *, timeout: float | None = None, **params: Any) -> Any:
        """Call a known command from :data:`IP_COMMANDS`.

        This is the schema-checked counterpart to :meth:`request`. Param keys
        are not rejected here because some helper schemas are only partly
        known; use the typed setters below for validated keys and values.
        """

        spec = ip_command(command)
        if params and spec.read_only:
            raise ValueError(f"{command} is read-only")
        if spec.required or (
            params and command in {"directChannelControl", "externalSpeakerControl", "USBSourceControl"}
        ):
            missing = [key for key in spec.keys if key not in params]
            if missing:
                raise ValueError(f"{command} requires parameters: {', '.join(missing)}")
        return await self.request(command, timeout=timeout, **params)

    async def pair(self, *, timeout: float = 45.0) -> str:
        """Request a token; accept the approval prompt on the TV.

        The TV must be on and the user must approve within ``timeout`` seconds.
        """

        result = await self.request("createAccessToken", timeout=timeout)
        token = result
        if isinstance(result, dict):
            token = result.get("AccessToken") or result.get("accessToken")
        if not isinstance(token, str) or not token.strip():
            raise AuthenticationError("IP Control pairing did not return an AccessToken")
        self.token = token
        if self.on_token is not None:
            self.on_token(self.token)
        return self.token

    # ------------------------------------------------------------------ state getters

    async def get_device_information(self) -> dict[str, Any] | None:
        """Return IP Control device information, or ``None`` when unsupported."""

        try:
            result = await self.request("getDeviceInformation")
        except IpControlError as exc:
            if exc.code == -32601:
                return None
            raise
        return result if isinstance(result, dict) else None

    async def get_tv_states(self) -> dict[str, Any]:
        """Return the TV's current input, volume, mute, picture and sound state."""

        result = await self.request("getTVStates")
        if not isinstance(result, dict):
            raise ProtocolError("getTVStates did not return an object")
        return result

    async def get_video_states(self) -> dict[str, Any]:
        """Return brightness, color, contrast, sharpness and tint."""

        result = await self.request("getVideoStates")
        if not isinstance(result, dict):
            raise ProtocolError("getVideoStates did not return an object")
        return result

    async def device_information(self) -> DeviceInformation | None:
        result = await self.get_device_information()
        return DeviceInformation.from_raw(result) if result else None

    async def tv_state_info(self) -> TvStateInfo:
        return TvStateInfo.from_raw(await self.get_tv_states())

    async def video_state_info(self) -> VideoStateInfo:
        return VideoStateInfo.from_raw(await self.get_video_states())

    async def channel_info(self) -> ChannelInfo | None:
        result = await self.get_direct_channel()
        return ChannelInfo.from_raw(result) if result else None

    async def external_speakers(self) -> tuple[ExternalSpeaker, ...]:
        result = await self.get_external_speakers()
        if isinstance(result, Mapping):
            nested = result.get("externalSpeakerList") or result.get("speakers")
            if nested is None and any(key in result for key in ("deviceName", "deviceId", "name", "id")):
                nested = [result]
            result = nested
        if not isinstance(result, list):
            return ()
        return tuple(ExternalSpeaker.from_raw(item) for item in result if isinstance(item, Mapping))

    # ------------------------------------------------------------------ power / sound

    async def get_power(self) -> str | None:
        """Return the firmware power state string (``powerOn`` or ``powerOff``)."""

        result = await self.request("powerControl")
        return result.get("power") if isinstance(result, dict) else None

    async def set_power(self, power: str) -> None:
        """Set ``powerControl`` to ``powerOn``, ``powerOff``, ``reboot`` or ``force-reboot``.

        The binary also accepts ``on``/``off`` aliases. Use ``SamsungTV.power_on()``
        for confirmation and Wake-on-LAN fallback.
        """

        command = ip_command("powerControl")
        if command.choices and power not in command.choices:
            raise ValueError(f"power must be one of {command.choices}")
        await self.request("powerControl", power=power)

    async def get_sound_mode(self) -> str | None:
        """Return the current sound mode name."""

        result = await self.request("soundModeControl")
        return result.get("soundMode") if isinstance(result, dict) else None

    async def set_sound_mode(self, sound_mode: str) -> None:
        """Set the sound mode (for example ``"ExternalStandard"``)."""

        await self.request("soundModeControl", soundMode=sound_mode)

    async def get_speaker(self) -> str | None:
        """Return the IP Control speaker selection (for example ``"AudioOut/Optical"``)."""

        result = await self.request("speakerSelectControl")
        return result.get("speakerSelect") if isinstance(result, dict) else None

    async def set_speaker(self, speaker: str) -> None:
        """Select speaker output: ``"Internal"``, ``"External"`` or ``"AudioOut/Optical"``."""

        command = ip_command("speakerSelectControl")
        if command.choices and speaker not in command.choices:
            raise ValueError(f"speaker must be one of {command.choices}")
        await self.request("speakerSelectControl", speakerSelect=speaker)

    async def set_volume(self, volume: int) -> None:
        """Set the TV internal-speaker volume (0-100).

        Only works while the active speaker is internal; on optical/external
        output the TV returns a Server error.
        """

        if not 0 <= int(volume) <= 100:
            raise ValueError("volume must be between 0 and 100")
        await self.request("directVolumeControl", volume=str(int(volume)))

    async def set_muted(self, muted: bool) -> None:
        """Mute or unmute the TV internal speaker."""

        await self.request("muteControl", mute="muteOn" if muted else "muteOff")

    async def volume_up(self) -> None:
        """Raise the TV internal-speaker volume by one step."""

        await self.request("volumeUpDnControl", control="volumeUp")

    async def volume_down(self) -> None:
        """Lower the TV internal-speaker volume by one step."""

        await self.request("volumeUpDnControl", control="volumeDn")

    async def channel_up(self) -> None:
        """Move one channel up."""

        await self.request("channelUpDnControl", control="channelUp")

    async def channel_down(self) -> None:
        """Move one channel down."""

        await self.request("channelUpDnControl", control="channelDn")

    async def get_external_speakers(self) -> Any:
        """Return the ``externalSpeakerControl`` getter result."""

        return await self.request("externalSpeakerControl")

    # ------------------------------------------------------------------ picture

    async def get_picture_mode(self) -> str | None:
        """Return the current picture mode."""

        result = await self.request("pictureModeControl")
        return result.get("pictureMode") if isinstance(result, dict) else None

    async def set_picture_mode(self, picture_mode: str) -> None:
        """Set the picture mode (for example ``"Natural"``)."""

        await self.request("pictureModeControl", pictureMode=picture_mode)

    async def get_picture_size(self) -> str | None:
        """Return the current picture aspect/size."""

        result = await self.request("pictureSizeControl")
        return result.get("pictureSize") if isinstance(result, dict) else None

    async def set_picture_size(self, picture_size: str) -> None:
        """Set the picture aspect/size (for example ``"16:9"``)."""

        await self.request("pictureSizeControl", pictureSize=picture_size)

    async def _set_int_control(self, command_name: str, value: int) -> None:
        command = ip_command(command_name)
        key = command.key
        if key is None:
            raise ProtocolError(f"{command_name} has no single result key")
        value_int = int(value)
        if command.range is not None and not command.range[0] <= value_int <= command.range[1]:
            raise ValueError(f"{key} must be between {command.range[0]} and {command.range[1]}")
        await self.request(command_name, **{key: value_int})

    async def _picture_int(self, command: str, key: str) -> int | None:
        result = await self.request(command)
        value = result.get(key) if isinstance(result, dict) else None
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    async def get_brightness(self) -> int | None:
        """Read ``brightnessControl``; ranges are model-specific."""

        return await self._picture_int("brightnessControl", "brightness")

    async def get_contrast(self) -> int | None:
        return await self._picture_int("contrastControl", "contrast")

    async def get_sharpness(self) -> int | None:
        return await self._picture_int("sharpnessControl", "sharpness")

    async def get_color(self) -> int | None:
        return await self._picture_int("colorControl", "color")

    async def get_tint(self) -> int | None:
        return await self._picture_int("tintControl", "tint")

    async def get_backlight(self) -> int | None:
        return await self._picture_int("backlightControl", "backlight")

    async def set_brightness(self, brightness: int) -> None:
        """Set picture brightness."""

        await self._set_int_control("brightnessControl", brightness)

    async def set_contrast(self, contrast: int) -> None:
        """Set picture contrast."""

        await self._set_int_control("contrastControl", contrast)

    async def set_sharpness(self, sharpness: int) -> None:
        """Set picture sharpness."""

        await self._set_int_control("sharpnessControl", sharpness)

    async def set_color(self, color: int) -> None:
        """Set picture color saturation."""

        await self._set_int_control("colorControl", color)

    async def set_tint(self, tint: int) -> None:
        """Set picture tint."""

        await self._set_int_control("tintControl", tint)

    async def set_backlight(self, level: int) -> None:
        """Set expert-picture backlight level."""

        await self._set_int_control("backlightControl", level)

    async def get_expert_picture(self, command: str) -> dict[str, Any]:
        """Run an expert-picture getter such as ``"digitalCleanViewControl"``."""

        spec = ip_command(command)
        if spec.group != "expert_picture":
            raise ValueError(f"{command!r} is not an expert-picture command")
        result = await self.request(command)
        if not isinstance(result, dict):
            raise ProtocolError(f"{command} did not return an object")
        return result

    async def set_expert_picture(self, command: str, value: Any = _UNSET, **params: Any) -> None:
        """Set an expert-picture command.

        For single-key commands, pass ``value`` (or the key directly in
        ``params``). ``WB2PointControl`` takes a mapping/``params`` with its
        ``R-Gain``/``R-Offset``/``G-*``/``B-*`` keys.
        """

        spec = ip_command(command)
        if spec.group != "expert_picture":
            raise ValueError(f"{command!r} is not an expert-picture command")
        if value is not _UNSET and params:
            raise ValueError("pass either value or keyword parameters, not both")
        if value is not _UNSET:
            if isinstance(value, Mapping):
                call_params = dict(value)
            elif spec.key is not None:
                call_params = {spec.key: value}
            elif spec.keys:
                raise ValueError(
                    f"{command} needs multiple keys {spec.keys}; pass a mapping or keyword params"
                )
            else:
                raise ValueError(f"{command} has no known parameter key")
        else:
            call_params = dict(params)
        if not call_params:
            raise ValueError(f"{command} setter needs at least one parameter")
        if spec.choices:
            for item in call_params.values():
                if str(item) not in spec.choices:
                    raise ValueError(f"value must be one of {spec.choices}")
        elif spec.value_type == "int":
            for key, item in list(call_params.items()):
                call_params[key] = int(item)
                if spec.range is not None and not spec.range[0] <= call_params[key] <= spec.range[1]:
                    raise ValueError(f"{key} must be between {spec.range[0]} and {spec.range[1]}")
        await self.request(command, **call_params)

    # ------------------------------------------------------------------ input / source

    async def get_input_source(self) -> str | None:
        """Return the current TV input source name."""

        result = await self.request("inputSourceControl")
        return result.get("inputSource") if isinstance(result, dict) else None

    async def set_input(self, input_source: str) -> dict[str, Any]:
        """Switch input, for example ``"HDMI1"``."""

        result = await self.request("inputSourceControl", inputSource=input_source)
        return result if isinstance(result, dict) else {"inputSource": result}

    async def get_usb_sources(self) -> Any:
        """Return the USB source list."""

        return await self.request("USBSourceControl")

    async def set_usb_source(self, device_name: str, device_id: str) -> Any:
        """Switch to a USB source (keys from binary log strings, not yet live-verified)."""

        if not device_name or not device_id:
            raise ValueError("device_name and device_id are required")
        return await self.request("USBSourceControl", deviceName=device_name, deviceId=device_id)

    async def direct_channel(self, atv_dtv: str, air_cable: str, channel_num: str) -> Any:
        """Tune directly when all three channel coordinates are supplied.

        ChannelControlHelper rejects empty atvDtv, airCable or channelNum values;
        there is no parameterless channel-state getter in this command map.
        """

        if not all(value.strip() for value in (atv_dtv, air_cable, channel_num)):
            raise ValueError("atv_dtv, air_cable and channel_num are required")
        return await self.request(
            "directChannelControl",
            atvDtv=atv_dtv,
            airCable=air_cable,
            channelNum=channel_num,
        )

    # ------------------------------------------------------------------ keys & apps

    async def get_direct_channel(self) -> dict[str, Any] | None:
        """Read current tuner coordinates on firmware that supports a getter."""

        result = await self.request("directChannelControl")
        return result if isinstance(result, dict) else None

    async def get_orientation(self) -> str | None:
        """Return ``Landscape`` or ``Portrait`` where supported."""

        result = await self.request("displayRotatorControl")
        return result.get("orientation") if isinstance(result, dict) else None

    async def set_orientation(self, orientation: str) -> None:
        """Rotate between ``landscape`` and ``portrait`` where supported."""

        value = orientation.strip().lower()
        if value not in ("landscape", "portrait"):
            raise ValueError("orientation must be landscape or portrait")
        await self.request("displayRotatorControl", orientation=value)

    async def set_external_speaker(self, device_name: str, device_id: str) -> Any:
        """Select an external speaker device where the TV exposes one."""

        if not device_name or not device_id:
            raise ValueError("device_name and device_id are required")
        return await self.request("externalSpeakerControl", deviceName=device_name, deviceId=device_id)

    async def send_key(self, remote_key: str) -> None:
        """Send a friendly key name such as ``"power"`` or ``"firstScreen"``.

        See :data:`REMOTE_KEYS` for all 37 names extracted from the binary.
        """

        if remote_key not in REMOTE_KEYS:
            raise ValueError(f"unknown remote_key {remote_key!r}; use one of {sorted(REMOTE_KEYS)}")
        await self.request("remoteKeyControl", remoteKey=remote_key)

    async def first_screen_apps(self) -> list[str]:
        """Return the app names shown on the first-screen launcher."""

        result = await self.request("firstScreenAppControl")
        if not isinstance(result, list):
            return []
        return [
            str(item["applicationName"])
            for item in result
            if isinstance(item, dict) and "applicationName" in item
        ]

    async def launch_app_by_name(self, application_name: str) -> None:
        """Launch a first-screen app by name, for example ``"Netflix"``."""

        await self.request("firstScreenAppControl", applicationName=application_name)

    async def get_direct_access_app(self) -> str | None:
        """Return the current app alias reported by ``directAccessControl``."""

        result = await self.request("directAccessControl")
        return result.get("applicationName") if isinstance(result, dict) else None

    async def launch_direct_access(self, application_name: str) -> Any:
        """Launch via ``directAccessControl`` with an alias or run title."""

        return await self.request("directAccessControl", applicationName=application_name)

    async def get_art_mode(self) -> str | None:
        """Read Art Mode state on Frame TVs where supported."""

        result = await self.request("artModeControl")
        return result.get("artMode") if isinstance(result, dict) else None

    async def set_art_mode(self, art_mode: str) -> None:
        """Set Art Mode on Frame TVs."""

        await self.request("artModeControl", artMode=art_mode)

    # ------------------------------------------------------------------ multiview & wall

    async def get_multiview(self) -> Any:
        """Return supported/current Multi View modes where supported."""

        return await self.request("multiviewControl")

    async def set_multiview(self, mode: str) -> None:
        """Set the Multi View mode (context-dependent; empty-param probe fails on this TV)."""

        await self.request("multiviewControl", multiviewMode=mode)

    async def get_wall_ambient_id(self) -> Any:
        """Return the wall-mode ambient id."""

        return await self.request("ambientControl")

    async def get_wall_box_states(self) -> Any:
        """Return wall-mode box states."""

        return await self.request("getBoxStates")

    async def get_wall_cabinet_group_ids(self) -> Any:
        """Return wall-mode cabinet group ids."""

        return await self.request("getCabinetGroupIds")

    async def get_wall_cabinet_states(self, group_id: str) -> Any:
        """Return wall-mode cabinet states for ``group_id``."""

        return await self.request("getCabinetStates", groupId=group_id)

    async def close(self) -> None:
        """Close the owned HTTPS session."""

        if self._session is not None:
            with contextlib.suppress(Exception):
                await self._session.close()
            self._session = None

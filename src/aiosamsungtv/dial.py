"""Samsung DIAL endpoints.

Port 7678 serves the DIAL device description (``/nservice/``), the
``dial.xml`` SCPD and the ``/RCR/control/dial`` SOAP control URL.
Port 8080 serves the DIAL app API: ``GET/POST /ws/app/<name>`` for app state
and launch. Foreground state and app stop use MobileBFF.
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote, urljoin
from xml.etree import ElementTree
from xml.sax.saxutils import escape

import aiohttp

from .exceptions import DialError, TVConnectionError
from .models import DialAction, DialApp, DialArgument, DialDescription

LOGGER = logging.getLogger(__name__)

DIAL_SERVICE_TYPE = "urn:dial-multiscreen-org:service:dial:1"
DIAL_CONTROL_PATH = "/RCR/control/dial"


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _parse_app_xml(text: str) -> DialApp:
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError as exc:
        raise DialError(f"invalid DIAL XML: {exc}") from exc
    values: dict[str, str] = {}
    allow_stop = False
    for element in root.iter():
        name = _local_name(element.tag)
        if name == "options":
            allow_stop = str(element.attrib.get("allowStop", "")).lower() == "true"
        elif element.text is not None and element.text.strip():
            values[name] = element.text.strip()
    if "state" not in values:
        raise DialError("DIAL response has no <state>")
    return DialApp(
        name=values.get("name", ""),
        state=values["state"],
        version=values.get("version"),
        allow_stop=allow_stop,
    )


def _parse_description_xml(text: str, *, application_url: str | None = None) -> DialDescription:
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError as exc:
        raise DialError(f"invalid DIAL description XML: {exc}") from exc
    device: ElementTree.Element | None = None
    for element in root.iter():
        if _local_name(element.tag) == "device":
            device = element
            break
    if device is None:
        raise DialError("DIAL description has no <device>")

    fields: dict[str, str] = {}
    capabilities: dict[str, str] = {}
    service: dict[str, str] = {}
    for element in device.iter():
        name = _local_name(element.tag)
        if name == "Capability":
            capability = element.attrib.get("name")
            if capability:
                capabilities[capability] = str(element.attrib.get("location") or "")
        elif name in {"serviceType", "serviceId", "controlURL", "eventSubURL", "SCPDURL"}:
            if element.text and element.text.strip():
                service.setdefault(name, element.text.strip())
        elif element.text is not None and element.text.strip():
            fields[name] = element.text.strip()
    return DialDescription(
        friendly_name=fields.get("friendlyName", ""),
        manufacturer=fields.get("manufacturer", ""),
        model_name=fields.get("modelName", ""),
        model_description=fields.get("modelDescription", ""),
        device_type=fields.get("deviceType", ""),
        application_url=application_url,
        service_type=service.get("serviceType"),
        control_url=service.get("controlURL"),
        event_sub_url=service.get("eventSubURL"),
        scpd_url=service.get("SCPDURL"),
        capabilities=capabilities,
    )


def _parse_scpd_xml(text: str) -> list[DialAction]:
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError as exc:
        raise DialError(f"invalid DIAL SCPD XML: {exc}") from exc
    actions: list[DialAction] = []
    for element in root.iter():
        if _local_name(element.tag) != "action":
            continue
        name = ""
        arguments: list[DialArgument] = []
        for child in element:
            child_name = _local_name(child.tag)
            if child_name == "name" and child.text:
                name = child.text.strip()
            elif child_name == "argumentList":
                for arg in child:
                    if _local_name(arg.tag) != "argument":
                        continue
                    arg_fields: dict[str, str] = {}
                    for sub in arg:
                        if sub.text:
                            arg_fields[_local_name(sub.tag)] = sub.text.strip()
                    if arg_fields.get("name"):
                        arguments.append(
                            DialArgument(
                                name=arg_fields["name"],
                                direction=arg_fields.get("direction"),
                                related_state_variable=arg_fields.get("relatedStateVariable"),
                            )
                        )
        if name:
            actions.append(DialAction(name=name, arguments=tuple(arguments)))
    return actions


def _soap_request(action: str, arguments: Mapping[str, Any]) -> str:
    args = "".join(
        f"<{key}>{escape(str(value))}</{key}>" for key, value in arguments.items() if value is not None
    )
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
        's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
        "<s:Body>"
        f'<u:{action} xmlns:u="{DIAL_SERVICE_TYPE}">{args}</u:{action}>'
        "</s:Body></s:Envelope>"
    )


def _parse_soap_response(text: str) -> dict[str, str]:
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError:
        return {}
    output: dict[str, str] = {}
    for element in root.iter():
        if _local_name(element.tag) == "Body":
            continue
        if element.text and element.text.strip():
            output[_local_name(element.tag)] = element.text.strip()
    return output


class Dial:
    """DIAL client for app state/launch (8080) and description/SCPD (7678)."""

    def __init__(
        self,
        host: str,
        *,
        port: int = 8080,
        description_port: int = 7678,
        timeout: float = 5.0,
    ) -> None:
        self.host = host
        self.port = port
        self.description_port = description_port
        self.timeout = timeout
        self._session: aiohttp.ClientSession | None = None

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    def _url(self, app_name: str) -> str:
        return f"http://{self.host}:{self.port}/ws/app/{quote(app_name, safe='')}"

    async def description(self) -> DialDescription:
        """Fetch and parse the DIAL device description from port 7678."""

        url = f"http://{self.host}:{self.description_port}/nservice/"
        try:
            async with self._get_session().get(
                url, timeout=aiohttp.ClientTimeout(total=self.timeout)
            ) as response:
                text = await response.text()
                if response.status != 200:
                    raise DialError(f"GET DIAL description returned HTTP {response.status}")
                application_url = response.headers.get("Application-URL")
        except (aiohttp.ClientError, TimeoutError, OSError) as exc:
            raise TVConnectionError(f"DIAL description request failed: {exc!r}") from exc
        return _parse_description_xml(text, application_url=application_url)

    async def actions(self) -> list[DialAction]:
        """Fetch the DIAL SCPD (``dial.xml``) and return its actions."""

        description = await self.description()
        base = f"http://{self.host}:{self.description_port}/"
        scpd_url = urljoin(base, description.scpd_url or "dial.xml")
        try:
            async with self._get_session().get(
                scpd_url, timeout=aiohttp.ClientTimeout(total=self.timeout)
            ) as response:
                text = await response.text()
                if response.status != 200:
                    raise DialError(f"GET DIAL SCPD returned HTTP {response.status}")
        except (aiohttp.ClientError, TimeoutError, OSError) as exc:
            raise TVConnectionError(f"DIAL SCPD request failed: {exc!r}") from exc
        return _parse_scpd_xml(text)

    async def call_action(self, action: str, **arguments: Any) -> dict[str, str]:
        """Call a DIAL SOAP action on port 7678 (control URL ``/RCR/control/dial``)."""

        url = f"http://{self.host}:{self.description_port}{DIAL_CONTROL_PATH}"
        body = _soap_request(action, arguments)
        headers = {
            "Content-Type": 'text/xml; charset="utf-8"',
            "SOAPACTION": f'"{DIAL_SERVICE_TYPE}#{action}"',
        }
        try:
            async with self._get_session().post(
                url,
                data=body.encode("utf-8"),
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=self.timeout),
            ) as response:
                text = await response.text()
                if response.status != 200:
                    raise DialError(f"DIAL SOAP {action} returned HTTP {response.status}: {text[:160]}")
        except (aiohttp.ClientError, TimeoutError, OSError) as exc:
            raise TVConnectionError(f"DIAL SOAP {action} failed: {exc!r}") from exc
        return _parse_soap_response(text)

    async def app_state(self, app_name: str) -> DialApp | None:
        """Return the DIAL state for ``app_name``, or ``None`` if unknown."""

        try:
            async with self._get_session().get(
                self._url(app_name), timeout=aiohttp.ClientTimeout(total=self.timeout)
            ) as response:
                if response.status == 404:
                    return None
                text = await response.text()
                if response.status != 200:
                    raise DialError(f"GET DIAL {app_name} returned HTTP {response.status}")
        except (aiohttp.ClientError, TimeoutError, OSError) as exc:
            raise TVConnectionError(f"DIAL request failed: {exc!r}") from exc
        app = _parse_app_xml(text)
        if not app.name:
            app = DialApp(name=app_name, state=app.state, version=app.version, allow_stop=app.allow_stop)
        return app

    async def launch(self, app_name: str) -> str | None:
        """Launch a DIAL app and return the TV's run location, or ``None``."""

        try:
            async with self._get_session().post(
                self._url(app_name),
                data=b"",
                headers={"Content-Type": "text/plain"},
                timeout=aiohttp.ClientTimeout(total=self.timeout),
            ) as response:
                location = response.headers.get("Location") or response.headers.get("LOCATION")
                if response.status in (200, 201, 202, 204):
                    return str(location) if location else ""
                body = (await response.text())[:160]
                if response.status == 404:
                    return None
                raise DialError(f"POST DIAL {app_name} returned HTTP {response.status}: {body}")
        except (aiohttp.ClientError, TimeoutError, OSError) as exc:
            raise TVConnectionError(f"DIAL request failed: {exc!r}") from exc

    async def request(self, method: str, path: str) -> tuple[int, dict[str, str], str]:
        """Escape hatch for other DIAL endpoints; returns status/headers/body."""

        url = f"http://{self.host}:{self.port}{path}"
        try:
            async with self._get_session().request(
                method, url, timeout=aiohttp.ClientTimeout(total=self.timeout)
            ) as response:
                body = await response.text()
                headers: dict[str, str] = dict(response.headers)
                return response.status, headers, body
        except (aiohttp.ClientError, TimeoutError, OSError) as exc:
            raise TVConnectionError(f"DIAL request failed: {exc!r}") from exc

    async def close(self) -> None:
        """Close the owned HTTP session."""

        if self._session is not None:
            with contextlib.suppress(Exception):
                await self._session.close()
            self._session = None

import pytest

from aiosamsungtv.dial import (
    _parse_app_xml,
    _parse_description_xml,
    _parse_scpd_xml,
    _parse_soap_response,
    _soap_request,
)
from aiosamsungtv.exceptions import DialError
from aiosamsungtv.models import DialAction, DialApp, DialArgument, DialDescription

APP_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<service xmlns="urn:dial-multiscreen-org:schemas:dial" dialVer="2.2">'
    '<name>Netflix</name><options allowStop="true"/>'
    "<state>running</state><version>80.25.23140</version>"
    '<link rel="run" href="run"/></service>'
)

DESCRIPTION_XML = """<?xml version="1.0"?>
<root xmlns="urn:schemas-upnp-org:device-1-0">
  <device>
    <deviceType>urn:dial-multiscreen-org:device:dialreceiver:1</deviceType>
    <friendlyName>[TV] Test TV</friendlyName>
    <manufacturer>Samsung Electronics</manufacturer>
    <modelDescription>Samsung DTV RCR</modelDescription>
    <modelName>TestModel</modelName>
    <serviceList>
      <service>
        <serviceType>urn:dial-multiscreen-org:service:dial:1</serviceType>
        <serviceId>urn:dial-multiscreen-org:serviceId:dial</serviceId>
        <controlURL>/RCR/control/dial</controlURL>
        <eventSubURL>/RCR/event/dial</eventSubURL>
        <SCPDURL>dial.xml</SCPDURL>
      </service>
    </serviceList>
    <sec:Capabilities xmlns:sec="http://www.sec.co.kr/dlna">
      <sec:Capability name="samsung:multiscreen:1" port="8001" location="/ms/1.0/"/>
    </sec:Capabilities>
  </device>
</root>"""

SCPD_XML = """<?xml version="1.0" encoding="utf-8"?>
<scpd xmlns="urn:schemas-upnp-org:service-1-0">
  <actionList>
    <action>
      <name>SendKeyCode</name>
      <argumentList>
        <argument>
          <name>KeyCode</name><direction>in</direction>
          <relatedStateVariable>A_ARG_TYPE_KeyCode</relatedStateVariable>
        </argument>
        <argument>
          <name>KeyDescription</name><direction>in</direction>
          <relatedStateVariable>A_ARG_TYPE_KeyDescription</relatedStateVariable>
        </argument>
      </argumentList>
    </action>
  </actionList>
  <serviceStateTable/>
</scpd>"""


def test_parse_app_xml() -> None:
    app = _parse_app_xml(APP_XML)
    assert app == DialApp(name="Netflix", state="running", version="80.25.23140", allow_stop=True)
    assert app.running
    with pytest.raises(DialError, match="no <state>"):
        _parse_app_xml("<service/>")
    with pytest.raises(DialError, match="invalid DIAL XML"):
        _parse_app_xml("not xml")


def test_parse_description_xml() -> None:
    desc = _parse_description_xml(DESCRIPTION_XML, application_url="http://192.0.2.1:8080/ws/app/")
    assert isinstance(desc, DialDescription)
    assert desc.friendly_name == "[TV] Test TV"
    assert desc.manufacturer == "Samsung Electronics"
    assert desc.model_name == "TestModel"
    assert desc.model_description == "Samsung DTV RCR"
    assert desc.device_type == "urn:dial-multiscreen-org:device:dialreceiver:1"
    assert desc.application_url == "http://192.0.2.1:8080/ws/app/"
    assert desc.service_type == "urn:dial-multiscreen-org:service:dial:1"
    assert desc.control_url == "/RCR/control/dial"
    assert desc.event_sub_url == "/RCR/event/dial"
    assert desc.scpd_url == "dial.xml"
    assert desc.capabilities == {"samsung:multiscreen:1": "/ms/1.0/"}
    assert "serialNumber" not in repr(desc)


def test_parse_scpd_xml() -> None:
    actions = _parse_scpd_xml(SCPD_XML)
    assert actions == [
        DialAction(
            name="SendKeyCode",
            arguments=(
                DialArgument("KeyCode", "in", "A_ARG_TYPE_KeyCode"),
                DialArgument("KeyDescription", "in", "A_ARG_TYPE_KeyDescription"),
            ),
        )
    ]
    with pytest.raises(DialError, match="invalid DIAL SCPD XML"):
        _parse_scpd_xml("<scpd")


def test_soap_request_and_response_helpers() -> None:
    body = _soap_request("SendKeyCode", {"KeyCode": 12, "KeyDescription": "a&b"})
    assert "SendKeyCode" in body
    assert "urn:dial-multiscreen-org:service:dial:1" in body
    assert "<KeyCode>12</KeyCode>" in body
    assert "<KeyDescription>a&amp;b</KeyDescription>" in body
    assert _parse_soap_response(
        '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/">'
        '<s:Body><u:SendKeyCodeResponse xmlns:u="urn:dial-multiscreen-org:service:dial:1">'
        "<Result>ok</Result></u:SendKeyCodeResponse></s:Body></s:Envelope>"
    ) == {"Result": "ok"}
    assert _parse_soap_response("not xml") == {}

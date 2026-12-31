from aiosamsungtv.events import (
    AppChanged,
    MuteChanged,
    PlaybackChanged,
    PowerChanged,
    SourceChanged,
    VolumeChanged,
    diff_state,
)
from aiosamsungtv.models import (
    AppInfo,
    PlaybackState,
    PowerState,
    Source,
    TransportState,
    TVState,
)


def test_no_changes_returns_no_events() -> None:
    state = TVState(power=PowerState.ON)
    assert diff_state(state, state) == []


def test_all_polled_and_pushed_fields() -> None:
    source_hdmi1 = Source(id="s/source.layer.hdmi@HDMI1", title="Tivo", current=True)
    source_hdmi2 = Source(id="s/source.layer.hdmi@HDMI2", title="Unknown", current=True)
    netflix = AppInfo(id="3201907018807", name="Netflix", visible=True)
    previous = TVState(
        power=PowerState.ON,
        source=source_hdmi1,
        app=None,
        volume=0,
        muted=False,
        playback=PlaybackState(transport_state=TransportState.STOPPED),
    )
    current = TVState(
        power=PowerState.STANDBY,
        source=source_hdmi2,
        app=netflix,
        volume=12,
        muted=True,
        playback=PlaybackState(transport_state=TransportState.PLAYING, title="Song"),
    )
    events = diff_state(previous, current)
    assert [type(event) for event in events] == [
        PowerChanged,
        SourceChanged,
        AppChanged,
        VolumeChanged,
        MuteChanged,
        PlaybackChanged,
    ]
    assert events[0].power is PowerState.STANDBY
    assert events[0].previous is PowerState.ON
    assert events[1].source == source_hdmi2
    assert events[1].previous == source_hdmi1
    assert events[2].app == netflix
    assert events[2].previous is None
    assert events[3].volume == 12
    assert events[3].previous == 0
    assert events[4].muted is True
    assert events[4].previous is False
    assert events[5].playback == current.playback
    assert events[5].previous == previous.playback


def test_position_only_playback_change_does_not_emit() -> None:
    previous = TVState(
        playback=PlaybackState(transport_state=TransportState.PLAYING, title="Song", position=1)
    )
    current = TVState(
        playback=PlaybackState(transport_state=TransportState.PLAYING, title="Song", position=2)
    )
    assert diff_state(previous, current) == []


def test_source_power_state_only_change_does_not_emit() -> None:
    previous = TVState(
        source=Source(id="s/source.layer.hdmi@HDMI1", title="Tivo", current=True, power_state="2")
    )
    current = TVState(
        source=Source(id="s/source.layer.hdmi@HDMI1", title="Tivo", current=True, power_state="1")
    )
    assert diff_state(previous, current) == []


def test_source_title_change_emits() -> None:
    previous = TVState(source=Source(id="s/source.layer.hdmi@HDMI3", title="Unknown", current=True))
    current = TVState(source=Source(id="s/source.layer.hdmi@HDMI3", title="Blu-ray", current=True))
    events = diff_state(previous, current)
    assert len(events) == 1
    assert isinstance(events[0], SourceChanged)

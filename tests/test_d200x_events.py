import asyncio
import struct

import pytest
from strmdck.device import ButtonAction

from homedeck.devices.fake import FakeDeckDevice, map_key
from homedeck.devices.ulanzi_d200x import DialAction, DialEvent, UlanziD200XDevice, parse_dial_report
from homedeck.dials import DialController, ServiceCall, current_brightness_pct
from homedeck.throttle import CoalescingThrottle


def report(state, index, kind, value):
    pkt = bytearray(1024)
    pkt[0:2] = b'\x7c\x7c'
    pkt[2:4] = struct.pack('>H', 0x0101)
    pkt[4:8] = struct.pack('<I', 1014)
    pkt[8:12] = bytes([state, index, kind, value])
    return bytes(pkt)


# ---- raw report parsing (values from docs/d200x-protocol.md captures) ----

@pytest.mark.parametrize('index, dial', [(0x11, 1), (0x12, 2), (0x13, 3)])
@pytest.mark.parametrize('value, event', [
    (0x03, DialEvent.ROTATE_RIGHT),
    (0x02, DialEvent.ROTATE_LEFT),
    (0x01, DialEvent.PRESS),
    (0x05, DialEvent.PRESSED_ROTATE),
])
def test_dial_reports(index, dial, value, event):
    assert parse_dial_report(report(0x01, index, 0x02, value)) == DialAction(dial=dial, event=event)


def test_dial_release_is_ignored():
    assert parse_dial_report(report(0x01, 0x11, 0x02, 0x00)) is None


def test_key_reports_are_not_dials():
    assert parse_dial_report(report(0x01, 0x00, 0x01, 0x01)) is None


class FakeHid:
    def __init__(self, reports):
        self.reports = list(reports)

    def read(self, length):
        return list(self.reports.pop(0)) if self.reports else []

    def close(self):
        pass


def test_device_parses_keys_like_d200_and_dials():
    device = UlanziD200XDevice(FakeHid([]))
    key = device._parse_input(report(0x01, 0x04, 0x01, 0x01))
    assert key == ButtonAction(index=4, pressed=True, state=1)
    wide = device._parse_input(report(0xc8, 0x0d, 0x01, 0x00))
    assert wide == ButtonAction(index=13, pressed=False, state=0xc8)
    assert device._parse_input(report(0x01, 0x13, 0x02, 0x02)) == DialAction(3, DialEvent.ROTATE_LEFT)


def test_device_drains_burst_of_reports():
    burst = [report(0x01, 0x11, 0x02, 0x03)] * 8 + [report(0x01, 0x11, 0x02, 0x00)]

    async def main():
        device = UlanziD200XDevice(FakeHid(burst))
        out = []
        async for cmd in device.read_packet():
            out.append(cmd)
            if len(out) == 8:
                device.close()
        return out

    out = asyncio.run(main())
    assert out == [DialAction(1, DialEvent.ROTATE_RIGHT)] * 8


# ---- fake deck keyboard mapping ----

def test_fake_key_mapping():
    assert map_key('1') == ('tap', 0)
    assert map_key('r') == ('tap', 13)
    assert map_key('!') == ('hold', 0)
    assert map_key('a') == ('dial', DialAction(1, DialEvent.ROTATE_LEFT))
    assert map_key('k') == ('dial', DialAction(3, DialEvent.ROTATE_RIGHT))
    assert map_key('h') == ('dial', DialAction(2, DialEvent.PRESS))
    assert map_key('z') is None


def test_fake_deck_emits_events_from_stream():
    import io

    async def main():
        deck = FakeDeckDevice(stream=io.StringIO('1s\n'), verbose=False)
        out = []
        async for cmd in deck.read_packet():
            out.append(cmd)
            if len(out) == 3:
                deck.close()
                break
        return out

    out = asyncio.run(main())
    assert out == [
        ButtonAction(index=0, pressed=True, state=1),
        ButtonAction(index=0, pressed=False, state=1),
        DialAction(1, DialEvent.ROTATE_RIGHT),
    ]


# ---- dial -> HA service mapping ----

class Clock:
    now = 0.0

    def __call__(self):
        return self.now


def make_controller(states, **config):
    clock = Clock()
    sent = []

    async def send(call):
        sent.append(call)

    throttle = CoalescingThrottle(send, clock=clock, sleep=lambda s: asyncio.sleep(0))
    controller = DialController.from_config(
        [dict(dial=1, entity_id='light.a', **config)],
        throttle=throttle, get_state=states.get, clock=clock,
    )
    return controller, throttle, clock, sent


def test_brightness_pct_conversion():
    assert current_brightness_pct({'state': 'on', 'attributes': {'brightness': 255}}) == 100
    assert current_brightness_pct({'state': 'on', 'attributes': {'brightness': 128}}) == 50
    assert current_brightness_pct({'state': 'off', 'attributes': {}}) == 0
    assert current_brightness_pct(None) == 0


def test_rotation_maps_to_light_turn_on():
    states = {'light.a': {'state': 'on', 'attributes': {'brightness': 128}}}

    async def main():
        controller, throttle, clock, sent = make_controller(states, step=10)
        call = controller.handle(DialAction(1, DialEvent.ROTATE_RIGHT))
        assert call == ServiceCall('light', 'turn_on', {'entity_id': 'light.a', 'brightness_pct': 60})
        controller.handle(DialAction(1, DialEvent.ROTATE_RIGHT))
        controller.handle(DialAction(1, DialEvent.ROTATE_LEFT))
        controller.handle(DialAction(1, DialEvent.ROTATE_RIGHT))
        assert controller.target('light.a') == 70
        await throttle.drain()
        assert sent[-1].service_data['brightness_pct'] == 70
    asyncio.run(main())


def test_rotation_clamps_and_left_to_zero_turns_off():
    states = {'light.a': {'state': 'on', 'attributes': {'brightness': 13}}}  # ~5 %
    controller, *_ = make_controller(states)

    async def main():
        controller.handle(DialAction(1, DialEvent.ROTATE_LEFT))
        assert controller.target('light.a') == 0
        assert controller.handle(DialAction(1, DialEvent.ROTATE_LEFT)) is None
    asyncio.run(main())


def test_resyncs_from_ha_after_idle():
    states = {'light.a': {'state': 'on', 'attributes': {'brightness': 255}}}
    controller, throttle, clock, sent = make_controller(states)

    async def main():
        controller.handle(DialAction(1, DialEvent.ROTATE_LEFT))
        assert controller.target('light.a') == 95
        states['light.a'] = {'state': 'off', 'attributes': {}}  # changed elsewhere
        clock.now += 10
        controller.handle(DialAction(1, DialEvent.ROTATE_RIGHT))
        assert controller.target('light.a') == 5
    asyncio.run(main())


def test_press_action_and_unmapped_events():
    states = {}
    controller, throttle, clock, sent = make_controller(states, press_action={'action': 'light.toggle'})

    async def main():
        call = controller.handle(DialAction(1, DialEvent.PRESS))
        assert call == ServiceCall('light', 'toggle', {'entity_id': 'light.a'})
        assert controller.handle(DialAction(1, DialEvent.PRESSED_ROTATE)) is None
        assert controller.handle(DialAction(2, DialEvent.ROTATE_RIGHT)) is None  # dial 2 not configured
    asyncio.run(main())


# ---- full-page uploads blank unconfigured keys (firmware keeps stale images otherwise) ----

def test_full_page_manifest_covers_every_key(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    device = UlanziD200XDevice(FakeHid([]))
    captured = {}
    monkeypatch.setattr(device, '_write_packet', lambda packets: captured.setdefault('packets', packets))
    real_build = device.build_manifest
    monkeypatch.setattr(device, 'build_manifest', lambda b: captured.setdefault('manifest', real_build(b)))

    import os
    os.makedirs('.cache/icons/_generated')
    from PIL import Image
    Image.new('RGB', (196, 196)).save('.cache/icons/_generated/relax.png')

    device.set_buttons({0: {'name': 'Relax', 'icon': 'relax.png'}})
    manifest = captured['manifest']
    assert len(manifest) == 14
    assert manifest['0_0']['ViewParam'][0] == {'Text': 'Relax', 'Icon': 'icons/relax.png'}
    assert manifest['1_0']['ViewParam'][0]['Icon'] == 'icons/_d200x_blank_key.png'
    assert manifest['3_2']['SmallViewMode'] == 1  # clock, on our black background
    assert manifest['3_2']['ViewParam'][0]['Icon'] == 'icons/_d200x_blank_window.png'


def test_partial_update_only_sends_changed_keys(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    device = UlanziD200XDevice(FakeHid([]))
    captured = {}
    monkeypatch.setattr(device, '_write_packet', lambda packets: None)
    real_build = device.build_manifest
    monkeypatch.setattr(device, 'build_manifest', lambda b: captured.setdefault('manifest', real_build(b)))
    device.set_buttons({2: {'name': 'X'}}, update_only=True)
    assert list(captured['manifest']) == ['2_0']


def test_min_interval_defaults_to_global_and_can_be_overridden():
    throttle = CoalescingThrottle(lambda c: None)
    controller = DialController.from_config(
        [dict(dial=1, entity_id='light.a'), dict(dial=2, entity_id='light.b', min_interval=2.0)],
        default_min_interval=0.3, throttle=throttle, get_state=lambda e: None,
    )
    assert controller.get_config(1).min_interval == 0.3
    assert controller.get_config(2).min_interval == 2.0
    assert DialController.from_config([dict(dial=1, entity_id='light.a')], throttle=throttle,
                                      get_state=lambda e: None).get_config(1).min_interval == 1.2


def test_example_config_validates():
    import copy
    import os

    import jsonschema
    import yaml

    root = os.path.dirname(os.path.dirname(__file__))
    with open(os.path.join(root, 'src/homedeck/yaml/configuration.schema.yml')) as fp:
        schema = yaml.safe_load(fp)
    with open(os.path.join(root, 'src/homedeck/yaml/configuration.base.yml')) as fp:
        base = yaml.safe_load(fp)
    with open(os.path.join(root, 'examples/d200x.configuration.yml')) as fp:
        example = yaml.safe_load(fp)
    from homedeck.utils import deep_merge
    jsonschema.validate(deep_merge(copy.deepcopy(base), example), schema)


# ---- on-deck brightness readout ----

def test_readout_fires_every_detent_without_extra_ha_calls():
    states = {'light.a': {'state': 'on', 'attributes': {'brightness': 128, 'friendly_name': 'Ceiling'}}}
    shown = []
    clock = Clock()
    sent = []

    async def send(call):
        sent.append(call)

    async def main():
        throttle = CoalescingThrottle(send, clock=clock, sleep=lambda s: asyncio.sleep(0))
        controller = DialController.from_config(
            [dict(dial=1, entity_id='light.a')], throttle=throttle, get_state=states.get, clock=clock,
            on_target=lambda config, pct: shown.append((controller.label(config), pct)),
        )
        for _ in range(12):
            controller.handle(DialAction(1, DialEvent.ROTATE_RIGHT))
        await throttle.drain()
        return controller

    asyncio.run(main())
    # 50 % + 12 detents of 5 %: every detent shown at once, clamped at 100
    assert [p for _, p in shown] == [55, 60, 65, 70, 75, 80, 85, 90, 95, 100, 100, 100]
    assert shown[0][0] == 'Ceiling'
    assert len(sent) == 1 and sent[0].service_data['brightness_pct'] == 100  # coalesced HA traffic


def test_readout_label_prefers_config_name():
    controller = DialController.from_config(
        [dict(dial=1, entity_id='light.a', name='Desk')], throttle=CoalescingThrottle(lambda c: None),
        get_state=lambda e: {'attributes': {'friendly_name': 'Ignored'}},
    )
    assert controller.label(controller.get_config(1)) == 'Desk'


def test_device_readout_coalesces_frames_and_restores_clock(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    clock = Clock()

    async def fake_sleep(seconds):
        clock.now += seconds
        await asyncio.sleep(0)

    device = UlanziD200XDevice(FakeHid([]), clock=clock, sleep=fake_sleep)
    uploads, window_modes = [], []
    monkeypatch.setattr(device, '_write_packet', lambda packets: None)
    real_build = device.build_manifest
    monkeypatch.setattr(device, 'build_manifest', lambda b: uploads.append(real_build(b)) or uploads[-1])
    real_window = device.set_small_window_data
    monkeypatch.setattr(device, 'set_small_window_data',
                        lambda data, force=False: window_modes.append(data['mode'].value) or real_window(data, force))

    async def main():
        for pct in (55, 60, 65):        # three detents in the same instant
            device.show_readout('Ceiling', pct)
        await asyncio.sleep(0)
        assert device.readout_active
        await device._readout_task

    asyncio.run(main())
    # one frame for the burst (latest value), then back to the clock
    assert [list(m) for m in uploads] == [['3_2'], ['3_2']]
    assert uploads[0]['3_2']['SmallViewMode'] == 2              # background mode while showing
    assert uploads[0]['3_2']['ViewParam'][0]['Icon'].startswith('icons/_d200x_readout_')
    assert uploads[1]['3_2']['SmallViewMode'] == 1              # clock again
    assert uploads[1]['3_2']['ViewParam'][0]['Icon'] == 'icons/_d200x_blank_window.png'
    assert window_modes == [2, 1]
    assert clock.now >= 2.0                                     # held ~READOUT_HOLD after last turn

import csv
import os

import pytest
from mock import Mock, call, patch

from AndroidRunner.ThermalGate import ThermalGate
from AndroidRunner.util import ConfigError

DUMPSYS_ANDROID_13 = """IsStatusOverride: false
ThermalEventListeners:
	callbacks: 1
	killed: false
	broadcasts count: -1
ThermalStatusListeners:
	callbacks: 1
	killed: false
	broadcasts count: -1
Thermal Status: 2
Cached temperatures:
	Temperature{mValue=61.0, mType=0, mName=BIG, mStatus=0}
	Temperature{mValue=55.0, mType=3, mName=VIRTUAL-SKIN, mStatus=0}
HAL Ready: true
HAL connection:
	ThermalHAL 2.0 connected: yes
Current temperatures from HAL:
	Temperature{mValue=43.5, mType=0, mName=BIG, mStatus=0}
	Temperature{mValue=40.25, mType=0, mName=LITTLE, mStatus=0}
	Temperature{mValue=31.2, mType=2, mName=battery, mStatus=0}
	Temperature{mValue=38.6, mType=3, mName=VIRTUAL-SKIN, mStatus=1}
Current cooling devices from HAL:
	CoolingDevice{mValue=90, mType=2, mName=thermal-cpufreq-0}
	CoolingDevice{mValue=80, mType=0, mName=fan}
Temperature static thresholds from HAL:
	TemperatureThreshold{mType=3, mName=VIRTUAL-SKIN, mHotThrottlingThresholds=[NaN, 39.0, 43.0]}
"""

# Vendor-specific sensor names, CRLF line endings as adb shell can return, no skin sensor
DUMPSYS_OTHER_VENDOR = ("Thermal Status: 0\r\n"
                        "Cached temperatures:\r\n"
                        "Current temperatures from HAL:\r\n"
                        "\tTemperature{mValue=47.4, mType=0, mName=cpu0-gold-usr, mStatus=0}\r\n"
                        "\tTemperature{mValue=51.7, mType=0, mName=cpu1-gold-usr, mStatus=0}\r\n"
                        "\tTemperature{mValue=41.1, mType=2, mName=maxfg, mStatus=0}\r\n")

# Output without a thermal status line, as on devices older than Android 10
DUMPSYS_NO_STATUS = """ThermalEventListeners callbacks: 0
Current temperatures from HAL:
	Temperature{mValue=36.0, mType=0, mName=cpu0, mStatus=0}
"""

DUMPSYS_NO_SERVICE = "Can't find service: thermalservice"


def dumpsys(status):
    return "Thermal Status: %d\nCurrent temperatures from HAL:\n" \
           "\tTemperature{mValue=40.0, mType=0, mName=cpu, mStatus=0}\n" \
           "\tTemperature{mValue=36.0, mType=3, mName=skin, mStatus=0}\n" % status


class FakeClock(object):
    """ Replaces time.monotonic and time.sleep; sleeping advances the clock. """

    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class TestThermalGateConfig(object):

    def test_defaults(self):
        gate = ThermalGate({})
        assert gate.enabled is False
        assert gate.max_status == 1
        assert gate.poll_interval == 60
        assert gate.timeout == 600
        assert gate.screen_off is True

    def test_custom_values(self):
        gate = ThermalGate({'thermal_gate_enabled': True, 'thermal_gate_max_status': 0,
                            'thermal_gate_poll_interval_seconds': 30, 'thermal_gate_timeout_seconds': 0,
                            'thermal_gate_screen_off': False})
        assert gate.enabled is True
        assert gate.max_status == 0
        assert gate.poll_interval == 30
        assert gate.timeout == 0
        assert gate.screen_off is False

    @pytest.mark.parametrize('key, value', [
        ('thermal_gate_enabled', 'true'),
        ('thermal_gate_enabled', 1),
        ('thermal_gate_screen_off', 'no'),
        ('thermal_gate_max_status', -1),
        ('thermal_gate_max_status', 7),
        ('thermal_gate_max_status', '1'),
        ('thermal_gate_max_status', True),
        ('thermal_gate_max_status', 1.5),
        ('thermal_gate_poll_interval_seconds', 0),
        ('thermal_gate_poll_interval_seconds', 60.0),
        ('thermal_gate_timeout_seconds', -1),
        ('thermal_gate_timeout_seconds', '600'),
    ])
    def test_invalid_values(self, key, value):
        with pytest.raises(ConfigError):
            ThermalGate({key: value})


class TestThermalGateParse(object):

    def test_parse_uses_current_hal_block_not_cached(self):
        result = ThermalGate.parse(DUMPSYS_ANDROID_13)
        assert result == {'status': 2, 'skin': 38.6, 'cpu': 43.5}

    def test_parse_selects_sensors_by_type_and_ignores_cooling_devices(self):
        result = ThermalGate.parse(DUMPSYS_OTHER_VENDOR)
        assert result == {'status': 0, 'skin': None, 'cpu': 51.7}

    def test_parse_skips_malformed_entries(self):
        output = ("Thermal Status: 1\nCurrent temperatures from HAL:\n"
                  "\tTemperature{mValue=NaN, mType=3, mName=skin, mStatus=0}\n"
                  "\tTemperature{mValue=unknown, mType=0, mName=cpu0, mStatus=0}\n"
                  "\tTemperature{mValue=50.0, mName=cpu1, mStatus=0}\n"
                  "\tTemperature{mValue=39.0, mType=0, mName=cpu2, mStatus=0}\n")
        assert ThermalGate.parse(output) == {'status': 1, 'skin': None, 'cpu': 39.0}

    def test_parse_without_hal_block(self):
        assert ThermalGate.parse("Thermal Status: 3\n") == {'status': 3, 'skin': None, 'cpu': None}

    def test_parse_missing_status(self):
        assert ThermalGate.parse(DUMPSYS_NO_STATUS) is None

    def test_parse_service_not_found(self):
        assert ThermalGate.parse(DUMPSYS_NO_SERVICE) is None
        assert ThermalGate.parse('') is None

    def test_read_calls_dumpsys(self):
        device = Mock()
        device.shell.return_value = dumpsys(1)
        assert ThermalGate({}).read(device) == {'status': 1, 'skin': 36.0, 'cpu': 40.0}
        device.shell.assert_called_once_with('dumpsys thermalservice')

    def test_read_shell_error(self):
        device = Mock()
        device.shell.side_effect = Exception('adb error')
        assert ThermalGate({}).read(device) is None


class TestThermalGateWait(object):

    @pytest.fixture()
    def clock(self):
        fake_clock = FakeClock()
        with patch('AndroidRunner.ThermalGate.time.monotonic', side_effect=fake_clock.monotonic), \
                patch('AndroidRunner.ThermalGate.time.sleep', side_effect=fake_clock.sleep):
            yield fake_clock

    @pytest.fixture()
    def current_run(self):
        return {'device': 'dev1', 'path': 'com.example.app', 'runCount': 3, 'runId': 'abc'}

    @staticmethod
    def device_with(outputs, wakefulness='Awake'):
        device = Mock()

        def shell(cmd):
            if cmd == 'dumpsys thermalservice':
                return outputs.pop(0)
            if cmd == 'dumpsys power | grep mWakefulness=':
                return '  mWakefulness=%s' % wakefulness
            return ''
        device.shell.side_effect = shell
        return device

    @staticmethod
    def read_rows(output_dir):
        with open(os.path.join(str(output_dir), ThermalGate.CSV_FILENAME), newline='') as f:
            return list(csv.DictReader(f))

    def test_disabled_does_not_touch_device(self, tmpdir, current_run):
        device = Mock()
        assert ThermalGate({}).wait(device, current_run, str(tmpdir)) is None
        device.shell.assert_not_called()
        assert not os.path.exists(os.path.join(str(tmpdir), ThermalGate.CSV_FILENAME))

    def test_cool_on_arrival(self, tmpdir, clock, current_run):
        device = self.device_with([dumpsys(1)])
        row = ThermalGate({'thermal_gate_enabled': True}).wait(device, current_run, str(tmpdir))

        assert clock.sleeps == []
        assert device.shell.mock_calls == [call('dumpsys thermalservice')]
        assert row['cooled'] == 'true'
        assert row['seconds_waited'] == 0
        assert row['status_on_arrival'] == 1
        assert row['status_at_start'] == 1

    def test_cools_after_polls(self, tmpdir, clock, current_run):
        device = self.device_with([dumpsys(3), dumpsys(2), dumpsys(1)])
        row = ThermalGate({'thermal_gate_enabled': True}).wait(device, current_run, str(tmpdir))

        assert clock.sleeps == [60, 60]
        assert device.shell.mock_calls == [call('dumpsys thermalservice'),
                                           call('dumpsys power | grep mWakefulness='),
                                           call('input keyevent KEYCODE_SLEEP'),
                                           call('dumpsys thermalservice'),
                                           call('dumpsys thermalservice'),
                                           call('input keyevent KEYCODE_WAKEUP')]
        assert row['cooled'] == 'true'
        assert row['seconds_waited'] == 120
        assert row['status_on_arrival'] == 3
        assert row['skin_temperature_on_arrival'] == 36.0
        assert row['cpu_temperature_on_arrival'] == 40.0
        assert row['status_at_start'] == 1

    def test_timeout_starts_run_anyway(self, tmpdir, clock, current_run):
        device = self.device_with([dumpsys(2)] * 20)
        config = {'thermal_gate_enabled': True, 'thermal_gate_poll_interval_seconds': 40,
                  'thermal_gate_timeout_seconds': 100}
        gate = ThermalGate(config)
        gate.logger = Mock()
        row = gate.wait(device, current_run, str(tmpdir))

        # The last pause is shortened so the timeout is honoured
        assert clock.sleeps == [40, 40, 20]
        assert row['cooled'] == 'false'
        assert row['seconds_waited'] == 100
        assert row['status_at_start'] == 2
        gate.logger.warning.assert_called_once()
        assert device.shell.mock_calls[-1] == call('input keyevent KEYCODE_WAKEUP')

    def test_timeout_zero_only_records(self, tmpdir, clock, current_run):
        device = self.device_with([dumpsys(4)])
        row = ThermalGate({'thermal_gate_enabled': True, 'thermal_gate_timeout_seconds': 0}) \
            .wait(device, current_run, str(tmpdir))

        assert clock.sleeps == []
        assert device.shell.mock_calls == [call('dumpsys thermalservice')]
        assert row['cooled'] == 'false'

    def test_screen_off_disabled(self, tmpdir, clock, current_run):
        device = self.device_with([dumpsys(2), dumpsys(0)])
        row = ThermalGate({'thermal_gate_enabled': True, 'thermal_gate_screen_off': False}) \
            .wait(device, current_run, str(tmpdir))

        assert device.shell.mock_calls == [call('dumpsys thermalservice'), call('dumpsys thermalservice')]
        assert row['cooled'] == 'true'

    def test_unavailable_does_not_wait(self, tmpdir, clock, current_run):
        device = self.device_with([DUMPSYS_NO_STATUS])
        gate = ThermalGate({'thermal_gate_enabled': True})
        gate.logger = Mock()
        row = gate.wait(device, current_run, str(tmpdir))

        assert clock.sleeps == []
        assert row['cooled'] == 'unavailable'
        assert row['status_on_arrival'] == ''
        assert row['status_at_start'] == ''
        gate.logger.warning.assert_called_once()

    def test_unavailable_during_rest(self, tmpdir, clock, current_run):
        device = self.device_with([dumpsys(3), DUMPSYS_NO_SERVICE])
        row = ThermalGate({'thermal_gate_enabled': True}).wait(device, current_run, str(tmpdir))

        assert clock.sleeps == [60]
        assert row['cooled'] == 'unavailable'
        assert row['status_on_arrival'] == 3
        assert row['status_at_start'] == ''
        assert device.shell.mock_calls[-1] == call('input keyevent KEYCODE_WAKEUP')

    def test_screen_command_failure_does_not_stop_run(self, tmpdir, clock, current_run):
        outputs = [dumpsys(2), dumpsys(1)]
        device = Mock()

        def shell(cmd):
            if cmd.startswith('input keyevent'):
                raise Exception('input failed')
            if cmd.startswith('dumpsys power'):
                return '  mWakefulness=Awake'
            return outputs.pop(0)
        device.shell.side_effect = shell
        gate = ThermalGate({'thermal_gate_enabled': True})
        gate.logger = Mock()
        row = gate.wait(device, current_run, str(tmpdir))

        assert row['cooled'] == 'true'
        assert gate.logger.warning.call_count == 2

    def test_screen_left_off_when_already_off(self, tmpdir, clock, current_run):
        device = self.device_with([dumpsys(3), dumpsys(1)], wakefulness='Asleep')
        row = ThermalGate({'thermal_gate_enabled': True}).wait(device, current_run, str(tmpdir))

        assert clock.sleeps == [60]
        assert row['cooled'] == 'true'
        assert not any(c[1][0].startswith('input keyevent') for c in device.shell.mock_calls)

    def test_screen_state_unreadable_leaves_screen_alone(self, tmpdir, clock, current_run):
        outputs = [dumpsys(3), dumpsys(1)]
        device = Mock()

        def shell(cmd):
            if cmd.startswith('dumpsys power'):
                raise Exception('adb error')
            return outputs.pop(0)
        device.shell.side_effect = shell
        gate = ThermalGate({'thermal_gate_enabled': True})
        gate.logger = Mock()
        row = gate.wait(device, current_run, str(tmpdir))

        assert row['cooled'] == 'true'
        gate.logger.warning.assert_called_once()
        assert not any(c[1][0].startswith('input keyevent') for c in device.shell.mock_calls)

    def test_screen_woken_when_interrupted(self, tmpdir, clock, current_run):
        device = self.device_with([dumpsys(3)])
        with patch('AndroidRunner.ThermalGate.time.sleep', side_effect=KeyboardInterrupt):
            with pytest.raises(KeyboardInterrupt):
                ThermalGate({'thermal_gate_enabled': True}).wait(device, current_run, str(tmpdir))
        assert device.shell.mock_calls[-1] == call('input keyevent KEYCODE_WAKEUP')

    def test_csv_one_row_per_run(self, tmpdir, clock, current_run):
        gate = ThermalGate({'thermal_gate_enabled': True})
        gate.wait(self.device_with([dumpsys(1)]), current_run, str(tmpdir))
        web_run = {'device': 'dev2', 'path': 'https://example.com', 'runCount': 1, 'browser': 'chrome'}
        gate.wait(self.device_with([DUMPSYS_NO_SERVICE]), web_run, str(tmpdir))

        rows = self.read_rows(tmpdir)
        assert len(rows) == 2
        assert list(rows[0].keys()) == ThermalGate.CSV_FIELDS
        assert rows[0]['device'] == 'dev1'
        assert rows[0]['subject'] == 'com.example.app'
        assert rows[0]['browser'] == ''
        assert rows[0]['run'] == '3'
        assert rows[0]['status_on_arrival'] == '1'
        assert rows[0]['skin_temperature_on_arrival'] == '36.0'
        assert rows[0]['cpu_temperature_on_arrival'] == '40.0'
        assert rows[0]['seconds_waited'] == '0'
        assert rows[0]['status_at_start'] == '1'
        assert rows[0]['cooled'] == 'true'
        assert rows[1]['browser'] == 'chrome'
        assert rows[1]['cooled'] == 'unavailable'
        assert rows[1]['skin_temperature_on_arrival'] == ''

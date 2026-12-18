import csv
import logging
import math
import os.path as op
import re
import time

from .util import ConfigError


class ThermalGate(object):
    """ Waits before a run until the device is no longer thermally throttled.

        The gate reads Android's own thermal status from `dumpsys thermalservice`
        (available from Android 10, API level 29):
        0 NONE, 1 LIGHT, 2 MODERATE, 3 SEVERE, 4 CRITICAL, 5 EMERGENCY, 6 SHUTDOWN.

        While the status is above `thermal_gate_max_status`, the device rests (with a lit
        screen turned off, unless disabled) and the status is read again every
        `thermal_gate_poll_interval_seconds`, for at most `thermal_gate_timeout_seconds`.
        The run then starts in any case: the gate never stops an experiment, it records
        which runs started hot so they can be analysed or excluded afterwards.

        One row per run is appended to thermal_gate.csv in the experiment's output directory.
    """

    CSV_FILENAME = 'thermal_gate.csv'
    CSV_FIELDS = ['timestamp', 'device', 'subject', 'browser', 'run', 'status_on_arrival',
                  'skin_temperature_on_arrival', 'cpu_temperature_on_arrival', 'seconds_waited',
                  'status_at_start', 'cooled']

    # Android's TemperatureType values
    TYPE_CPU = 0
    TYPE_SKIN = 3

    STATUS_PATTERN = re.compile(r'^\s*Thermal Status:\s*(\d+)', re.MULTILINE)
    HAL_HEADER = 'Current temperatures from HAL:'
    TEMPERATURE_ENTRY = re.compile(r'^\s*Temperature\{')
    VALUE_PATTERN = re.compile(r'mValue=([^,}]+)')
    TYPE_PATTERN = re.compile(r'mType=(-?\d+)')

    def __init__(self, config):
        self.logger = logging.getLogger(self.__class__.__name__)
        self.enabled = self._boolean(config, 'thermal_gate_enabled', False)
        self.max_status = self._integer(config, 'thermal_gate_max_status', 1, 0, 6)
        self.poll_interval = self._integer(config, 'thermal_gate_poll_interval_seconds', 60, 1)
        self.timeout = self._integer(config, 'thermal_gate_timeout_seconds', 600, 0)
        self.screen_off = self._boolean(config, 'thermal_gate_screen_off', True)

    @staticmethod
    def _boolean(config, key, default):
        value = config.get(key, default)
        if not isinstance(value, bool):
            raise ConfigError('%s must be true or false, got %s' % (key, value))
        return value

    @staticmethod
    def _integer(config, key, default, minimum, maximum=None):
        value = config.get(key, default)
        # bool is a subclass of int, so it has to be rejected explicitly
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError('%s must be an integer, got %s' % (key, value))
        if value < minimum or (maximum is not None and value > maximum):
            upper = '' if maximum is None else ' and at most %s' % maximum
            raise ConfigError('%s must be at least %s%s, got %s' % (key, minimum, upper, value))
        return value

    @classmethod
    def parse(cls, output):
        """ Parses the output of `dumpsys thermalservice`.

            Returns a dict with the thermal status and the highest skin and CPU temperatures
            (None when the device reports no such sensor), or None when the output has no
            thermal status (devices older than Android 10, or the service could not be read).
        """
        output = output.replace('\r', '')
        match = cls.STATUS_PATTERN.search(output)
        if match is None:
            return None
        temperatures = {cls.TYPE_CPU: [], cls.TYPE_SKIN: []}
        lines = output.split('\n')
        # The 'Cached temperatures' block can be stale, so only the live HAL block is used.
        start = next((i for i, line in enumerate(lines) if line.strip() == cls.HAL_HEADER), None)
        if start is not None:
            for line in lines[start + 1:]:
                if not cls.TEMPERATURE_ENTRY.match(line):
                    if line.strip():
                        break
                    continue
                value = cls.VALUE_PATTERN.search(line)
                sensor_type = cls.TYPE_PATTERN.search(line)
                if value is None or sensor_type is None:
                    continue
                try:
                    celsius = float(value.group(1))
                except ValueError:
                    continue
                if math.isnan(celsius):
                    continue
                # Sensors are selected by type because their names differ between vendors.
                if int(sensor_type.group(1)) in temperatures:
                    temperatures[int(sensor_type.group(1))].append(celsius)
        return {'status': int(match.group(1)),
                'skin': max(temperatures[cls.TYPE_SKIN]) if temperatures[cls.TYPE_SKIN] else None,
                'cpu': max(temperatures[cls.TYPE_CPU]) if temperatures[cls.TYPE_CPU] else None}

    def read(self, device):
        """ Returns the parsed thermal state of the device, or None if it cannot be read. """
        try:
            return self.parse(device.shell('dumpsys thermalservice'))
        except Exception as e:
            self.logger.debug('Reading thermalservice failed: %s: %s' % (e.__class__.__name__, str(e)))
            return None

    @staticmethod
    def _celsius(value):
        return 'n/a' if value is None else '%.1f C' % value

    def _screen_is_on(self, device):
        try:
            return 'mWakefulness=Awake' in device.shell('dumpsys power | grep mWakefulness=')
        except Exception as e:
            self.logger.warning('Thermal gate: reading the screen state failed: %s' % str(e))
            return False

    def _screen(self, device, keycode):
        try:
            device.shell('input keyevent %s' % keycode)
        except Exception as e:
            self.logger.warning('Thermal gate: sending %s failed: %s' % (keycode, str(e)))

    def wait(self, device, current_run, output_dir):
        """ Blocks until the device's thermal status is at most max_status or the timeout expires.

            Does nothing when the gate is disabled. Returns the row written to the CSV file, or None.
        """
        if not self.enabled:
            return None
        start = time.monotonic()
        reading = arrival = self.read(device)
        screen_checked = False
        screen_asleep = False
        try:
            while reading is not None and reading['status'] > self.max_status:
                waited = time.monotonic() - start
                if waited >= self.timeout:
                    break
                if self.screen_off and not screen_checked:
                    screen_checked = True
                    # A lit screen keeps heating the device and slows down cooling. Only a lit
                    # screen is turned off, so the run starts in the screen state it arrived in.
                    if self._screen_is_on(device):
                        self._screen(device, 'KEYCODE_SLEEP')
                        screen_asleep = True
                pause = min(self.poll_interval, self.timeout - waited)
                self.logger.info('Thermal gate: thermal status %s is above %s, resting for %d s (%d s so far)'
                                 % (reading['status'], self.max_status, pause, waited))
                time.sleep(pause)
                reading = self.read(device)
        finally:
            if screen_asleep:
                self._screen(device, 'KEYCODE_WAKEUP')
        waited = int(round(time.monotonic() - start))

        if arrival is None:
            cooled = 'unavailable'
            self.logger.warning('Thermal gate: could not read the thermal status (Android 10 or higher is required; '
                                'see the debug log for the cause), starting the run without waiting')
        elif reading is None:
            cooled = 'unavailable'
            self.logger.warning('Thermal gate: the thermal status could no longer be read after %d s, '
                                'starting the run' % waited)
        elif reading['status'] <= self.max_status:
            cooled = 'true'
            self.logger.info('Thermal gate: thermal status %s on arrival (skin %s, CPU %s), %s after waiting %d s, '
                             'starting the run' % (arrival['status'], self._celsius(arrival['skin']),
                                                   self._celsius(arrival['cpu']), reading['status'], waited))
        else:
            cooled = 'false'
            self.logger.warning('Thermal gate: thermal status still %s after %d s, starting the run anyway; '
                                'it may be affected by thermal throttling' % (reading['status'], waited))

        row = {'timestamp': time.strftime('%Y-%m-%dT%H:%M:%S'),
               'device': current_run.get('device', ''),
               'subject': current_run.get('path', ''),
               'browser': current_run.get('browser', ''),
               'run': current_run.get('runCount', ''),
               'status_on_arrival': '' if arrival is None else arrival['status'],
               'skin_temperature_on_arrival': '' if arrival is None or arrival['skin'] is None else arrival['skin'],
               'cpu_temperature_on_arrival': '' if arrival is None or arrival['cpu'] is None else arrival['cpu'],
               'seconds_waited': waited,
               'status_at_start': '' if reading is None else reading['status'],
               'cooled': cooled}
        self.write_row(output_dir, row)
        return row

    def write_row(self, output_dir, row):
        filename = op.join(output_dir, self.CSV_FILENAME)
        write_header = not op.isfile(filename) or op.getsize(filename) == 0
        with open(filename, 'a', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, self.CSV_FIELDS)
            if write_header:
                writer.writeheader()
            writer.writerow(row)

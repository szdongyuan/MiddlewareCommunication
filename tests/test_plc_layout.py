import struct
import unittest

from app.main_window import parse_config, HeartbeatMonitor, FIELDS
from app.plc_layout import SN_OFFSETS, RESULT_OFFSETS, RESULT_END
from app.plc_results import encode_station_results


class PlcLayoutTests(unittest.TestCase):
    def test_heartbeat_timeout_resets_on_change(self):
        monitor = HeartbeatMonitor()
        monitor.observe(0, 0)
        monitor.observe(1, 4)
        monitor.observe(1, 8)
        with self.assertRaises(TimeoutError):
            monitor.observe(1, 9)

    def test_connection_config_uses_project_7(self):
        cfg = {key: default for key, _, default in FIELDS}
        cfg['plc_ip'] = '127.0.0.1'
        self.assertEqual(parse_config(cfg)['db'], 2)
        self.assertEqual(SN_OFFSETS, (500, 600, 700, 800))
        self.assertEqual(RESULT_OFFSETS, (1400, 1420, 1440, 1470))
        self.assertEqual(RESULT_END, 1484)

    def test_incomplete_directions_never_count_as_complete(self):
        for bad in (None, float('nan'), 1e50, True):
            items = [dict(station=2, round_id='a', forward='OK', reverse='NG',
                          forward_spl=0., reverse_spl=bad)]
            rows, missing = encode_station_results(items, 2, 'a')
            self.assertEqual(len(missing), 3)
            self.assertEqual(struct.unpack('>hfhf', rows[1]), (1, 0., -1, -1.))

    def test_round_and_station_checks(self):
        item = dict(station=1, round_id='a')
        for bad in [[item, item], [dict(item, station=2)], [dict(item, round_id='b')]]:
            with self.assertRaises(ValueError):
                encode_station_results(bad, 1, 'a')

import ctypes
import socket
import struct
import unittest
from unittest.mock import Mock, patch

import snap7
from snap7.server import Server
from snap7.type import SrvArea

from app.plc_results import encode_station_results
from app.service.plc_connection import PlcService


class LocalPLC:
    """仅在本机随机端口提供内存 M 区和 DB1。"""
    def __enter__(self):
        self.server = Server(log=False)
        self.m = (ctypes.c_uint8 * 64)()
        self.db = (ctypes.c_uint8 * 1484)()
        self.server.register_area(SrvArea.MK, 0, self.m)
        self.server.register_area(SrvArea.DB, 1, self.db)
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            self.port = sock.getsockname()[1]
        self.server.start_to('127.0.0.1', self.port)
        return self

    def __exit__(self, *args):
        self.server.stop()
        self.server.destroy()


class PlcDataTests(unittest.TestCase):
    def setUp(self):
        server = LocalPLC()
        self.memory = server.__enter__()
        self.addCleanup(server.__exit__)
        self.plc = PlcService('127.0.0.1', 1)
        self.plc.client = snap7.client.Client()
        self.plc.client.connect('127.0.0.1', 0, 1, server.port)
        self.addCleanup(self.plc.disconnect)
        self.plc.check_layout()

    def test_shared_bit_ownership(self):
        m = self.memory.m
        m[20] = 0b11101001
        self.assertEqual({k for k, v in self.plc.read_inputs().items() if v},
                         {'FwdStart', 'ReadSnCommand'})
        m[22] = 0xb0
        self.plc.write_bit('ReadSnDone', True)
        self.assertEqual(m[22], 0xb2)
        m[22] = 0x32
        for name, mask in [('FwdDone', 1), ('TesterHeartbeat', 4), ('RevDone', 8),
                           ('AnalysisDone', 64), ('TesterStatus', 128)]:
            self.plc.write_bit(name, True)
            self.assertEqual(m[22], 0x32 | mask)
            self.plc.write_bit(name, False)
            self.assertEqual(m[22], 0x32)
        self.plc.write_bit('ReadSnDone', False)
        self.assertEqual(m[22], 0x30)
        for name in ('TestOK', 'TestNG'):
            with self.assertRaises(ValueError):
                self.plc.write_bit(name, False)

    def test_fast_reset_is_visible_once_and_heartbeats_are_not_logged(self):
        lines = []
        self.plc.signal_log = lines.append
        self.plc.logger = Mock()
        self.memory.m[20] = 0x28
        self.plc.read_inputs()
        self.plc.write_bit('ReadSnDone', True)
        # PLC 只复位请求，读码应答由上位机清零。
        self.memory.m[20] = 0x20
        self.plc.read_inputs()
        self.plc.write_bit('ReadSnDone', False)
        self.plc.read_inputs()
        self.plc.write_bit('TesterHeartbeat', True)
        self.assertIs(self.plc.tester_heartbeat, False)
        self.plc.read_inputs()
        self.assertIs(self.plc.tester_heartbeat, True)
        self.memory.m[20] = 0
        self.plc.write_bit('TesterHeartbeat', False)
        self.plc.read_inputs()
        self.assertIs(self.plc.tester_heartbeat, False)
        self.assertEqual(lines, [
            '【上位机读到】M20.3 ReadSnCommand（读码请求）0 → 1',
            '【上位机写入】M22.1 ReadSnDone（读码成功）0 → 1',
            '【上位机读到】M20.3 ReadSnCommand（读码请求）1 → 0',
            '【上位机写入】M22.1 ReadSnDone（读码成功）1 → 0',
        ])
        self.plc.logger.info.assert_not_called()

    def test_failed_write_does_not_report_success(self):
        lines = []
        self.plc.signal_log = lines.append
        with patch.object(self.plc.client, '_lib') as lib:
            lib.Cli_WriteArea.side_effect = RuntimeError('write failed')
            with self.assertRaisesRegex(RuntimeError, 'M22.1 ReadSnDone'):
                self.plc.write_bit('ReadSnDone', True)
        self.plc.read_inputs()
        self.assertFalse(lines)

    def test_string30_reads_only_current_characters_without_writing(self):
        db = self.memory.db
        db[500:532] = bytes([30, 30]) + b'A' * 30
        db[600:632] = bytes([30, 4]) + b'B234' + b'X' * 26
        self.assertEqual(self.plc.read_sns(2), ['A' * 30, 'B234', '', ''])
        db[700:704] = bytes([30, 2]) + b'Z3'
        db[800:805] = bytes([30, 3]) + b'XYZ'
        before = bytes(db)
        self.assertEqual(self.plc.read_sns(4), ['A' * 30, 'B234', 'Z3', 'XYZ'])
        self.assertEqual(bytes(db), before)

    def test_string30_rejects_invalid_header_empty_or_invalid_sn(self):
        for bad in (b'OLD', bytes([29, 1, 65]), bytes([30, 31]), bytes([30, 0]),
                    bytes([30, 1, 32]), bytes([30, 1, 0]), bytes([30, 1, 255])):
            self.memory.db[500:532] = bad.ljust(32, b'A')
            with self.subTest(data=bad), self.assertRaisesRegex(ValueError, r'工位 1 DB1\.DBB500'):
                self.plc.read_sns(1)

    def test_noncontiguous_results_preserve_every_padding_byte(self):
        memory = self.memory.db
        memory[:] = bytes([0xab]) * len(memory)
        expected = bytearray(memory)
        items = [dict(station=n, round_id='a', forward='OK', reverse='NG',
                      forward_spl=10.5 + n, reverse_spl=20.5 + n) for n in [2, 1]]
        rows, missing = encode_station_results(items, 2, 'a')
        self.assertFalse(missing)
        self.plc.write_results(rows)
        for n, base in enumerate([1400, 1420, 1440, 1470], 1):
            f, fv, r, rv = (1, 10.5 + n, 2, 20.5 + n) if n <= 2 else (-1, -1., -1, -1.)
            struct.pack_into('>hfh', expected, base, f, fv, r)
            struct.pack_into('>f', expected, base + 10, rv)
        self.assertEqual(bytes(memory), expected)

    def test_disconnected_client_is_rejected(self):
        self.plc.disconnect()
        with self.assertRaises(RuntimeError):
            self.plc.read_inputs()

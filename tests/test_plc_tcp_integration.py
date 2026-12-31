"""本机联调：真实 Snap7 服务、联调工具线程、上位机、希听 TCP 窗口，替代录音硬件。"""
import os
import sys
import tempfile
import time
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import snap7
from PyQt5.QtNetwork import QHostAddress
from PyQt5.QtWidgets import QApplication

from app.main_window import MainWindow
from tests.test_plc_data_service import LocalPLC


class TcpIntegrationTests(unittest.TestCase):
    @unittest.skipUnless(os.getenv('PLC_SIM_DIR'), '需设置模拟端路径')
    def test_simple_simulator_writes_string30_and_reads_both_headers(self):
        with patch.object(sys, 'path', [os.environ['PLC_SIM_DIR'], *sys.path]):
            import plcgetdata as plc
        client = Mock()
        for bad in ('X' * 31, '中文', 'X\n'):
            with self.assertRaises(ValueError):
                plc.write_simulated_sns(client, 1, ['A', 'B', '', bad])
        client.db_write.assert_not_called()
        codes = ['A1111', 'B' * 30, '', 'D']
        expected = [bytes([30, len(code)]) + code.encode('ascii').ljust(30, b'\x00') for code in codes]
        memory = dict(zip(plc.SN_OFFSETS, expected))
        client.db_read.side_effect = lambda db, offset, size: memory[offset][:size]
        plc.write_simulated_sns(client, 1, codes)
        self.assertEqual([call.args for call in client.db_write.call_args_list],
                         [(1, offset, data) for offset, data in zip((500, 600, 700, 800), expected)])
        memory[500] = bytes([30, 2]) + b'AB' + b'Z' * 28
        self.assertEqual(plc.read_sns(client, 1), ['AB', *codes[1:]])
        memory[500] = bytes([2]) + b'AB' + b'Z' * 28
        self.assertEqual(plc.read_sns(client, 1), ['AB', *codes[1:]])
        memory[500] = bytes([31]) + b'A' * 30
        with self.assertRaisesRegex(ValueError, '长度'):
            plc.read_sns(client, 1)

    @unittest.skipUnless(os.getenv('PLC_SIM_DIR'), '需设置模拟端路径')
    def test_simulator_waits_for_new_standby_before_sn(self):
        with patch.object(sys, 'path', [os.environ['PLC_SIM_DIR'], *sys.path]):
            from plc_gui import Worker, plc
        worker = Worker({'db': 1})
        worker.write_bit = Mock()
        bits = dict.fromkeys(plc.REQUESTS + plc.FEEDBACK, False)
        bits[plc.TESTER_STATUS] = True
        worker.handle('reset', bits)
        worker.deadline = 0
        worker.update_cycle(bits)
        worker.init_reset_at = 0
        worker.update_cycle(bits)
        worker.update_cycle(bits)
        self.assertEqual(worker.phase, '等待上位机待机 M22.7')
        bits[plc.TESTER_STATUS] = False
        worker.update_cycle(bits)
        worker.handle('sn', bits)
        self.assertIsNone(worker.pending)
        bits[plc.TESTER_STATUS] = True
        worker.update_cycle(bits)
        self.assertEqual(worker.phase, '等待读码')
        bits[plc.TESTER_STATUS] = False
        worker.handle('sn', bits)
        self.assertIsNone(worker.pending)
        for address in (plc.PLC_HEARTBEAT,) + plc.FEEDBACK:
            for value in (False, True):
                with self.assertRaises(ValueError):
                    plc.write_signal(Mock(), address, value)

    @unittest.skipUnless(os.getenv('PLC_SIM_DIR'), '需设置模拟端路径')
    def test_init_timeout_includes_pulse_and_requires_new_standby(self):
        with patch.object(sys, 'path', [os.environ['PLC_SIM_DIR'], *sys.path]):
            from plc_gui import DEFAULTS, REQUEST_TIMEOUT, Worker, plc
        self.assertEqual(REQUEST_TIMEOUT, 60)
        worker = Worker(DEFAULTS)
        worker.write_bit = Mock()
        bits = dict.fromkeys(plc.REQUESTS + plc.FEEDBACK, False)
        bits[plc.SN_DONE] = True
        with patch('plc_gui.time.monotonic', return_value=0) as clock:
            worker.handle('reset', bits)
            worker.write_bit.assert_not_called()
            clock.return_value = .5
            worker.update_cycle(bits)
            worker.write_bit.assert_called_once_with(plc.INIT, True)
            clock.return_value = 2.5
            worker.update_cycle(bits)
            worker.write_bit.assert_called_with(plc.INIT, False)
            self.assertEqual(worker.deadline, 60.5)
            clock.return_value = 60.5
            bits[plc.TESTER_STATUS] = True
            worker.update_cycle(bits)
            self.assertEqual(worker.phase, '待初始化')
            worker.handle('reset', bits)
            clock.return_value = 61
            worker.update_cycle(bits)
            worker.write_bit.assert_called_with(plc.INIT, True)
            self.assertTrue(all(c.args[0] == plc.INIT for c in worker.write_bit.call_args_list))

    @unittest.skipUnless(os.getenv('PLC_SIM_DIR'), '需设置模拟端路径')
    def test_each_timeout_ignores_late_ack_and_waits_for_manual_init(self):
        with patch.object(sys, 'path', [os.environ['PLC_SIM_DIR'], *sys.path]):
            from plc_gui import DEFAULTS, Worker, plc
        for request, response, phase in (
                (plc.READ_SN, plc.SN_DONE, '等待读码应答'),
                (None, plc.SN_DONE, '等待上位机复位 M22.1'),
                (plc.FWD_START, plc.FWD_DONE, '正转中'),
                (plc.REV_START, plc.REV_DONE, '反转中'),
                (None, plc.ANALYSIS_DONE, '等待分析'),
                (None, plc.TESTER_STATUS, '结果可读'),
                (None, plc.TESTER_STATUS, '本轮已读取')):
            with self.subTest(phase=phase), patch('plc_gui.time.monotonic', return_value=0) as clock:
                worker = Worker(DEFAULTS)
                worker.write_bit = Mock()
                worker.report = Mock()
                worker.codes = ['A', '', '', '']
                bits = dict.fromkeys(plc.REQUESTS + plc.FEEDBACK, False)
                bits[plc.SN_DONE] = phase == '等待上位机复位 M22.1'
                if request:
                    worker.request(request, phase)
                else:
                    worker.set_phase(phase, 60)
                clock.return_value = 59.9
                worker.update_cycle(bits)
                self.assertEqual(worker.phase, phase)
                clock.return_value = 60
                bits[response] = not bits[response]
                worker.update_cycle(bits)
                self.assertIsNone(worker.codes)
                self.assertIsNone(worker.pending)
                self.assertEqual(worker.phase, '待初始化')
                if request:
                    worker.write_bit.assert_called_with(request, False)
                worker.handle('reset', bits)
                clock.return_value = 60.5
                worker.update_cycle(bits)
                worker.write_bit.assert_called_with(plc.INIT, True)
                self.assertTrue(all(c.args[0] in plc.REQUESTS for c in worker.write_bit.call_args_list))

    @unittest.skipUnless(os.getenv('PLC_SIM_DIR'), '需设置模拟端路径')
    def test_reading_results_does_not_restart_standby_timer(self):
        with patch.object(sys, 'path', [os.environ['PLC_SIM_DIR'], *sys.path]):
            from plc_gui import DEFAULTS, Worker, plc
        worker = Worker(DEFAULTS)
        worker.client = Mock()
        worker.write_bit = Mock()
        bits = dict.fromkeys(plc.REQUESTS + plc.FEEDBACK, False)
        bits[plc.REV_DONE] = True
        worker.read_bits = Mock(return_value=bits)
        with patch('plc_gui.time.monotonic', return_value=0) as clock:
            worker.request(plc.REV_START, '反转中')
            clock.return_value = 40
            worker.update_cycle(bits)
            self.assertEqual(worker.deadline, 100)
            clock.return_value = 80
            bits[plc.ANALYSIS_DONE] = True
            worker.update_cycle(bits)
            self.assertEqual(worker.deadline, 140)
            clock.return_value = 110
            with patch.object(plc, 'read_sns', return_value=['A', '', '', '']), patch.object(plc, 'read_results'):
                worker.handle('read', bits)
            self.assertEqual(worker.phase, '本轮已读取')
            self.assertEqual(worker.deadline, 140)
            bits[plc.TESTER_STATUS] = True
            worker.update_cycle(bits)
            self.assertIsNone(worker.deadline)

    @unittest.skipUnless(os.getenv('PLC_SIM_DIR'), '需设置模拟端路径')
    def test_simulator_excludes_reserved_input_bits(self):
        with patch.object(sys, 'path', [os.environ['PLC_SIM_DIR'], *sys.path]):
            import plcgetdata as plc
        client = Mock()
        client.mb_read.return_value = bytes([0xc0, 0, 0])
        signals = plc.read_signals(client)
        for address in ((20, 6), (20, 7)):
            self.assertNotIn(address, signals)
            for value in (True, False):
                with self.assertRaises(ValueError):
                    plc.write_signal(client, address, value)

    @unittest.skipUnless(os.getenv('HSDK_SOURCE_DIR') and os.getenv('PLC_SIM_DIR'), '需设置希听和模拟端路径')
    def test_two_rounds_and_recovery(self):
        with patch.object(sys, 'path', [os.environ['HSDK_SOURCE_DIR'], os.environ['PLC_SIM_DIR'], *sys.path]):
            from ui.sequence.tcp_service_dialog import TcpServiceDialog
            from plc_simple import LOG, SimpleWindow, setup_logging
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name)
        setup_logging(folder)
        handler = LOG.handlers[-1]
        self.addCleanup(handler.close)
        self.addCleanup(LOG.removeHandler, handler)
        qt = QApplication.instance() or QApplication([])
        window = SimpleWindow()
        self.assertEqual(window.test_sn_btn.text(), '测试读取工位 1 SN')
        self.assertTrue(hasattr(window, 'write_btn'))
        self.assertEqual([btn.text() for btn in window.actions],
                         ['初始化', '请求读码', '正转开始', '反转开始', '读取结果'])
        sim = window.create_worker(dict(ip='127.0.0.1', mask='255.0.0.0', rack=0, slot=1,
                                        tcp_port=102, db=1, interval_ms=50))
        window.close()
        dialog = TcpServiceDialog()
        self.assertTrue(dialog.server.listen(QHostAddress.LocalHost, 0))
        calls, result, log = [], [], []

        def start(direction, rid):
            calls.append((direction, rid, dialog.active_station_sn_codes))
            return True, ''

        dialog.set_plc_controller(SimpleNamespace(plc_initialize=lambda: (True, ''),
                                                 set_tcp_service_running=Mock(),
                                                 set_plc_initializing=Mock(), plc_finishing=False,
                                                 plc_requires_initialization=lambda: False,
                                                 plc_station_count=lambda: 2, plc_start=start,
                                                 clear_plc_round=lambda: calls.append(('clear',))))
        stop = threading.Event()
        heartbeats = []

        def emit(kind, msg):
            if kind == 'heartbeat':
                heartbeats.append(msg)
            elif kind == 'log':
                log.append(msg)

        host = SimpleNamespace(stop_event=stop, logger=Mock(), emit=emit)
        cfg = dict(plc_ip='127.0.0.1', subnet_mask='255.255.255.0', db=1, interval=50,
                   a_host='127.0.0.1', a_port=dialog.server.serverPort())
        runner = threading.Thread(target=MainWindow.run_bridge, args=(host, cfg))
        sim.message.connect(log.append)
        statuses = []
        sim.status_changed.connect(statuses.append)
        sim.results_ready.connect(result.append)

        def wait_for(condition, seconds=4):
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                qt.processEvents()
                if condition():
                    return
                time.sleep(.005)
            self.fail(str((sim.phase, calls, log)))

        connect = snap7.client.Client.connect
        with LocalPLC() as server:
            def local_connect(client, ip, rack, slot, tcp_port=102):
                self.assertEqual(ip, '127.0.0.1')
                self.assertEqual((rack, slot, tcp_port), (0, 1, 102))
                return connect(client, ip, rack, slot, server.port)

            server.m[22] = 0xb0
            with patch.object(snap7.client.Client, 'connect', local_connect):
                sim.start()
                runner.start()
                try:
                    wait_for(lambda: bool(dialog._clients))
                    self.assertEqual(server.m[22] & 0xfb, 0x30)
                    sim.commands.put('reset')
                    wait_for(lambda: sim.phase == '等待读码')
                    self.assertEqual(server.m[22] & 0xfb, 0xb0)
                    for n in range(2):
                        codes = [f'SN{n}A', f'SN{n}B', '', '']
                        sim.commands.put(('write_sn', codes))
                        sim.commands.put('sn')
                        wait_for(lambda: sim.phase == '读码成功')
                        self.assertEqual(server.m[22] & 0xfb, 0x30)
                        sim.commands.put('start')
                        wait_for(lambda: len(calls) == n * 2 + 1)
                        direction, rid, actual = calls[-1]
                        self.assertEqual((direction, actual), ('forward', tuple(codes)))
                        ids = dict(request_id=rid, round_id=f'round{n}')
                        dialog.publish_result(dict(type='forward_complete', **ids))
                        wait_for(lambda: sim.phase == '正转完成')
                        sim.commands.put('reverse')
                        wait_for(lambda: len(calls) == n * 2 + 2)
                        self.assertEqual(calls[-1][:2], ('reverse', rid))
                        dialog.publish_result(dict(type='reverse_complete', **ids))
                        wait_for(lambda: sim.phase == '等待分析')
                        self.assertEqual(server.m[22] & 0xfb, 0x39)
                        self.assertFalse(server.m[20] & 2)
                        stations = [dict(station=i, round_id=ids['round_id'], forward='OK',
                                         reverse='NG', forward_spl=20. + n, reverse_spl=32.) for i in (1, 2)]
                        dialog.publish_result(dict(type='plc_results', stations=stations, **ids))
                        wait_for(lambda: sim.phase == '结果可读')
                        wait_for(lambda: server.m[22] & 0x80)
                        for i, code in enumerate(codes[:2], 1):
                            self.assertEqual(log.count(f'【希听分析结果】工位 {i}  SN={code}  |  '
                                                       f'正转 OK {20. + n} dB  |  反转 NG 32.0 dB'), 1)
                        self.assertEqual(server.m[22] & 0xfb, 0xf9)
                        sim.commands.put('read')
                        wait_for(lambda: len(result) == n + 1)
                        rows = result[-1]['stations']
                        self.assertEqual(result[-1]['sn'], codes)
                        self.assertEqual(rows[0]['forward_spl'], 20. + n)
                        self.assertEqual(rows[1]['reverse'], 'NG')
                        self.assertEqual(rows[3]['reverse'], '未测试')
                    trace = (folder / 'plc_gui.log').read_text(encoding='utf-8')
                    self.assertFalse(server.m[20] & 0x20)
                    self.assertEqual(heartbeats[:3], ['0', '1', '0'])
                    for value in (0, 1):
                        self.assertTrue(any(f'上位机心跳 {value}' in s for s in statuses))
                    self.assertNotIn('Heartbeat', trace)
                    self.assertNotIn('心跳', trace.replace('心跳只读。', ''))
                    self.assertFalse(any('Heartbeat' in text for text in log))
                    for text in ('【模拟 PLC 读到】M22.1 ReadSnDone（读码成功）0 → 1',
                                 '【模拟 PLC 读到】M22.1 ReadSnDone（读码成功）1 → 0'):
                        self.assertEqual(trace.count(text), 2)
                        self.assertEqual(sum(text in line for line in log), 2)
                    for text in ('【上位机写入】M22.1 ReadSnDone（读码成功）0 → 1',
                                 '【上位机写入】M22.1 ReadSnDone（读码成功）1 → 0'):
                        self.assertEqual(log.count(text), 2)
                    # 采集中重新初始化，只发送一次初始化请求，希听负责清理旧任务。
                    sim.commands.put('sn')
                    wait_for(lambda: sim.phase == '读码成功')
                    sim.commands.put('start')
                    wait_for(lambda: len(calls) == 5)
                    self.assertEqual(calls[-1][0], 'forward')
                    before = len(log)
                    sim.commands.put('reset')
                    wait_for(lambda: calls[-1] == ('clear',))
                    wait_for(lambda: sim.phase == '等待读码' and
                             any('等待 M20.3 读码' in line for line in log[before:]))
                    self.assertEqual([line for line in log[before:] if line.startswith('发送希听指令')],
                                     ['发送希听指令：initialize'])
                    self.assertEqual(server.m[20] & 0x0f, 0)
                    self.assertEqual(server.m[22] & 0xfb, 0xb0)
                    self.assertIsNone(sim.codes)

                    # 简版超时后撤销请求，等待手动初始化。
                    sim.commands.put('sn')
                    wait_for(lambda: sim.phase == '读码成功')
                    sim.commands.put('start')
                    wait_for(lambda: calls[-1][0] == 'forward')
                    expired_id = calls[-1][1]
                    before = len(log)
                    old_db = bytes(server.db)
                    sim.deadline = time.monotonic() - 1
                    wait_for(lambda: sim.phase == '待初始化')
                    self.assertFalse(server.m[20] & 1)
                    self.assertNotIn('发送希听指令：initialize', log[before:])
                    sim.commands.put('reset')
                    wait_for(lambda: calls[-1] == ('clear',))
                    dialog.publish_result(dict(type='forward_complete', request_id=expired_id, round_id='late'))
                    wait_for(lambda: sim.phase == '等待读码')
                    self.assertEqual(sum('【超时】' in line for line in log[before:]), 1)
                    self.assertTrue(any('模拟取走' in line for line in log[before:]))
                    self.assertEqual(log[before:].count('发送希听指令：initialize'), 1)
                    self.assertEqual(bytes(server.db), old_db)
                    self.assertEqual(server.m[20] & 0x0f, 0)
                    self.assertEqual(server.m[22] & 0xfb, 0xb0)
                    self.assertIsNone(sim.codes)
                    self.assertEqual(len(result), 2)
                    self.assertFalse(server.m[20] & 0x20)
                    self.assertGreater(len(heartbeats), 10)
                    self.assertTrue(runner.is_alive())
                    host.logger.exception.assert_not_called()
                finally:
                    stop.set()
                    sim.running = False
                    runner.join(3)
                    sim.wait(3000)
                    qt.processEvents()
                    dialog.stop_service()
                    qt.processEvents()

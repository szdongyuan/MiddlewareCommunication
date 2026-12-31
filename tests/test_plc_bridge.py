"""在本机套接字上测试桥接线程，不访问外部设备。"""
import json
import socket
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.main_window import MainWindow
from app.plc_layout import INPUT_BITS


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.stop = threading.Event()
        self.host = SimpleNamespace(stop_event=self.stop, logger=Mock(), emit=Mock())
        self.io = Mock()
        self.io.tester_heartbeat = False
        self.bits = dict.fromkeys(INPUT_BITS, False)
        self.bits['InitCommand'] = True
        self.io.read_inputs.side_effect = lambda: dict(self.bits)
        self.io.read_sns.return_value = ['SN1', '', '', '']
        self.client, self.peer = socket.socketpair()
        self.peer.settimeout(3)
        self.stream = self.peer.makefile('rb')
        self.config = dict(plc_ip='127.0.0.1', subnet_mask='255.255.255.0', db=1,
                           a_host='localhost', a_port=9000, interval=10)
        self.worker = threading.Thread(target=MainWindow.run_bridge, args=(self.host, self.config))
        for mock in (patch('app.main_window.PlcService', return_value=self.io),
                     patch('app.main_window.socket.create_connection', return_value=self.client)):
            mock.start()
            self.addCleanup(mock.stop)
        self.worker.start()

    def tearDown(self):
        self.stop.set()
        self.worker.join(timeout=3)
        self.stream.close()
        self.peer.close()
        self.assertFalse(self.worker.is_alive())

    def recv(self, kind):
        command = json.loads(self.stream.readline())
        self.assertEqual(command['type'], kind)
        return command['request_id']

    def send(self, kind, rid, **fields):
        self.peer.sendall((json.dumps(dict(type=kind, request_id=rid, **fields)) + '\n').encode())

    def wait_bit(self, name, count=1, value=True):
        for _ in range(150):
            if sum(call.args == (name, value) for call in self.io.write_bit.call_args_list) >= count:
                return
            self.stop.wait(.01)
        self.fail(str(self.host.emit.call_args_list))

    def test_rejected_init_keeps_heartbeat_and_can_restart(self):
        rid = self.recv('initialize')
        self.bits['InitCommand'] = False
        self.send('plc_ack', rid, command='initialize', success=False, message='未就绪')
        self.stop.wait(.55)
        self.io.write_bit.assert_any_call('TesterHeartbeat', False)
        self.bits['InitCommand'] = True
        next_id = self.recv('initialize')
        self.assertNotEqual(rid, next_id)
        self.bits['InitCommand'] = False
        self.send('plc_ack', next_id, command='initialize', success=True, station_count=1)
        self.wait_bit('TesterStatus')
        self.bits['ReadSnCommand'] = True
        self.wait_bit('ReadSnDone')
        self.host.logger.exception.assert_not_called()

    def test_coalesced_messages_publish_in_order(self):
        rid = self.recv('initialize')
        self.bits['InitCommand'] = False
        self.send('plc_ack', rid, command='initialize', success=True, station_count=1)
        self.wait_bit('TesterStatus')
        self.bits['ReadSnCommand'] = True
        self.wait_bit('ReadSnDone')
        self.bits['ReadSnCommand'] = False
        self.wait_bit('ReadSnDone', count=2, value=False)
        self.bits['FwdStart'] = True
        rid = self.recv('start_forward')
        self.send('forward_complete', rid, round_id='r')
        self.wait_bit('FwdDone')
        self.bits.update(FwdStart=False, RevStart=True)
        self.assertEqual(self.recv('start_reverse'), rid)
        item = dict(station=1, forward='OK', reverse='NG', forward_spl=35., reverse_spl=40., round_id='r')
        messages = [dict(type='reverse_complete', request_id=rid, round_id='r'),
                    dict(type='plc_results', request_id=rid, round_id='r', stations=[item])]
        self.peer.sendall(b''.join((json.dumps(m) + '\n').encode() for m in messages))
        self.wait_bit('AnalysisDone')
        self.bits['RevStart'] = False
        self.wait_bit('TesterStatus', 2)
        writes = [call.args[0] if call[0] == 'write_bit' else 'data'
                  for call in self.io.method_calls if call[0] == 'write_results'
                  or (call[0] == 'write_bit' and call.args[1] and call.args[0] != 'TesterHeartbeat')]
        self.assertEqual(writes, ['TesterStatus', 'ReadSnDone', 'FwdDone', 'RevDone', 'data',
                                  'AnalysisDone', 'TesterStatus'])
        self.host.logger.exception.assert_not_called()

    def test_disconnect_clears_standby(self):
        rid = self.recv('initialize')
        self.bits['InitCommand'] = False
        self.send('plc_ack', rid, command='initialize', success=True, station_count=1)
        self.wait_bit('TesterStatus')
        self.stop.set()
        self.worker.join(timeout=3)
        statuses = [c.args[1] for c in self.io.write_bit.call_args_list if c.args[0] == 'TesterStatus']
        self.assertEqual(statuses, [False, False, True, False])

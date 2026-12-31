import unittest
from unittest.mock import Mock, call, patch

from app.plc_layout import INPUT_BITS
from app.plc_workflow import PlcWorkflow


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.signals = dict.fromkeys(INPUT_BITS, False)
        self.plc = Mock()
        self.plc.read_inputs.side_effect = lambda: dict(self.signals)
        self.plc.read_sns.return_value = ['S1', '', '', '']
        self.send = Mock()
        self.flow = PlcWorkflow(self.plc, self.send, Mock())
        self.station = dict(station=1, round_id='r', forward='OK', reverse='NG',
                            forward_spl=35., reverse_spl=50.)

    def poll(self, **changes):
        self.signals.update(changes)
        self.flow.check_plc_signals(dict(self.signals))

    def reply(self, kind, **fields):
        self.flow.receive({'type': kind, 'request_id': self.flow.request_id, 'round_id': 'r', **fields})

    def init(self):
        self.poll(InitCommand=True)
        self.reply('plc_ack', command='initialize', success=True, station_count=1)
        self.poll(InitCommand=False)
        self.assertEqual(self.flow.phase, 'ready')

    def start(self):
        self.init()
        self.poll(ReadSnCommand=True)
        self.poll(ReadSnCommand=False)
        self.poll(FwdStart=True)
        self.assertEqual(self.flow.phase, 'forward')

    def reverse(self):
        self.start()
        self.reply('forward_complete')
        self.poll(FwdStart=False, RevStart=True)
        self.reply('reverse_complete')
        self.poll(RevStart=False)
        self.assertEqual(self.flow.phase, 'analysis')

    def test_standby_requires_ack_and_init_reset(self):
        self.poll(InitCommand=True)
        self.assertEqual(self.plc.write_bit.call_args_list[0], call('TesterStatus', False))
        self.plc.write_bit.assert_any_call('ReadSnDone', False)
        self.reply('plc_ack', command='initialize', success=True, station_count=1)
        self.poll()
        self.assertNotIn(call('TesterStatus', True), self.plc.write_bit.call_args_list)
        self.poll(InitCommand=False)
        self.poll()
        self.assertEqual(self.plc.write_bit.call_args_list.count(call('TesterStatus', True)), 1)
        self.plc.reset_mock()
        self.poll(ReadSnCommand=True)
        self.assertEqual(self.plc.method_calls[:2], [call.write_bit('TesterStatus', False), call.read_sns(1)])
        self.plc.write_bit.assert_called_with('ReadSnDone', True)

    def test_early_read_requires_new_edge_after_standby(self):
        self.poll(InitCommand=True)
        self.poll(ReadSnCommand=True)
        self.poll()
        self.send.assert_called_once()
        self.plc.read_sns.assert_not_called()
        self.poll(InitCommand=False)
        self.plc.read_sns.assert_not_called()
        self.reply('plc_ack', command='initialize', success=True, station_count=1)
        self.poll()
        self.poll()
        self.plc.write_bit.assert_called_with('TesterStatus', True)
        self.plc.read_sns.assert_not_called()
        self.poll(ReadSnCommand=False)
        self.poll(ReadSnCommand=True)
        self.plc.read_sns.assert_called_once_with(1)
        self.plc.write_bit.assert_called_with('ReadSnDone', True)
        self.poll(ReadSnCommand=False)
        self.plc.write_bit.assert_called_with('ReadSnDone', False)
        self.poll(FwdStart=True)
        self.poll()
        self.assertEqual(self.send.call_count, 2)
        self.send.assert_called_with('start_forward', self.flow.request_id, sn_codes=['S1', '', '', ''])

    def test_sn_ack_held_until_request_reset_and_only_cleared_once(self):
        self.init()
        self.plc.reset_mock()
        self.poll(ReadSnCommand=True)
        self.poll()
        self.poll(FwdStart=True)
        self.send.assert_called_once()
        self.plc.read_sns.assert_called_once_with(1)
        self.plc.write_bit.assert_called_with('ReadSnDone', True)
        self.poll(ReadSnCommand=False)
        self.poll()
        self.send.assert_called_once()
        self.assertEqual(self.plc.write_bit.call_args_list, [
            call('TesterStatus', False), call('ReadSnDone', True), call('ReadSnDone', False)])
        self.poll(FwdStart=False)
        self.poll(FwdStart=True)
        self.assertEqual(self.flow.phase, 'forward')

    def test_init_while_sn_ack_high_discards_sn_and_clears_ack(self):
        self.init()
        self.poll(ReadSnCommand=True)
        self.plc.reset_mock()
        self.poll(InitCommand=True, ReadSnCommand=False)
        self.poll()
        self.assertIsNone(self.flow.codes)
        self.assertEqual(self.flow.phase, 'initializing')
        self.assertEqual(self.plc.write_bit.call_args_list.count(call('ReadSnDone', False)), 1)
        self.send.assert_called_with('initialize', self.flow.request_id)

    def test_no_start_before_sn_or_out_of_order(self):
        self.init()
        self.poll(FwdStart=True, RevStart=True)
        self.assertEqual(self.flow.phase, 'ready')
        self.send.assert_called_once()

    def test_cancel_early_read_before_init_reply(self):
        self.poll(InitCommand=True)
        self.poll(InitCommand=False, ReadSnCommand=True)
        self.poll(ReadSnCommand=False)
        self.reply('plc_ack', command='initialize', success=True, station_count=1)
        self.poll()
        self.plc.read_sns.assert_not_called()
        self.assertEqual(self.flow.phase, 'ready')

    def test_cancel_during_read_does_not_leave_stale_ack(self):
        self.init()
        self.plc.write_bit.reset_mock()
        self.plc.read_sns.side_effect = lambda count: self.signals.update(ReadSnCommand=False)
        self.poll(ReadSnCommand=True)
        self.plc.write_bit.assert_called_once_with('TesterStatus', False)
        self.assertEqual(self.flow.phase, 'interrupted')

    def test_invalid_sn_requires_reinit(self):
        self.init()
        self.plc.read_sns.side_effect = ValueError('SN')
        self.plc.write_bit.reset_mock()
        self.poll(ReadSnCommand=True)
        self.poll(ReadSnCommand=False, FwdStart=True)
        self.assertEqual(self.flow.phase, 'interrupted')
        self.plc.write_bit.assert_called_once_with('TesterStatus', False)

    def test_reinit_during_analysis_discards_previous_results(self):
        self.reverse()
        rid = self.flow.request_id
        self.poll(InitCommand=True)
        self.flow.log.reset_mock()
        self.reply('plc_results', request_id=rid, stations=[self.station])
        self.plc.write_results.assert_not_called()
        self.flow.log.assert_not_called()
        self.assertEqual(self.flow.phase, 'initializing')

    def test_log_results_once_in_station_order_with_current_sn(self):
        self.reverse()
        self.flow.station_count = 2
        self.flow.codes = ['A111', 'B222', '', '']
        stations = [dict(self.station, station=2, forward='NG', forward_spl=42.123456),
                    self.station]
        self.flow.log.reset_mock()
        self.reply('plc_results', stations=stations)
        self.reply('plc_results', stations=stations)
        self.assertEqual(self.flow.log.call_args_list, [
            call('【希听分析结果】工位 1  SN=A111  |  正转 OK 35.0 dB  |  反转 NG 50.0 dB'),
            call('【希听分析结果】工位 2  SN=B222  |  正转 NG 42.123456 dB  |  反转 NG 50.0 dB'),
            call('16 个字段已写入，等待 PLC 读取结果和下一轮读码'),
        ])

    def test_standby_after_results_waits_for_reverse_reset(self):
        self.reverse()
        self.poll(RevStart=True)
        self.reply('plc_results', stations=[self.station])
        self.poll()
        self.plc.write_bit.assert_called_with('AnalysisDone', True)
        self.poll(RevStart=False)
        self.plc.write_bit.assert_called_with('TesterStatus', True)
        self.poll(ReadSnCommand=True)
        self.assertEqual(self.plc.write_bit.call_args_list[-5:], [
            call('TesterStatus', False), call('AnalysisDone', False),
            call('FwdDone', False), call('RevDone', False), call('ReadSnDone', True)])

    def test_rejected_or_stale_init_cannot_publish_standby(self):
        self.poll(InitCommand=True)
        old_id = self.flow.request_id
        self.poll(InitCommand=False)
        self.poll(InitCommand=True)
        self.poll(InitCommand=False)
        self.reply('plc_ack', command='initialize', request_id=old_id, success=True, station_count=2)
        self.poll()
        self.reply('plc_ack', command='initialize', success=False)
        self.poll()
        self.assertNotIn(call('TesterStatus', True), self.plc.write_bit.call_args_list)

    def test_init_during_acquisition_ignores_late_message(self):
        self.start()
        rid = self.flow.request_id
        self.poll(FwdStart=False, InitCommand=True)
        self.assertEqual([c.args[0] for c in self.send.call_args_list],
                         ['initialize', 'start_forward', 'initialize'])
        self.assertNotEqual(self.flow.request_id, rid)
        self.reply('forward_complete', request_id=rid)
        self.assertEqual(self.flow.phase, 'initializing')

    def test_wrong_round_ignored_and_missing_reverse_signal_rejected(self):
        self.start()
        self.reply('forward_complete')
        self.poll(FwdStart=False, RevStart=True)
        self.reply('reverse_complete', round_id='other')
        self.assertEqual(self.flow.phase, 'reverse')
        self.reply('plc_results', stations=[self.station])
        self.assertEqual(self.flow.phase, 'interrupted')
        self.plc.write_results.assert_not_called()

    def test_missing_result_or_plc_error_does_not_publish(self):
        self.reverse()
        self.reply('plc_error', stations=[dict(self.station, reverse=None)], message='失败')
        self.flow.log.assert_any_call('【希听分析结果】工位 1  SN=S1  |  正转 OK 35.0 dB  |  反转 结果缺失或无效')
        self.plc.write_results.assert_called_once()
        self.plc.write_bit.assert_called_with('RevDone', True)
        self.assertEqual(self.flow.phase, 'interrupted')

    def test_reinit_during_result_write_blocks_done(self):
        self.reverse()
        self.plc.write_results.side_effect = lambda rows: self.signals.update(InitCommand=True)
        self.reply('plc_results', stations=[self.station])
        self.assertEqual(self.flow.phase, 'initializing')
        self.assertFalse(any(c.args == ('AnalysisDone', True) for c in self.plc.write_bit.call_args_list))

    def test_result_write_error_does_not_publish(self):
        self.reverse()
        self.plc.write_results.side_effect = RuntimeError('DB')
        with self.assertRaises(RuntimeError):
            self.reply('plc_results', stations=[self.station])
        self.plc.write_bit.assert_called_with('RevDone', True)

    def test_analysis_timeout(self):
        self.reverse()
        with patch('app.plc_workflow.time.monotonic', return_value=self.flow.deadline + 1):
            self.poll()
        self.assertEqual(self.flow.phase, 'interrupted')
        self.plc.write_bit.assert_called_with('RevDone', True)

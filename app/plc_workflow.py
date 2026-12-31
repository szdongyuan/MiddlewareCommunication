"""华时项目的单轮流程。PLC 轮询和 TCP 回复由同一个通信线程顺序处理。"""
import time
import uuid

from app.plc_results import encode_station_results, format_station_results

TIMEOUT = 120


class PlcWorkflow:
    def __init__(self, plc, send, log):
        """保存通信接口，连接后等待 PLC 初始化。"""
        self.plc, self.send, self.log = plc, send, log
        self.inputs = {}
        self.phase = 'uninitialized'
        self.deadline = None
        self.station_count = None
        self.codes = None
        self.request_id = None
        self.round_id = None

    def _command(self, action, **fields):
        """发送本次任务的指令，等待希听返回对应的完成通知。"""
        self.send(action, self.request_id, **fields)
        self.deadline = time.monotonic() + TIMEOUT

    def _clear_done(self):
        """仅复位上位机维护的三个完成位，先撤销结果可读信号。"""
        for name in ('AnalysisDone', 'FwdDone', 'RevDone'):
            self.plc.write_bit(name, False)

    def interrupt(self, reason):
        """丢弃本轮任务，已发出的完成信号保留到重新初始化。"""
        self.phase = 'interrupted'
        self.request_id = self.round_id = self.codes = self.station_count = None
        self.deadline = None
        self.log(reason + '，本轮已中止，等待 PLC 重新发送初始化指令 M20.2')

    def _initialize(self):
        """使用新任务编号初始化，希听负责清理上轮采集。"""
        self.plc.write_bit('TesterStatus', False)
        self.phase = 'initializing'
        self.request_id = uuid.uuid4().hex
        self.round_id = self.codes = self.station_count = None
        self._clear_done()
        self.plc.write_bit('ReadSnDone', False)
        self._command('initialize')

    def _can_publish(self, *, reading_sn=False):
        """慢操作结束后再次检查初始化请求，避免发送过期的完成信号。"""
        signals = self.plc.read_inputs()
        if signals['InitCommand']:
            self.check_plc_signals(signals)
            return False
        if reading_sn and not signals['ReadSnCommand']:
            self.interrupt('PLC 已撤销读码请求，未发送读码成功信号')
            return False
        return True

    def _read_codes(self):
        """接受读码请求即退出待机，所有参测工位的 SN 有效后再置 M22.1。"""
        self.plc.write_bit('TesterStatus', False)
        if self.round_id is not None:
            self._clear_done()
        self.request_id = self.round_id = self.codes = None
        try:
            codes = self.plc.read_sns(self.station_count)
        except ValueError as exc:
            self.interrupt(f'读码失败，{exc}')
            return
        if self._can_publish(reading_sn=True):
            self.codes = codes
            self.plc.write_bit('ReadSnDone', True)
            self.phase = 'await_sn_reset'
            self.log('本轮 SN 已保存，等待 PLC 复位 M20.3')

    def check_plc_signals(self, signals):
        """每次读取 MB20 后，依次检查初始化、读码和测试指令。"""
        previous, self.inputs = self.inputs, signals
        rising = {name for name, value in signals.items() if value and not previous.get(name)}
        if 'InitCommand' in rising:
            self._initialize()
        if self.deadline is not None and time.monotonic() >= self.deadline:
            self.interrupt('等待希听回复超时')
            return

        # 只接收待机后新发出的读码请求，避免沿用上一轮的高电平。
        if 'ReadSnCommand' in rising and self.phase != 'ready':
            self.log('尚未待机，请等待 M22.7 = 1 后重新发送 M20.3')
        if signals['InitCommand']:
            return
        if self.phase == 'await_sn_reset':
            # PLC 撤销请求后只复位一次，握手完成后才接受新的正转指令。
            if not signals['ReadSnCommand']:
                self.plc.write_bit('ReadSnDone', False)
                self.phase = 'await_forward'
                self.log('读码握手完成，等待正转')
            return
        starts_reset = not signals['FwdStart'] and not signals['RevStart']
        initialized = self.phase == 'initializing' and self.station_count is not None
        if (initialized or self.phase == 'complete') and starts_reset:
            self.plc.write_bit('TesterStatus', True)
            self.phase = 'ready'
            self.request_id = None
            self.log(f'初始化成功，已配置 {self.station_count} 个工位，等待 M20.3 读码'
                     if initialized else '已待机，等待下一轮 M20.3 读码')
            return

        if self.phase == 'ready' and 'ReadSnCommand' in rising and starts_reset:
            self._read_codes()
        elif (self.phase == 'await_forward' and 'FwdStart' in rising
              and not signals['ReadSnCommand'] and not signals['RevStart']):
            self.phase = 'forward'
            self.request_id = uuid.uuid4().hex
            self._command('start_forward', sn_codes=self.codes)
        elif self.phase == 'await_reverse' and 'RevStart' in rising and not signals['FwdStart']:
            self.phase = 'reverse'
            self._command('start_reverse')

    def _save_results(self, message):
        """在 M22.3 之后写入各工位数据，全部成功后才发布 M22.6。"""
        stations = message.get('stations')
        try:
            rows, missing = encode_station_results(stations, self.station_count, self.round_id)
        except ValueError as exc:
            self.interrupt(str(exc))
            return
        if not self._can_publish():
            return
        for line in format_station_results(stations, self.codes, self.station_count):
            self.log(line)
        self.plc.write_results(rows)
        if not self._can_publish():
            return
        if missing or message['type'] == 'plc_error':
            self.interrupt(message.get('message') or '缺少结果：' + '、'.join(missing))
            return
        self.plc.write_bit('AnalysisDone', True)
        self.phase = 'complete'
        self.deadline = None
        self.log('16 个字段已写入，等待 PLC 读取结果和下一轮读码')

    def receive(self, message):
        """仅接受当前任务和当前阶段的希听反馈。"""
        if not self.request_id or message.get('request_id') != self.request_id or self.phase == 'complete':
            return
        kind = message.get('type')
        if kind == 'plc_ack':
            expected = {'initializing': 'initialize', 'forward': 'start_forward', 'reverse': 'start_reverse'}
            if self.phase not in expected or message.get('command') != expected[self.phase]:
                return
            if message.get('success') is not True:
                self.interrupt(message.get('message') or '希听拒绝指令')
            elif self.phase == 'initializing':
                count = message.get('station_count')
                if type(count) is not int or not 1 <= count <= 4:
                    self.interrupt('希听返回的工位数量无效')
                    return
                self.station_count = count
                self.deadline = None
                self.log('希听初始化成功，等待确认 PLC 指令已复位')
            return

        if kind == 'plc_error' and not (self.phase == 'analysis' and 'stations' in message):
            self.interrupt(message.get('message') or '希听测试失败')
            return
        if kind == 'forward_complete' and self.phase == 'forward':
            rid = message.get('round_id')
            if not isinstance(rid, str) or not rid:
                self.interrupt('希听未返回正转轮次编号')
                return
            if self._can_publish():
                self.round_id = rid
                self.plc.write_bit('FwdDone', True)
                self.phase = 'await_reverse'
                self.deadline = None
                self.log('等待 PLC 换向并启动反转')
        elif self.round_id and message.get('round_id') == self.round_id:
            if kind == 'reverse_complete' and self.phase == 'reverse':
                if self._can_publish():
                    self.plc.write_bit('RevDone', True)
                    self.phase = 'analysis'
                    self.deadline = time.monotonic() + TIMEOUT
                    self.log('等待希听返回分析结果')
            elif kind in ('plc_results', 'plc_error') and self.phase == 'analysis':
                self._save_results(message)
            elif kind == 'plc_results' and self.phase == 'reverse':
                self.interrupt('缺少反转采集完成通知，请检查希听版本')

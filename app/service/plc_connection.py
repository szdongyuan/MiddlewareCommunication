"""西门子 S7 PLC 连接和数据读写。"""
import ctypes

import snap7
from snap7.error import check_error
from snap7.type import Area, WordLen

from app.service.log_manager import LogManager
from app.plc_layout import (INPUT_BITS, OUTPUT_BITS, RESULT_END, RESULT_OFFSETS,
                            SIGNAL_LABELS, SN_CAPACITY, SN_OFFSETS, SN_SIZE)


class PlcService:
    """由调用方在线程内依次使用；断线或读写错误交由调用方处理。"""

    def __init__(self, ip, db_number):
        """保存 PLC 连接参数。"""
        self.ip = ip
        self.db_number = db_number
        self.client = None
        self.logger = LogManager.set_log_handler('core')
        self.signal_log = self.logger.info
        self._last_bits = {}
        self.tester_heartbeat = None

    def connect(self):
        """连接 PLC 并创建通信客户端。"""
        if self.client is not None:
            return
        # 与华石电科联调简版一致，使用 Snap7 默认连接类型。
        self.logger.info('连接 PLC: ip=%s rack=0 slot=1 port=102 DB%s', self.ip, self.db_number)
        client = snap7.client.Client()
        try:
            client.connect(self.ip, 0, 1, 102)
        except Exception as exc:
            client.destroy()
            if 'unreachable peer' in str(exc).lower():
                raise ConnectionError(f'无法连接 PLC {self.ip}:102，请检查网线、IP 和 S7 服务（{exc}）') from exc
            raise
        self.client = client
        self._last_bits.clear()
        self.logger.info('PLC 连接成功: %s', self.ip)

    def disconnect(self):
        """断开 PLC 并释放通信客户端。"""
        client, self.client = self.client, None
        if client is not None:
            try:
                client.disconnect()
                self.logger.info('PLC 已断开: %s', self.ip)
            except Exception:
                self.logger.exception('PLC 断开失败: %s', self.ip)
                raise
            finally:
                client.destroy()

    def _connected_client(self):
        """取得已连接的客户端。"""
        if self.client is None:
            raise RuntimeError('PLC 尚未连接')
        return self.client

    def check_layout(self):
        """首次写信号前确认 M 区和 DB 末地址可读。"""
        self.read_inputs()
        if len(self._connected_client().db_read(self.db_number, RESULT_END - 1, 1)) != 1:
            raise ValueError(f'DB{self.db_number} 长度不足，需要 {RESULT_END} 字节')

    def _record_bit(self, name, address, value, *, written=False):
        """只记录非心跳信号的变化，相同值不重复记录。"""
        if name == 'TesterHeartbeat':
            return
        old = self._last_bits.get(name)
        self._last_bits[name] = value
        if old == value or (old is None and not value and not written):
            return
        byte, bit = address
        source = '上位机写入' if written else '上位机读到'
        if old is None:
            change = f'= {int(value)}' + ('' if written else '（连接时初值）')
        else:
            change = f'{int(old)} → {int(value)}'
        text = f'【{source}】M{byte}.{bit} {name}（{SIGNAL_LABELS[name]}）{change}'
        self.signal_log(text)

    def read_inputs(self):
        """同一次读取 MB20 和 MB22，记录双方信号，只把 PLC 输入交给流程。"""
        data = self._connected_client().mb_read(20, 3)
        if len(data) != 3:
            raise ValueError('MB20 至 MB22 读取长度错误')
        inputs = {}
        for signals in (INPUT_BITS, OUTPUT_BITS):
            for name, (byte, bit) in signals.items():
                value = bool(data[byte - 20] & (1 << bit))
                if name == 'TesterHeartbeat':
                    self.tester_heartbeat = value
                self._record_bit(name, (byte, bit), value)
                if name in INPUT_BITS:
                    inputs[name] = value
        return inputs

    def read_sns(self, count):
        """读取已配置工位的 S7-1200 STRING[30]，未参测工位在 TCP 报文中留空。"""
        if not 1 <= count <= 4:
            raise ValueError('工位数应为 1 至 4')
        codes = [''] * 4
        for index, offset in enumerate(SN_OFFSETS[:count]):
            data = self._connected_client().db_read(self.db_number, offset, SN_SIZE)
            if len(data) != SN_SIZE:
                raise ValueError(f'工位 {index + 1} 的 SN 读取长度错误')
            capacity, length = data[:2]
            field = f'工位 {index + 1} DB{self.db_number}.DBB{offset}'
            if capacity != SN_CAPACITY or length > SN_CAPACITY:
                raise ValueError(f'{field} 的 STRING[30] 长度头无效，最大长度 {capacity}，实际长度 {length}')
            # 短码覆盖长码时，实际长度以后的字节可能仍有旧数据。
            raw = bytes(data[2:2 + length])
            if not raw.strip() or not all(32 <= ch <= 126 for ch in raw):
                raise ValueError(f'{field} 的 SN 为空或含非可打印 ASCII 字符')
            codes[index] = raw.decode('ascii').strip()
        return codes

    def write_bit(self, name, value):
        """只写指定的上位机反馈位，保留同一字节的其他信号。"""
        if name not in OUTPUT_BITS or type(value) is not bool:
            raise ValueError(f'禁止写入 {name} = {value}')
        client = self._connected_client()
        byte, bit = OUTPUT_BITS[name]
        payload = ctypes.c_uint8(value)
        try:
            check_error(client._lib.Cli_WriteArea(client._s7_client, Area.MK, 0, byte * 8 + bit,
                                                  1, WordLen.Bit, ctypes.byref(payload)))
        except RuntimeError as exc:
            raise RuntimeError(f'M{byte}.{bit} {name} 写入 {int(value)} 失败，{exc}') from exc
        self._record_bit(name, (byte, bit), value, written=True)

    def write_results(self, rows):
        """按工位写前 8 字节和最后 4 字节，避开所有占位字段。"""
        if len(rows) != 4 or any(len(row) != 12 for row in rows):
            raise ValueError('需要四个工位的 16 个结果字段')
        client = self._connected_client()
        for offset, row in zip(RESULT_OFFSETS, rows):
            client.db_write(self.db_number, offset, bytearray(row[:8]))
            client.db_write(self.db_number, offset + 10, bytearray(row[8:]))

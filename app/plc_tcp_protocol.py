"""PLC 桥与检测软件之间的换行 JSON 消息校验。"""
import json

MAX_LINE = 4096
COMMANDS = frozenset(('initialize', 'start_forward', 'start_reverse'))


def encode_command(kind, request_id, **fields):
    """校验并编码发给希听的指令。"""
    if kind not in COMMANDS or not isinstance(request_id, str) or not request_id:
        raise ValueError('无效的指令或请求标识')
    message = {'type': kind, 'request_id': request_id, **fields}
    if kind == 'start_forward':
        codes = message.get('sn_codes')
        if not isinstance(codes, list) or len(codes) != 4 or not all(isinstance(x, str) for x in codes):
            raise ValueError('需要四个工位 SN')
    data = json.dumps(message, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    if len(data) > MAX_LINE:
        raise ValueError('指令过长')
    return data + b'\n'


class JsonLines:
    def __init__(self):
        """初始化接收缓冲区。"""
        self.buffer = bytearray()

    def feed(self, chunk):
        """解析接收到的换行 JSON 消息。"""
        self.buffer.extend(chunk)
        messages = []
        while b'\n' in self.buffer:
            line, _, remainder = self.buffer.partition(b'\n')
            self.buffer[:] = remainder
            if len(line) > MAX_LINE:
                raise ValueError('消息过长')
            message = json.loads(line.decode('utf-8'))
            if not isinstance(message, dict):
                raise ValueError('消息必须是对象')
            messages.append(message)
        if len(self.buffer) > MAX_LINE:
            raise ValueError('消息过长')
        return messages

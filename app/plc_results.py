"""按希听的判定编码各工位的结果，不计算总判定。"""
import struct

DIRECTIONS = (('forward', '正转'), ('reverse', '反转'))


def _valid_direction(verdict, value):
    """日志和 PLC 写入共用同一套判定及 REAL 数值检查。"""
    return (verdict in ('OK', 'NG') and type(value) in (float, int)
            and -3.4028234663852886e38 <= value <= 3.4028234663852886e38)


def format_station_results(stations, codes, station_count):
    """按工位匹配本轮 SN，显示希听返回的原始声压级。"""
    indexed = {item['station']: item for item in stations}
    for number in range(1, station_count + 1):
        item = indexed.get(number, {})
        parts = [f'【希听分析结果】工位 {number}  SN={codes[number - 1]}']
        for direction, label in DIRECTIONS:
            verdict, value = item.get(direction), item.get(direction + '_spl')
            result = f'{verdict} {value} dB' if _valid_direction(verdict, value) else '结果缺失或无效'
            parts.append(f'{label} {result}')
        yield '  |  '.join(parts)


def encode_station_results(stations, station_count, round_id):
    """返回四行紧凑数据和缺项清单。未参测工位填 -1，不算缺项。"""
    if type(station_count) is not int or not 1 <= station_count <= 4:
        raise ValueError('工位数量必须为 1 至 4')
    if not isinstance(stations, list) or not round_id:
        raise ValueError('缺少工位列表或轮次编号')
    indexed = {}
    for item in stations:
        if not isinstance(item, dict) or item.get('round_id') != round_id:
            raise ValueError('工位结果与本轮编号不一致')
        number = item.get('station')
        if type(number) is not int or not 1 <= number <= station_count or number in indexed:
            raise ValueError('工位编号无效或重复')
        indexed[number] = item

    rows, missing = [], []
    for number in range(1, 5):
        item = indexed.get(number, {})
        row = bytearray()
        for direction, label in DIRECTIONS:
            verdict, value = item.get(direction), item.get(direction + '_spl')
            if _valid_direction(verdict, value):
                field = struct.pack('>hf', 1 if verdict == 'OK' else 2, value)
            else:
                field = struct.pack('>hf', -1, -1.0)
                if number <= station_count:
                    missing.append(f'工位 {number} {label}')
            row.extend(field)
        rows.append(row)
    return rows, missing

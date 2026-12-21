"""项目7的 M 区信号和标准数据块 PlcData [DB2]。"""

INPUT_BITS = {
    'FwdStart': (20, 0),
    'RevStart': (20, 1),
    'InitCommand': (20, 2),
    'ReadSnCommand': (20, 3),
    'PlcHeartbeat': (20, 5),
}
# 上位机负责以下信号的置位和复位。M22.4、M22.5 和预留位不写。
OUTPUT_BITS = {
    'FwdDone': (22, 0),
    'ReadSnDone': (22, 1),
    'TesterHeartbeat': (22, 2),
    'RevDone': (22, 3),
    'AnalysisDone': (22, 6),
    'TesterStatus': (22, 7),
}
SIGNAL_LABELS = {
    'FwdStart': '正转开始', 'RevStart': '反转开始', 'InitCommand': '初始化',
    'ReadSnCommand': '读码请求', 'PlcHeartbeat': 'PLC 心跳',
    'FwdDone': '正转完成', 'ReadSnDone': '读码成功', 'TesterHeartbeat': '上位机心跳',
    'RevDone': '反转完成', 'AnalysisDone': '分析完成',
    'TesterStatus': '待机',
}
SN_OFFSETS = (500, 600, 700, 800)
SN_CAPACITY = 30
SN_SIZE = SN_CAPACITY + 2  # S7-1200 STRING 的前两字节为最大长度和实际长度。
# 每个工位的相对偏移为 0、2、6、10，跳过 8、9 两个占位字节。
RESULT_OFFSETS = (1400, 1420, 1440, 1470)
RESULT_END = RESULT_OFFSETS[-1] + 14

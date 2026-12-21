import os
import logging

from concurrent_log_handler import ConcurrentRotatingFileHandler

from consts.running_consts import LOG_DIR, LOG_MAPPING, DEFAULT_LOG


class LogManager(object):
    def __init__(self, thread_holder="core"):
        """初始化指定的日志记录器。"""
        self.logger = self.set_log_handler(thread_holder)

    @staticmethod
    def set_log_handler(thread_holder):
        """创建或复用日志文件处理器。"""
        os.makedirs(LOG_DIR, exist_ok=True)

        logger = logging.getLogger(thread_holder)
        log_info = LOG_MAPPING.get(thread_holder, DEFAULT_LOG)
        has_rotating_handler = False
        for handler in logger.handlers:
            if isinstance(handler, ConcurrentRotatingFileHandler):
                has_rotating_handler = True
                break
        if not has_rotating_handler:
            handler = ConcurrentRotatingFileHandler(filename=log_info.get("log_name", LOG_DIR + "main.log"),
                                                    maxBytes=log_info.get("max_size", 1 << 20),
                                                    backupCount=log_info.get("backup_count", 10),
                                                    encoding="utf-8")
            logger.setLevel(level=logging.INFO)
            handler.setLevel(logging.INFO)
            formatter = logging.Formatter(log_info.get("log_format"))
            handler.setFormatter(formatter)
            logger.addHandler(handler)
        return logger

    def info(self, info_str):
        """记录普通信息。"""
        return self.logger.info(info_str)

    def warning(self, warning_str):
        """记录警告信息。"""
        return self.logger.warning(warning_str)

    def error(self, error_str):
        """记录错误信息。"""
        return self.logger.error(error_str)

    def shut_down(self):
        """关闭并移除日志处理器。"""
        for h in self.logger.handlers[:]:
            h.close()
            self.logger.removeHandler(h)

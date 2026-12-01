"""终端日志与有限长度的内存日志，供主程序保存日志 JSON。"""
import time, json, os

class LogBuffer:
    def __init__(self, max_size=50000):
        """初始化对象需要的队列、参数或缓存。"""
        self.buffer = []
        self.max_size = max_size

    def truncate(self):
        """只保留最近限定数量的日志。"""
        self.buffer = self.buffer[-self.max_size:]

    def add(self, msg):
        """追加一条带时间戳的日志。"""
        self.buffer.append({
            "time": int(time.time()),
            "msg": msg
        })
        self.truncate()
        print(f"[{time.strftime('%H:%M:%S')}] {msg}")

    def load_from_file(self, path):
        """恢复之前保存的日志并限制缓存长度。"""
        try:
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                    self.buffer.extend(loaded)
                    self.truncate()
                    return True
            return False
        except Exception as e:
            print(f"Error loading log: {e}")
            return False

log_buffer = LogBuffer()

def add_log(msg):
    """写入内存日志并输出到终端。"""
    log_buffer.add(msg)
"""QQ群推送档位与两类动态的每日 @ 次数；由零点定时任务重置。"""
import json
from datetime import date
from pathlib import Path
from logger import add_log

PUSH_STATUS = 1
PUSH_COUNTS = {"forward": 0, "original": 0}
STATE_FILE = Path("/root/bili/files/state/runtime_state.json")

def load_push_times():
    """恢复档位和当日两类名额；旧版动态次数迁移到非转发计数。"""
    global PUSH_STATUS
    data = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    PUSH_STATUS = data.get("push_status", PUSH_STATUS)
    PUSH_COUNTS.update(forward=0, original=0)
    if data.get("date") == str(date.today()):
        PUSH_COUNTS["forward"] = data.get("forward_times", 0)
        PUSH_COUNTS["original"] = data.get("original_times", max(0, data.get("push_times", 0) - data.get("push_live_times", 0)))
    save_push_times()

def save_push_times():
    """同时保存档位和两类计数；临时文件替换，避免写入中断损坏状态。"""
    data = {"push_status": PUSH_STATUS, "date": str(date.today()),
            "forward_times": PUSH_COUNTS["forward"], "original_times": PUSH_COUNTS["original"]}
    temporary = STATE_FILE.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(STATE_FILE)

def increment_dynamic_push_times(kind):
    """同一通知首个群获 NapCat 成功确认后，只增加对应类别的次数。"""
    PUSH_COUNTS[kind] += 1
    save_push_times()
    add_log(f"[QQ @全体计数] {kind}: {PUSH_COUNTS[kind]}")

def daily_reset_push_times():
    """每天 00:00 清零两类次数，保留推送档位。"""
    PUSH_COUNTS.update(forward=0, original=0)
    save_push_times()
    add_log("[QQ @全体计数] 转发和非转发名额已重置")

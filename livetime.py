"""业务日用于日查询；直播时长、天数和月归档使用真实自然月。"""
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
import time
from constants import MEMORY, TIMEZONE
from json_handle import read_json, write_json, ROOT
from logger import add_log

LIVETIME_FILE = str(ROOT / "files/state/livetime.json")

def local_time(timestamp):
    return datetime.fromtimestamp(timestamp, ZoneInfo(TIMEZONE))

def empty_month(month):
    return {"month": month, "livetime": 0, "liveday": 0, "exacttime": [], "exactday": []}

async def load_livetime(start_time, live_status):
    """月累计只加上尚未结算的区间，不重复加月初已结算的部分。"""
    now = int(time.time())
    month_start = int(local_time(now).replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp())
    data = read_json(LIVETIME_FILE)
    seconds = data["livetime"] if data["month"] == local_time(now).strftime("%y%m") else 0
    if live_status == 1 and start_time:
        seconds += max(0, now - max(start_time, month_start))
    return seconds // 3600, seconds % 3600 // 60

async def load_livetime_now(start_time):
    """本场时长始终从真实开播时间计算。"""
    seconds = max(0, int(time.time()) - start_time)
    return seconds // 3600, seconds % 3600 // 60

async def load_livetime_today(start_time, live_status):
    """当前业务日整场累计，跨过日分界不截断。"""
    seconds = MEMORY["day_livetime"]
    if live_status == 1 and start_time:
        seconds += max(0, int(time.time()) - start_time)
    return seconds // 3600, seconds % 3600 // 60

def calendar_days(start, end):
    """区间内实际直播的自然日期；结束恰好零点不多算一天。"""
    day = local_time(start).date()
    last = local_time(end - 1).date()
    result = []
    while day <= last:
        result.append(day.strftime("%Y%m%d"))
        day += timedelta(days=1)
    return result

async def load_livedays(start_time, live_status):
    now = int(time.time())
    current = local_time(now)
    data = read_json(LIVETIME_FILE)
    days = set(data["exactday"] if data["month"] == current.strftime("%y%m") else [])
    if live_status == 1 and start_time:
        month_start = int(current.replace(day=1,hour=0,minute=0,second=0,microsecond=0).timestamp())
        start = max(start_time, month_start)
        if now > start:
            days.update(calendar_days(start, now))
    return len(days)

async def save_livetime(start_time, end_time, session_start=None, month_boundary=False):
    """按自然月结算；30分钟门槛看整场，不对月初拆出的尾段重新过滤。"""
    if end_time <= start_time:
        return
    session_start = session_start or start_time
    if not month_boundary and start_time == session_start and end_time-session_start < 1800:
        return
    current = read_json(LIVETIME_FILE)
    cursor = start_time
    while cursor < end_time:
        start = local_time(cursor)
        month = start.strftime("%y%m")
        next_month = (start.replace(day=28) + timedelta(days=4)).replace(day=1,hour=0,minute=0,second=0,microsecond=0)
        finish = min(end_time, int(next_month.timestamp()))
        path = Path(LIVETIME_FILE) if current["month"] == month else ROOT / "history_files/livetime" / ("livetime"+month+".json")
        data = current if current["month"] == month else read_json(path, empty_month(month))
        record = start.strftime("%Y%m%d %H:%M:%S") + " - " + local_time(finish).strftime("%Y%m%d %H:%M:%S")
        if record not in data["exacttime"]:
            data["livetime"] += finish-cursor
            data["exacttime"].append(record)
            data["exactday"] = sorted(set(data["exactday"]) | set(calendar_days(cursor,finish)))
            data["liveday"] = len(data["exactday"])
            write_json(path,data)
            MEMORY["day_livetime"] += finish-cursor
        cursor = finish
    add_log("[推送姬] 直播时长数据已记录")

async def save_cross_month(start_time):
    """月初零点结算旧月，业务日累计不清空。"""
    now = local_time(time.time())
    boundary = int(now.replace(day=1,hour=0,minute=0,second=0,microsecond=0).timestamp())
    if start_time and start_time < boundary:
        await save_livetime(start_time,boundary,month_boundary=True)
    data = read_json(LIVETIME_FILE)
    month = now.strftime("%y%m")
    if data["month"] != month:
        write_json(ROOT / "history_files/livetime" / ("livetime"+data["month"]+".json"),data)
        # 离线期间的限定补结算可能已生成本月分段，不能覆盖它。
        write_json(LIVETIME_FILE,read_json(ROOT / "history_files/livetime" / ("livetime"+month+".json"),empty_month(month)))

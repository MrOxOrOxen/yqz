"""恢复原有统计，并把网页数据与私有状态分开保存。"""
import json
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
import constants as config
from constants import MEMORY, interact_cache, birthday_cache
from logger import add_log, log_buffer

ROOT = Path(__file__).resolve().parent
META_KEYS = ("title", "cover", "live_time", "temp_timestamp", "total_battery",
             "total_danmu_cnt_from_start", "next_threshold", "current_gear")

def read_json(path, default=None):
    """缺少文件用默认值；损坏时抛错，不把已有计数悄悄清零。"""
    path = Path(path)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default

def write_json(path, value):
    """临时文件写完再替换，避免网页读到半份 JSON。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)

def business_date(timestamp=None):
    """开播时确定业务日；跨过分界后整场仍沿用这个日期。"""
    moment = datetime.fromtimestamp(timestamp, ZoneInfo(config.TIMEZONE)) if timestamp is not None else datetime.now(ZoneInfo(config.TIMEZONE))
    hour, minute = map(int, config.BUSINESS_DAY_START.split(":"))
    return (moment - timedelta(hours=hour, minutes=minute)).date().isoformat()

def business_boundary(day):
    """返回该业务日结束的时间戳，统一使用配置中的时区及分界。"""
    hour, minute = map(int, config.BUSINESS_DAY_START.split(":"))
    moment = datetime.fromisoformat(day).replace(hour=hour, minute=minute, tzinfo=ZoneInfo(config.TIMEZONE))
    return int((moment + timedelta(days=1)).timestamp())

def write_live_start(timestamp):
    """同一业务日续写开播时间，换业务日才覆盖；重启不调用。"""
    day = MEMORY["business_date"]
    path = ROOT / "files/state/livetime_temp.txt"
    text = datetime.fromtimestamp(timestamp, ZoneInfo(config.TIMEZONE)).strftime("%Y%m%d-%H%M") + "\n"
    mode = "a" if MEMORY["livetime_temp_date"] == day else "w"
    with path.open(mode, encoding="utf-8") as stream:
        stream.write(text)
    MEMORY["livetime_temp_date"] = day

def load_json_files():
    """兼容旧 meta，恢复累计数据、私有标志与去重记录。"""
    for key in ("box", "gift", "all", "audience"):
        value = read_json(ROOT / "files" / (key + ".json"))
        if value is not None:
            MEMORY[key] = value
    meta = read_json(ROOT / "files/meta.json", {})
    saved = read_json(ROOT / "files/bot_state.json", {})
    # 兼容旧版混在 meta 中的标志；私有状态文件中的值优先。
    MEMORY["meta"].update({key: value for key, value in meta.items() if key in META_KEYS})
    MEMORY["flags"].update({key: value for key, value in meta.items()
                            if key not in META_KEYS and key != "live_status"})
    MEMORY["flags"].update({key: value for key, value in saved.get("flags", {}).items()
                            if key not in META_KEYS and key != "live_status"})
    MEMORY["status"].update(saved.get("status", {}))
    config.LIVE_STATUS = MEMORY["status"]["live_status"]
    config.DISPLAY_MODE = MEMORY["status"]["display_mode"]
    # 首次升级从现有开播时间恢复日期；之后始终以保存的日期为准。
    has_data = bool(MEMORY["all"] or MEMORY["audience"].get("total_audience") or config.LIVE_STATUS)
    start = MEMORY["meta"]["live_time"]
    MEMORY["business_date"] = saved.get("business_date") or business_date(start if has_data and start else None)
    MEMORY["livetime_temp_date"] = saved.get("livetime_temp_date", "")
    time_file = ROOT / "files/state/livetime_temp.txt"
    if not MEMORY["livetime_temp_date"] and time_file.exists():
        lines = time_file.read_text(encoding="utf-8").splitlines()
        if lines:
            first = datetime.strptime(lines[0], "%Y%m%d-%H%M").replace(tzinfo=ZoneInfo(config.TIMEZONE))
            MEMORY["livetime_temp_date"] = business_date(first.timestamp())
    MEMORY["day_livetime"] = saved.get("day_livetime", 0)
    if "day_livetime" not in saved:
        monthly = read_json(ROOT / "files/state/livetime.json", {})
        for record in monthly.get("exacttime", []):
            start_text, end_text = record.split(" - ")
            a = datetime.strptime(start_text, "%Y%m%d %H:%M:%S").replace(tzinfo=ZoneInfo(config.TIMEZONE))
            b = datetime.strptime(end_text, "%Y%m%d %H:%M:%S").replace(tzinfo=ZoneInfo(config.TIMEZONE))
            if business_date(a.timestamp()) == MEMORY["business_date"]:
                MEMORY["day_livetime"] += int((b-a).total_seconds())
    config.processed_records[:] = [tuple(item) for item in saved.get("guard_records", [])]
    config.processed_sc_records[:] = [tuple(item) for item in saved.get("sc_records", [])]
    interact_cache.clear()
    interact_cache.update(MEMORY["audience"].get("interact_cache", []))
    birthday_cache.clear()
    birthday_cache.update(read_json(ROOT / "files/state/birthday_cache.json", []))
    log_buffer.load_from_file(str(ROOT / "files/log.json"))
    add_log(f"已恢复累计电池：{MEMORY['meta']['total_battery']}")

def publish_web_data():
    """生成网页展示文件；Nginx只映射指定文件，不开放整个files目录。"""
    folder = ROOT / "files"
    # 主程序事件循环内合并状态，不覆盖粉丝数和最近开下播时间。
    path = folder / "state/web.json"
    web = read_json(path)
    web.update(live_status=config.LIVE_STATUS, display_mode=config.DISPLAY_MODE)
    write_json(path, web)
    write_json(folder / "leaderboard.json", {
               "list": sorted(MEMORY["gift"].values(), key=lambda item: item.get("profit", 0), reverse=True)})
    records = []
    path = ROOT / "files/superchat.jsonl"
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                item = json.loads(line)
                records.extend(item if isinstance(item, list) else [item])
    write_json(folder / "superchat.json", {
               "list": sorted(records, key=lambda item: item.get("time", 0), reverse=True)})

def save_json(filename, data):
    """保留原调用方式；meta 只写八项，其他业务标志写入私有状态。"""
    path = Path(filename)
    if not path.is_absolute():
        path = ROOT / path
    if path == ROOT / "files/meta.json":
        write_json(path, {key: data[key] for key in META_KEYS})
        MEMORY["status"].update(live_status=config.LIVE_STATUS, display_mode=config.DISPLAY_MODE)
        write_json(ROOT / "files/bot_state.json", {
            "business_date": MEMORY["business_date"],
            "livetime_temp_date": MEMORY["livetime_temp_date"],
            "day_livetime": MEMORY["day_livetime"],
            "flags": MEMORY["flags"],
            "status": MEMORY["status"],
            "guard_records": config.processed_records, "sc_records": config.processed_sc_records,
        })
        publish_web_data()
    else:
        write_json(path, data)
        if path == ROOT / "files/gift.json":
            publish_web_data()

def append_to_jsonl(filename, data_list):
    """逐条追加；调用者写入成功后清空内存缓冲，避免退出时重复写入。"""
    if not data_list:
        return
    path = Path(filename)
    if not path.is_absolute():
        path = ROOT / path
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        for item in data_list:
            stream.write(json.dumps(item, ensure_ascii=False) + "\n")
    if path.name == "superchat.jsonl":
        publish_web_data()

def archive_current(day=None):
    """沿用原历史目录命名，包含当日 leaderboard 快照；归档失败不能清空数据。"""
    if day is None:
        saved = read_json(ROOT / "files/bot_state.json", {})
        day = MEMORY.get("business_date") or saved["business_date"]
    day = datetime.fromisoformat(str(day)).date()
    # 只有真实开播才更新录播时间文件所属日；没开播不能归档空统计。
    saved = read_json(ROOT / "files/bot_state.json", {})
    live_day = MEMORY.get("livetime_temp_date") or saved.get("livetime_temp_date", "")
    if live_day != day.isoformat():
        add_log(f"[归档跳过] {day} 没有直播，保留最近有效归档")
        return None
    suffix = day.strftime("%y%m%d")
    for path in (ROOT / "files").iterdir():
        if path.suffix not in (".json", ".jsonl") or path.stem in ("log", "reset", "blivedm_log", "bot_state") or path.name == "superchat.json":
            continue
        target = ROOT / "history_files" / path.stem / (path.stem + suffix + path.suffix)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    return str(day)

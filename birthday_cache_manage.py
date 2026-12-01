"""保存当天已祝福的用户；程序重启恢复记录，零点由主程序定时清理。"""
import os
import json
from logger import add_log
from json_handle import save_json
from constants import birthday_cache

BIRTHDAY_CACHE_FILE = "/root/bili/files/state/birthday_cache.json"

def load_birthday_cache():
    """恢复当天已祝福用户，避免重启后重复祝福。"""
    # 原地更新，主程序和零点任务始终共用同一个集合。
    birthday_cache.clear()
    if os.path.exists(BIRTHDAY_CACHE_FILE):
        try:
            with open(BIRTHDAY_CACHE_FILE, "r", encoding='utf-8') as f:
                data = json.load(f)
            if isinstance(data, list):
                birthday_cache.update(data)
            else:
                birthday_cache.clear()
        except Exception as e:
            add_log(f"读取 birthday_cache.json 失败: {e}")
            birthday_cache.clear()
    else:
        birthday_cache.clear()
        try:
            with open(BIRTHDAY_CACHE_FILE, "w", encoding='utf-8') as f:
                json.dump([], f)
        except Exception as e:
            add_log(f"创建 birthday_cache.json 失败: {e}")

def save_birthday_cache():
    """将当前生日去重集合保存到files/state。"""
    save_json(BIRTHDAY_CACHE_FILE, list(birthday_cache))

def daily_reset_birthday_cache():
    """清空当天生日祝福记录，由零点cron调用。"""
    birthday_cache.clear()
    save_birthday_cache()
    add_log("[定时任务] birthday_cache.json 已在 0:00 定时清空")
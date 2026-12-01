"""主程序：直播事件、管理接口和定时任务。网页数据由 json_handle 输出，不提供查询接口。"""
import constants as config
from fans import get_fans
import asyncio
import time
import json
import ssl
import aiohttp
import os
import importlib
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from bilibili_api import live, select_client
from data import BILI_JCT, BUVID3, SESSDATA
import random
from datetime import datetime
import re
from pydantic import BaseModel, Field as ModelField
import subprocess
import sys
from typing import Optional, Union
import signal, atexit, traceback
from contextlib import asynccontextmanager
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from lunar import is_birthday_today

from constants import ROOM_ID, ADMIN_ID, BILI_JCT, BIRTHDAY_MAP, BUSINESS_DAY_START, BUVID3, COMBO_GUARD_PRICE, DANMU_COUNT, GUARD_FIRST_PRICE, MEMORY, MIDNIGHT_RESET_TIME, NAPCAT_API, PERMISSION, REFUSE_WELCOME_LIST, SESSDATA, TARGET_GROUP_LIST, TIMEZONE, TOKEN, WELCOME_MAP, YQZ_ID, asyncio, birthday_cache, interact_cache, last_log_save, last_save_time, processed_records, processed_sc_records, qq, random, reply_queue, select_client
from logger import add_log, log_buffer
from json_handle import load_json_files, save_json, append_to_jsonl, publish_web_data, archive_current, read_json, write_json, ROOT, business_date, business_boundary, write_live_start
from send_reply import reply_worker, name_to_uid
from box_bot import call_box, call_all_box, call_at_box, call_month_box, call_month_all_box, call_month_at_box
# QQ 是可选功能：导入或初始化失败时使用不发送消息的替身。
class DisabledQQ:
    async def send_mixed(self, *args, **kwargs):
        """组装文字图片及可选全体提醒，只入队，不等待QQ发送完成。"""
        pass

    async def send(self, *args, **kwargs):
        """向NapCat发送一条消息，失败由发送任务统一处理。"""
        pass

def init_optional_qq(api_url, token):
    """尝试加载 QQ 模块；缺失或导入失败时返回不发送消息的替身。"""
    try:
        from qq_bot import QQBot, dynamic_monitor
        bot = QQBot(api_url, token=token)
        if not callable(getattr(bot, 'run_sender', None)) or not callable(dynamic_monitor):
            raise TypeError("QQ模块缺少发送任务或动态监控入口")
        return bot, dynamic_monitor
    except (Exception, SystemExit) as e:
        add_log(f"[QQ已禁用] 导入或初始化失败: {type(e).__name__}: {e}；其他功能继续启动")
        return DisabledQQ(), None

async def supervise_qq(factory, label):
    """保留原 QQ 任务的异常恢复机制，失败不会退出直播监听。"""
    while True:
        try:
            await factory()
        except Exception as e:
            add_log(f"[QQ任务异常] {label}: {type(e).__name__}: {e}")
        add_log(f"[QQ任务恢复] {label} 10秒后重试")
        await asyncio.sleep(10)

from mail import send_email, send_email_text

import gift_bot
from gift_bot import call_at_gift, call_gift, handle_thank_reply, handle_total_gift_reply, thank_gift
import eggs
from eggs import box_egg, check_gachi_egg, check_global_loss_warning, danmu_egg, gift_egg, guard_egg, huli_egg, sc_egg

import hotglobal
import birthday_cache_manage
import livetime
from livetime import load_livetime, load_livetime_now, load_livetime_today, load_livedays, save_livetime, save_cross_month

import base64
from dataclasses import dataclass, field
from typing import Annotated
from pure_protobuf.annotations import Field
from pure_protobuf.message import BaseMessage
import blivedm
import blivedm.models.web as web_models

entry_lock = asyncio.Lock()

select_client("aiohttp")


# PUSH_STATUS = 1

OFFLINE_CONFIRM_PENDING = False
OFFLINE_CONFIRM_TIMESTAMP = 0
closing_live = False
manual_status_review = False

# code hot update


def run_transfer():
    """先保存最终数据并归档，再生成报表；报表读取归档，不读清理中的当前文件。"""
    if not _do_emergency_save("archive"):
        raise RuntimeError("最终数据保存失败，不归档、不清理")
    day = archive_current()
    if day is None:
        return
    version = str(time.time_ns())
    write_json(ROOT / "files/state/archive.json", {"date": day, "version": version, "ready": False})
    with open(os.path.join(os.path.dirname(__file__), "report.log"), "a") as output:
        subprocess.Popen([sys.executable, os.path.join(os.path.dirname(__file__), "transfer.py"), day, version],
                         stdout=output, stderr=output, cwd=os.path.dirname(__file__))

async def init_get_room_status():
    """启动只同步实际状态；仅在日分界后一分钟内允许限定补结算。"""
    global manual_status_review
    previous = config.LIVE_STATUS
    manual_status_review = MEMORY["status"].get("needs_review", False)
    try:
        info = await live.LiveRoom(ROOM_ID).get_room_info()
    except Exception as error:
        add_log(f"[ERROR] Failed to get initial LIVE_STATUS: {error}")
        return
    actual = 1 if info["room_info"]["live_status"] == 1 else 0
    now = int(time.time())
    boundary = business_boundary(MEMORY["business_date"])
    start = MEMORY["meta"]["live_time"]
    if not manual_status_review and previous == 1 and actual == 0 and start and start < boundary and 0 <= now-boundary < 60:
        # 这是用户指定的补结算时间，不是推断真实下播时间；不发 QQ。
        await on_preparing(None, end_time=boundary-1, notify_qq=False, allow_restart=False)
        await reset_daily_data(archive=False)
        add_log("[启动补结算] 按日分界前一秒结算，未发送QQ推送")
    else:
        config.LIVE_STATUS = actual
        if previous != actual:
            manual_status_review = True
            MEMORY["status"]["needs_review"] = True
            add_log("[启动状态差异] 不补造开下播事件，旧场次需要手动核对；本次不自动清理")
    add_log(f"Initial LIVE_STATUS: {config.LIVE_STATUS}")

# 计算大航海连开数量
def calc_guard_combo(gift_name, total_battery):
    """根据总电池和首购、续费价格拆分大航海连开数量。"""
    total_battery = int(round(total_battery))
    base = COMBO_GUARD_PRICE.get(gift_name, 1680)
    remainder = total_battery % base
    first_map = GUARD_FIRST_PRICE.get(gift_name, {})

    if remainder in first_map:
        first_price = first_map[remainder]
        if total_battery <= first_price:
            return 1, first_price, base
        cnt = (total_battery - first_price) // base + 1
        return cnt, first_price, base

    cnt = max(1, round(total_battery / base))
    avg = total_battery // cnt
    return cnt, avg, avg

# 内存更新
def update_all_log(uid, uname, gift_name, battery, num=1):
    """追加礼物明细，连开大航海按各份实际价格拆分。"""
    if gift_name in COMBO_GUARD_PRICE:
        _, first_price, follow_price = calc_guard_combo(gift_name, battery)
        prices = [first_price] + [follow_price] * (num - 1)
        prices[-1] += battery - sum(prices)
    else:
        prices = [battery / num] * num

    for price in prices:
        MEMORY["all"].append({
            "uid": int(uid),
            "uname": uname,
            "time": int(time.time()),
            "gift_name": gift_name,
            "gift_price": price
        })

def update_danmu_log(uid, uname, msg):
    """暂存弹幕，统一落盘时累计数量并清空缓冲。"""
    MEMORY["danmu"].append({
        "uid": int(uid), "uname": uname, "time": int(time.time()), "danmu": msg
    })

def update_gift_summary(uid, uname, gift_name, num, battery):
    """更新用户的礼物累计值，保留原数据字段。"""
    user_key = str(uid)
    if user_key not in MEMORY["gift"]:
        MEMORY["gift"][user_key] = {"uid": int(uid), "uname": uname, "gift_list": {}, "profit": 0}
    user = MEMORY["gift"][user_key]
    user["uname"] = uname
    user["profit"] += battery
    if gift_name:
        user["gift_list"][gift_name] = user["gift_list"].get(gift_name, 0) + num

def update_box_summary(uid, uname, count, cost, profit, original_box_name):
    """更新盲盒投入、产出和盈亏。"""
    user_key = str(uid)
    if user_key not in MEMORY["box"]:
        MEMORY["box"][user_key] = {
            "uid": int(uid),
            "uname": uname,
            "count": 0,
            "cost": 0,
            "profit": 0,
            "info": {},
            "cost_detail": {},
            "profit_detail": {},
            "is_personal_loss_egg_sent": False
        }
    user = MEMORY["box"][user_key]
    user["uname"] = uname
    user["count"] += count
    user["cost"] += cost
    user["profit"] += profit
    user["info"][original_box_name] = user["info"].get(original_box_name, 0) + count
    user.setdefault("cost_detail", {})
    user.setdefault("profit_detail", {})
    user["cost_detail"][original_box_name] = user["cost_detail"].get(original_box_name, 0.0) + cost
    user["profit_detail"][original_box_name] = user["profit_detail"].get(original_box_name, 0.0) + profit

# 大航海特殊判断
async def record_to_guard_log(uid, uname, price, guard_level, start_time, source="GUARD"):
    """记录大航海购买并去重，避免同一通知重复计入。"""
    if any(p_uid == uid and p_time == start_time for p_uid, p_time in processed_records):
        return

    price = int(price)

    if price <= 0:
        price = {1: 199980, 2: 19980, 3: 1980}.get(guard_level, 1980)

    guard_name = {1: "总督", 2: "提督", 3: "舰长"}.get(guard_level, "大航海")

    cnt, _, _ = calc_guard_combo(guard_name, price)

    if guard_name == "舰长":
        if price == 198: guard_name = "舰长*3天"
        elif price == 330: guard_name = "舰长*5天"
        elif price == 528: guard_name = "舰长*8天"
    elif guard_name == "提督":
        if price == 1998: guard_name = "提督*3天"
        elif price == 6660: guard_name = "提督*10天"
    elif guard_name == "总督":
        if price == 33330: guard_name = "总督*5天"

    processed_records.append((uid, start_time))
    if len(processed_records) > 200: processed_records.pop(0)
    
    if guard_name in ["舰长*3天", "舰长*5天", "舰长*8天", "提督*3天", "提督*10天", "总督*5天"]:
        update_box_summary(uid, uname, 1, 500, price, "大航海盲盒")
        save_json("/root/bili/files/box.json", MEMORY["box"])
        await check_global_loss_warning(uid, uname)
    update_gift_summary(uid, uname, guard_name, cnt, price)
    update_all_log(uid, uname, guard_name, price, cnt)
    add_log(f"[{source}] {uname} {guard_name}x{cnt} ({price} 电池)")

    reply = thank_gift(uid, uname, guard_name, price, cnt)
    if reply:
        await handle_thank_reply(uid, uname, reply)

    MEMORY["meta"]["total_battery"] += price
    save_json("/root/bili/files/meta.json", MEMORY["meta"])
    await handle_total_gift_reply(YQZ_ID, MEMORY["meta"]["total_battery"])
    await huli_egg(uid, guard_name)
    await guard_egg(uid, uname, guard_name, price, cnt)
    await check_gachi_egg(uid, guard_name, price)

def on_gift_saved():
    """保留原礼物保存后的通知入口。"""
    add_log("HTML refresh triggered")

# 周期性任务
async def periodic_tasks():
    """保留原有定期保存和直播状态查询兜底；不承担零点或重启调度。"""
    global last_save_time, last_log_save, OFFLINE_CONFIRM_PENDING, OFFLINE_CONFIRM_TIMESTAMP
    try:
        while True:
            now = int(time.time())
            if now - last_save_time >= 30:
                print(f"LIVE_STATUS: {config.LIVE_STATUS}")
                # save_json("/root/bili/files/box.json", MEMORY["box"])
                save_json("/root/bili/files/gift.json", MEMORY["gift"])
                save_json("/root/bili/files/all.json", MEMORY["all"])
                save_json("/root/bili/files/meta.json", MEMORY["meta"])

                if MEMORY["danmu"]:
                    append_to_jsonl("/root/bili/files/danmu.jsonl", MEMORY["danmu"])
                    MEMORY["meta"]["total_danmu_cnt_from_start"] += len(MEMORY["danmu"])
                    MEMORY["danmu"].clear()

                MEMORY["audience"]["interact_cache"] = list(interact_cache)
                # MEMORY["audience"]["birthday_cache"] = list(birthday_cache)
                save_json("/root/bili/files/audience.json", MEMORY["audience"])

                try:
                    room_info = live.LiveRoom(ROOM_ID)
                    info = await room_info.get_room_info()
                    real_status = 1 if info["room_info"]["live_status"] == 1 else 0
                    
                    if real_status == 1:
                        if OFFLINE_CONFIRM_PENDING:
                            add_log("[轮询兜底] 上一轮疑似下播，但本轮仍在直播，取消下播判定")
                            OFFLINE_CONFIRM_PENDING = False
                            OFFLINE_CONFIRM_TIMESTAMP = 0

                        if config.LIVE_STATUS == 0 and not manual_status_review:
                            add_log(f"[轮询兜底] 检测到已开播但 LIVE_STATUS=0，自动修正")
                            await prepare_live_day(now)
                            config.LIVE_STATUS = 1
                            # 只更新本次事件的字段，保留另一次事件时间。
                            web_path = ROOT / "files/state/web.json"
                            web = read_json(web_path)
                            web.update(live_status=1, live=now)
                            write_json(web_path, web)
                            MEMORY["meta"]["live_time"] = now
                            MEMORY["meta"]["title"] = info["room_info"].get("title", "")
                            MEMORY["meta"]["temp_timestamp"] = 0
                            save_json("/root/bili/files/meta.json", MEMORY["meta"])
                            try:
                                process = subprocess.Popen(
                                    [sys.executable, "/root/bili/bili_gift_map.py"],
                                    stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE
                                )
                                add_log("bili_gift_map.json loaded")
                            except Exception as e:
                                add_log(f"Failed to run bili_gift_map.py: {e}")

                            write_live_start(now)
                            save_json("files/meta.json", MEMORY["meta"])
                            live_time = time.strftime("%H:%M", time.localtime(MEMORY["meta"]["live_time"])) 
                            title = info["room_info"].get("title", "")
                            cover = info["room_info"].get("cover", "")
                            try:
                                segments = [
                                    {"type": "text", "data": {"text": "【推送姬】开播提醒\n云崎早_haya 开播啦！\n"}},
                                ]
                                if cover:
                                    segments.append({"type": "image", "data": {"file": cover}})
                                    segments.append({"type": "text", "data": {"text": "\n"}})
                                segments.append({
                                    "type": "text",
                                    "data": {"text": f"标题：{title}\n开播时间：{live_time}\n直播间：https://live.bilibili.com/27885573\n快来一起观看吧~！\n（本次开播时间可能不准确）"}
                                })
                                
                            except Exception:
                                segments = [{
                                    "type": "text",
                                    "data": {"text": f"【推送姬】开播提醒\n云崎早_haya 开播啦！\n标题：{title}\n开播时间：{live_time}\n直播间：https://live.bilibili.com/27885573\n快来一起观看吧~！\n（本次开播时间可能不准确）"}
                                }]
                            
                            if hotglobal.PUSH_STATUS == 2:
                                add_log("PUSH_STATUS = 2, cancel pushing")
                            else:
                                tasks = [qq.send_mixed(segments, at_all=False, group_id=gid) for gid in TARGET_GROUP_LIST]
                                await asyncio.gather(*tasks, return_exceptions=True)
                                add_log("[QQ推送] 开下播普通通知，不占用 @全体名额")

                            add_log("[推送姬] 开播提醒（补发）")

                            

                    elif real_status == 0 and config.LIVE_STATUS == 1 and not manual_status_review:
                        if not OFFLINE_CONFIRM_PENDING:
                            OFFLINE_CONFIRM_PENDING = True
                            OFFLINE_CONFIRM_TIMESTAMP = now
                            add_log(f"[轮询兜底] 首次检测到下播但 LIVE_STATUS=1，暂不执行下播逻辑，等待下一轮轮询再次确认")
                        else:
                            add_log(f"[轮询兜底] 检测到下播但 LIVE_STATUS=1，自动修正")
                            
                            prepare_timestamp = OFFLINE_CONFIRM_TIMESTAMP or int(time.time())
                            await on_preparing(None, end_time=prepare_timestamp)

                    else:
                        OFFLINE_CONFIRM_PENDING = False
                        OFFLINE_CONFIRM_TIMESTAMP = 0

                    try:
                        room_data = info.get("room_info", "")
                        cover = room_data.get("cover", "")
                        if cover:
                            MEMORY["meta"]["cover"] = cover
                        title = room_data.get("title", "天  才  主  播  ！")
                        MEMORY["meta"]["title"] = title
                        save_json("/root/bili/files/meta.json", MEMORY["meta"])

                    except Exception as e:
                        add_log(f"[ERROR] 获取直播封面或标题失败: {e}")

                except Exception as e:
                    add_log(f"[轮询检测] 获取房间信息失败: {e}")

                last_save_time = now
                add_log("All json files saved")
                on_gift_saved()
            if now - last_log_save > 5:
                save_json("/root/bili/files/log.json", log_buffer.buffer)
                last_log_save = now
            await asyncio.sleep(2)
    except asyncio.CancelledError:
        add_log(f"main.py cancelled. saving json files.")
        if MEMORY["gift"]:
            save_json("/root/bili/files/gift.json", MEMORY["gift"])
        if MEMORY["all"]:
            save_json("/root/bili/files/all.json", MEMORY["all"])
        if MEMORY["meta"]:
            save_json("/root/bili/files/meta.json", MEMORY["meta"])
        if MEMORY["audience"]:
            MEMORY["audience"]["interact_cache"] = list(interact_cache)
            # MEMORY["audience"]["birthday_cache"] = list(birthday_cache)
            save_json("/root/bili/files/audience.json", MEMORY["audience"])
        if MEMORY["danmu"]:
            append_to_jsonl("/root/bili/files/danmu.jsonl", MEMORY["danmu"])
            MEMORY["meta"]["total_danmu_cnt_from_start"] += len(MEMORY["danmu"])
            MEMORY["danmu"].clear()
            save_json("/root/bili/files/meta.json", MEMORY["meta"])

        add_log("Emergency data save completed successfully.")
        raise

# 监听

async def on_sc(event):
    # print(f"SUPER_CHAT_MESSAGE: {event}")
    """处理 SuperChat，按原电池换算规则累计并记录明细。"""
    if config.LIVE_STATUS != 1:
        return
    data = event['data']['data']
    uid, price, uname, content = data.get('uid'), data.get('price', 0), data.get('user_info', {}).get('uname', '用户'), data.get('message', '')
    battery = price * 10
    
    start_time = int(data.get('start_time') or time.time())
    sc_key = ('id', str(data['id'])) if data.get('id') else (uid, battery, start_time)
    if sc_key in processed_sc_records:
        return
    processed_sc_records.append(sc_key)
    if len(processed_sc_records) > 10:
        processed_sc_records.pop(0)

    append_to_jsonl("/root/bili/files/superchat.jsonl", [{
        "uid": uid,
        "uname": uname,
        "time": start_time,
        "battery": battery,
        "content": content
    }])

    update_gift_summary(uid, uname, "SuperChat", 1, battery)
    update_all_log(uid, uname, "SuperChat", battery)
    add_log(f"[SuperChat] {uname} ({price}元)")
    
    if battery >= 1000:
        reply = thank_gift(uid, uname, "SuperChat", battery)
        if reply:
            await handle_thank_reply(uid, uname, reply)
    MEMORY["meta"]["total_battery"] += battery
    await handle_total_gift_reply(YQZ_ID, MEMORY["meta"]["total_battery"])
    await huli_egg(uid, "SuperChat")
    await sc_egg(uid, uname, battery, content)
    await check_gachi_egg(uid, None, battery)

async def handle_toast(event):
    # print(f"USER_TOAST_MSG: {event}")
    """解析大航海通知，转入统一购买记录处理。"""
    if config.LIVE_STATUS != 1:
        return
    data = event['data']['data']
    guard_level = data.get('guard_level')
    if guard_level and guard_level in [1, 2, 3]:
        await record_to_guard_log(
            uid=data.get('uid'), uname=data.get('username'),
            price=data.get('price', 0) / 100, guard_level=data.get('guard_level'),
            start_time=data.get('start_time'), source="大航海"
        )
    else:
        pass

admin_last_welcome_time = 0
yqz_last_welcome_time = 0
async def handle_user_entry(uid, uname, medal, guard_level, source):
    """处理进场欢迎、生日祝福及重复进场限制。"""
    global interact_cache, birthday_cache, admin_last_welcome_time, yqz_last_welcome_time

    if config.LIVE_STATUS != 1:
        return

    try:
        add_log(f"User Entry (From {source}): {uname}, {uid}, {medal['name']}, {medal['level']}, {guard_level}")
    except Exception as e:
        add_log(f"User Entry (From {source}): No medal found")

    reply = None
    msg = None
    trigger_birthday = False
    trigger_interact = False

    async with entry_lock:
        now = time.time()
        if uid in BIRTHDAY_MAP and uid not in birthday_cache:
            map_uid = BIRTHDAY_MAP[uid]
            for birthday_str, msg_temp, is_moon, night_agree, only_leap in map_uid:
                if is_birthday_today(birthday_str, is_moon, only_leap):
                    trigger_birthday = True
                    if night_agree != 1:
                        if datetime.now().strftime("%H:%M") < config.BUSINESS_DAY_START:
                            trigger_birthday = False
                    
                    if trigger_birthday:
                        msg = msg_temp.format(uname=uname)
                        birthday_cache.add(uid)
                        birthday_cache_manage.save_birthday_cache()
                        # MEMORY["audience"]["birthday_cache"] = list(birthday_cache)
                        # save_json("/root/bili/files/audience.json", MEMORY["audience"])
                        break

        is_admin_allowed = (uid == ADMIN_ID) and (now - admin_last_welcome_time > 5)
        is_yqz_allowed = (uid == YQZ_ID) and (now - yqz_last_welcome_time > 5)
        trigger_interact = (uid not in interact_cache) or is_admin_allowed or is_yqz_allowed
        if trigger_interact:
            uids = [ADMIN_ID, 3747563188521484]
            if uid in uids:
                admin_last_welcome_time = now
                if config.DISPLAY_MODE != 0:
                    # 沿用原版：进场时将模式 2 恢复为正常展示。
                    if config.DISPLAY_MODE == 2:
                        config.DISPLAY_MODE = 1
                    target_date = datetime(2026, 3, 20)
                    today = datetime.now().date()
                    days_passed = abs((target_date.date() - today).days) + 1
                    if days_passed % 10 == 0 and all(uid not in interact_cache for uid in uids) and days_passed != 250:
                        reply = f"[欢迎姬]哇！今天是卡米宝宝和云宝相遇的{days_passed}天哎！{days_passed}天快乐！"
                    elif today.month == 3 and today.day == 20 and all(uid not in interact_cache for uid in uids):
                        years_passed = today.year - 2026
                        reply = f"[欢迎姬]哇！今天是卡米宝宝和云宝相遇的{years_passed}周年哎！{years_passed}周年快乐！"
                    else:
                        reply = f"[欢迎姬]报告！发现{days_passed}个卡米宝宝进入云宝的直播间！"
                else:
                    reply = "[欢迎姬]哎？卡米宝宝不是睡了吗？怎么又回来了？"
                    config.DISPLAY_MODE = 1
                    if uid in interact_cache:
                        add_log(f"[欢迎姬] 卡米宝宝没有睡觉")

            elif uid == 395089518:
                reply = f"[欢迎姬]欢迎帅神！！"

            elif medal and uid not in REFUSE_WELCOME_LIST:
                medal_name = medal.get('name', None)
                medal_level = medal.get('level', 0)
                if medal_name == "早崎鸭":
                    if uid == YQZ_ID:
                        yqz_last_welcome_time = now
                        if int(time.time()) - MEMORY["meta"]["live_time"] <= 120:
                            current_timestr = datetime.now().strftime("%H%M")
                            if current_timestr >= "0330" and current_timestr <= "1000":
                                reply = "[欢迎姬]早上好云宝！今天也要认真工作哦！"
                            elif current_timestr > "1000" and current_timestr <= "1300":
                                reply = "[欢迎姬]中午好云宝！今天也要认真工作哦！"
                            elif current_timestr > "1300" and current_timestr <= "1630":
                                reply = "[欢迎姬]下午好云宝！今天也要认真工作哦！"
                            else:
                                reply = "[欢迎姬]晚上好云宝！今天也要认真工作哦！"
                        else:
                            reply = "[欢迎姬]报告！发现云崎早_haya同学进入直播间！"
                    elif uid in WELCOME_MAP:
                        # reply = WELCOME_MAP[uid].format(uname=uname)
                        reply = WELCOME_MAP[uid].replace("{uname}", str(uname))
                        print(f"[欢迎调试] uid={uid}, uname={uname!r}, reply={reply!r}")
                    elif medal_level > 30 or guard_level in [1, 2]:
                        if len(uname) > 16:
                            uname = uname[:13] + "..."
                        reply = f"[欢迎姬]报告！一只叫{uname}的早崎鸭偷偷进入了直播间！" 

                    print(f"欢迎姬应该出现的reply: {reply}")

            MEMORY["audience"]["total_audience"] = MEMORY["audience"].get("total_audience", 0) + 1
            interact_cache.add(uid)
            MEMORY["audience"]["interact_cache"] = list(interact_cache)
            # save_json("/root/bili/files/audience.json", MEMORY["audience"])

        else:
            if uid == YQZ_ID:
                reply = f"[欢迎姬]报告！发现云崎早_haya同学进入直播间！"
                add_log("[欢迎姬] 云崎早同学又一次进入直播间")
            
    if reply is not None:
        try:
            if uid in [352460469, 1355273958, 33980640, 23874040] or uid == 129803120 or uid == ADMIN_ID:
                await reply_queue.put((YQZ_ID, reply))
            else:
                await reply_queue.put((uid, reply))
            add_log(f"[欢迎姬] 欢迎{uname}")
        except Exception as e:
            add_log(f"[ERROR][欢迎姬] {e}")

    if msg is not None:
        if uid == ADMIN_ID:
            await reply_queue.put((YQZ_ID, msg))
        else:
            await reply_queue.put((uid, msg))
        add_log(f"[欢迎姬] {uname}的生日")
    

async def on_entry_effect(event):
    """把进场特效数据转交统一欢迎逻辑。"""
    data = event['data']['data']
    uname = data.get("uinfo", {}).get("base", {}).get("name", "")
    uid = data.get("uinfo", {}).get("uid", 0)
    medal = data.get("uinfo", {}).get("medal", {})
    guard_level = data.get("uinfo", {}).get("guard", {}).get("level", 0)
    await handle_user_entry(uid, uname, medal, guard_level, source="ENTRY_EFFECT")

async def interact_word(event):
    """把普通进场数据转交统一欢迎逻辑。"""
    data = event['data']['data']
    pb_decoded = data.get('pb_decoded', {})
    if not pb_decoded:
        return
    uname = pb_decoded.get('uname')
    user_info = pb_decoded.get('user_info', {})
    medal = user_info.get('medal') if user_info else None
    uid = user_info.get('uid', 0) if user_info else 0
    await handle_user_entry(uid, uname, medal, 0, source="INTERACT_WORD_V2")
    
async def on_common_notice_danmaku(event):
    """解析通用通知里的特殊礼物信息，沿用原筛选和计数规则。"""
    if config.LIVE_STATUS != 1:
        return

    data = event.get('data', {}).get('data', [])
    if data == [] or data == {}:
        return

    content_segments = data.get('content_segments', [])
    if len(content_segments) < 3:
        return
    
    if content_segments[1].get('text', '') == "投喂":
        uname, gift_name = content_segments[0]['text'], content_segments[2]['text']
        if gift_name == "大航海盲盒":
             return
        try:
            uid = await name_to_uid(uname, SESSDATA, BILI_JCT, BUVID3) or None
        except Exception as e:
            uid = None
            add_log(f"[ERROR] name_to_uid failed: {e}")

        if uid is None:
            with open('error.json', 'a', encoding="utf-8") as f:
                to_dump = {
                    "time": int(time.time()),
                    "uname": uname,
                    "gift_name": gift_name
                }
                json.dump(to_dump, f, ensure_ascii=False, indent=2)
                f.write('\n')
            return

        with open('/root/bili/bili_gift_map.json', 'r', encoding="utf-8") as f:
            gift_map = json.load(f)
            gift_value = 0
            for gift_id, gift_details in gift_map.items():
                if gift_name == gift_details["name"]:
                    gift_value = gift_details["price"] * 10
                    break
            else:
                with open('error.json', 'a', encoding="utf-8") as ff:
                    to_dump = {
                        "time": int(time.time()),
                        "uid": uid,
                        "uname": uname,
                        "gift_name": gift_name
                    }
                    json.dump(to_dump, ff, ensure_ascii=False, indent=2)
                    ff.write('\n')
                return

        update_gift_summary(uid, uname, gift_name, 1, gift_value)
        update_all_log(uid, uname, gift_name, gift_value)
        add_log(f"[礼物 (COMMON_NOTICE_DANMAKU)] {uname} {gift_name} ({gift_value:.1f} 电池)")

        if gift_value >= 1000:
            reply = thank_gift(uid, uname, gift_name, gift_value)
            if reply:
                await handle_thank_reply(uid, uname, reply)
        MEMORY['meta']['total_battery'] += gift_value
        await huli_egg(uid, gift_name)
        await handle_total_gift_reply(YQZ_ID, MEMORY["meta"]["total_battery"])
        await check_gachi_egg(uid, None, gift_value)

async def on_live(event):
    """处理开播事件，更新场次信息并发送开播通知。"""
    if manual_status_review:
        config.LIVE_STATUS = 1
        save_json("files/meta.json", MEMORY["meta"])
        add_log("[开播事件] 存在待手动核对的旧场次，不自动改写场次或发送通知")
        return
    add_log("[LOG] LIVE")
    global OFFLINE_CONFIRM_PENDING, OFFLINE_CONFIRM_TIMESTAMP

    OFFLINE_CONFIRM_PENDING = False
    OFFLINE_CONFIRM_TIMESTAMP = 0

    now_time = datetime.now()

    title = MEMORY["meta"]["title"]
    room_data = {}
    try:
        room_info = live.LiveRoom(ROOM_ID)
        info = await room_info.get_room_info()
        room_data = info.get("room_info", {})
        title = room_data.get("title", "")
    except Exception as e:
        add_log(f"[ERROR] 获取直播间标题失败: {e}")

    if config.LIVE_STATUS == 1:
        if title and title != MEMORY["meta"]["title"]:
            MEMORY["meta"]["title"] = title
            save_json("/root/bili/files/meta.json", MEMORY["meta"])
        return

    MEMORY["meta"]["title"] = title
    
    live_timestamp = int(time.time())
    live_time = now_time.strftime("%H:%M")
    if live_timestamp - MEMORY["meta"]["live_time"] <= 5:
        save_json("/root/bili/files/meta.json", MEMORY["meta"])
        return
    await prepare_live_day(live_timestamp)
    MEMORY["meta"]["live_time"] = live_timestamp
    MEMORY["meta"]["temp_timestamp"] = 0
    
    config.LIVE_STATUS = 1
    # 只更新本次事件的字段，保留另一次事件时间。
    web_path = ROOT / "files/state/web.json"
    web = read_json(web_path)
    web.update(live_status=1, live=live_timestamp)
    write_json(web_path, web)
    save_json("/root/bili/files/meta.json", MEMORY["meta"])
    write_live_start(live_timestamp)
    save_json("files/meta.json", MEMORY["meta"])

    try:    
        cover = room_data.get("cover", "")
        segments = [
            {"type": "text", "data": {"text": "【推送姬】开播提醒\n云崎早_haya 开播啦！\n"}},
        ]
        if cover:
            segments.append({"type": "image", "data": {"file": cover}})
            segments.append({"type": "text", "data": {"text": "\n"}})
        segments.append({
            "type": "text",
            "data": {"text": f"标题：{title}\n开播时间：{live_time}\n直播间：https://live.bilibili.com/27885573\n快来一起观看吧~！"}
        })
        
    except Exception:
        segments = [{
            "type": "text",
            "data": {"text": f"【推送姬】开播提醒\n云崎早_haya 开播啦！\n标题：{title}\n开播时间：{live_time}\n直播间：https://live.bilibili.com/27885573\n快来一起观看吧~！"}
        }]
    
    if hotglobal.PUSH_STATUS == 2:
         add_log("PUSH_STATUS = 2, cancel pushing")
    else:
        tasks = [qq.send_mixed(segments, at_all=False, group_id=gid) for gid in TARGET_GROUP_LIST]
        await asyncio.gather(*tasks, return_exceptions=True)
        add_log("[QQ推送] 开下播普通通知，不占用 @全体名额")
    
    # await asyncio.sleep(5)

    try:
        process = subprocess.Popen(
            [sys.executable, "/root/bili/bili_gift_map.py"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE
        )
        add_log("bili_gift_map.json loaded")
    except Exception as e:
        add_log(f"Failed to run bili_gift_map.py: {e}")

    

async def on_preparing(event, end_time=None, notify_qq=True, allow_restart=True):
    """真实下播和限定启动恢复共用结算入口。"""
    global closing_live
    if manual_status_review:
        config.LIVE_STATUS = 0
        save_json("files/meta.json", MEMORY["meta"])
        add_log("[下播事件] 存在待手动核对的旧场次，不自动结算或发送通知")
        return
    if config.LIVE_STATUS != 1:
        return
    try:
        await finish_preparing(event, end_time, notify_qq, allow_restart)
    finally:
        closing_live = False

async def finish_preparing(event, end_time=None, notify_qq=True, allow_restart=True):
    """处理下播事件，结算直播时长后保存归档并发送通知。"""
    global OFFLINE_CONFIRM_PENDING, OFFLINE_CONFIRM_TIMESTAMP, closing_live
    if config.LIVE_STATUS != 1:
        return
    OFFLINE_CONFIRM_PENDING = False
    OFFLINE_CONFIRM_TIMESTAMP = 0
    closing_live = True
    config.LIVE_STATUS = 0
    save_json("/root/bili/files/meta.json", MEMORY["meta"])
    add_log("[LOG] PREPARING")
    prepare_timestamp = int(time.time()) if end_time is None else end_time
    prepare_time = time.strftime("%H:%M", time.localtime(prepare_timestamp))
    # 只更新本次事件的字段，保留另一次事件时间。
    web_path = ROOT / "files/state/web.json"
    web = read_json(web_path)
    web.update(live_status=0, preparing=prepare_timestamp)
    write_json(web_path, web)
    start_timestamp = MEMORY["meta"]["live_time"]
    save_start = MEMORY["meta"]["temp_timestamp"] or start_timestamp
    await save_livetime(save_start, prepare_timestamp, session_start=start_timestamp)
    MEMORY["meta"]["temp_timestamp"] = 0
    save_json("files/meta.json", MEMORY["meta"])
    run_transfer()
    live_length = int(prepare_timestamp - start_timestamp) // 60
    live_hours = int(live_length) // 60
    live_mins = int(live_length) % 60
    live_start_time = time.strftime("%H:%M", time.localtime(MEMORY["meta"]["live_time"]))
    
    cover = MEMORY["meta"].get("cover", "")
    title = MEMORY["meta"].get("title", "天  才  主  播  ！")
    try:
        room_info = live.LiveRoom(ROOM_ID)
        info = await room_info.get_room_info()
        room_data = info.get("room_info", {})
        cover = room_data.get("cover", "")
        title = room_data.get("title", "天  才  主  播  ！")
    except Exception as e:
        add_log(f"[ERROR] 获取直播封面或标题失败: {e}")

    time_length = ""
    if MEMORY["meta"]["live_time"] != 0:
        if live_hours == 0 and live_mins == 0:
            time_length = "不足1分钟"
        elif live_hours == 0:
            time_length = f"{live_mins}分钟"
        elif live_mins == 0:
            time_length = f"{live_hours}小时"
        else:
            time_length = f"{live_hours}小时{live_mins}分钟"

        try:
            segments = [
                {"type": "text", "data": {"text": f"【推送姬】下播提醒\n云崎早_haya 下播啦！\n"}},
            ]
            if cover:
                segments.append({"type": "image", "data": {"file": cover}})
                segments.append({"type": "text", "data": {"text": "\n"}})
            segments.append({
                "type": "text",
                "data": {"text": f"标题：{title}\n直播时间：{live_start_time}-{prepare_time}（{time_length}）\n感谢大家观看~"}
            })

        except Exception as e:
            segments = [{
                "type": "text",
                "data": {"text": f"【推送姬】下播提醒\n云崎早_haya 下播啦！\n标题：{title}\n直播时间：{live_start_time}-{prepare_time}（{time_length}）\n感谢大家观看~"}
            }]
        
        if not notify_qq or hotglobal.PUSH_STATUS == 2:
            add_log("PUSH_STATUS = 2, cancel pushing")
        else:
            # tasks = [qq.text(f"【推送姬】下播提醒\n云崎早_haya 下播啦！\n直播时间：{live_start_time}-{prepare_time}（{time_length}）\n感谢大家观看~", at_all=False, group_id=gid) for gid in TARGET_GROUP_LIST]
            # await asyncio.gather(*tasks, return_exceptions=True)
            tasks = [qq.send_mixed(segments, at_all=False, group_id=gid) for gid in TARGET_GROUP_LIST]
            await asyncio.gather(*tasks, return_exceptions=True)
            add_log("[QQ推送] 开下播普通通知，不占用 @全体名额")
        
        # await asyncio.sleep(5)
        add_log("[推送姬] 下播提醒")

    # await asyncio.sleep(5)
    # title = MEMORY["meta"]["title"] or "天  才  主  播  ！"
    if cover != "":
        await send_email(f"状态：PREPARING\n标题：{title}\n直播时间：{live_start_time} - {prepare_time}\n直播时长：{time_length}", cover, "【推送姬】云崎早_haya直播时间数据存档")
    else:
        await send_email_text(f"状态：PREPARING\n标题：{title}\n直播时间：{live_start_time} - {prepare_time}\n直播时长：{time_length}", "【推送姬】云崎早_haya直播时间数据存档")
    if allow_restart and not manual_status_review and MEMORY["business_date"] < business_date():
        # 给已入队的下播通知有限的发送时间；QQ掉线不能阻止日清理。
        queue = getattr(qq, "send_queue", None)
        if queue is not None:
            try:
                await asyncio.wait_for(queue.join(), timeout=35)
            except asyncio.TimeoutError:
                add_log("[日清理] QQ队列未及时清空，继续归档重启")
        closing_live = False
        await request_daily_restart()


async def cross_month_task():
    """月初零点结算上月，沿用已保存的检查点，防止整场时长重复计入。"""
    if manual_status_review:
        add_log("[月结算] 存在待手动核对的场次，不自动推算时长")
        return
    start = MEMORY["meta"]["temp_timestamp"] or MEMORY["meta"]["live_time"]
    await save_cross_month(start if config.LIVE_STATUS == 1 else 0)
    if config.LIVE_STATUS == 1:
        MEMORY["meta"]["temp_timestamp"] = max(start, int(livetime.local_time(time.time()).replace(day=1,hour=0,minute=0,second=0,microsecond=0).timestamp()))
    save_json("/root/bili/files/meta.json", MEMORY["meta"])

# blivedm: 扩展进场 protobuf，只保留欢迎逻辑需要的字段。
@dataclass
class EntryMedal(BaseMessage):
    name: Annotated[str, Field(1)] = ''
    level: Annotated[int, Field(2)] = 0

@dataclass
class EntryUser(BaseMessage):
    uid: Annotated[int, Field(1)] = 0
    medal: Annotated[EntryMedal, Field(3)] = field(default_factory=EntryMedal)

@dataclass
class EntryMessage(BaseMessage):
    uid: Annotated[int, Field(1)] = 0
    uname: Annotated[str, Field(2)] = ''
    msg_type: Annotated[int, Field(5)] = 0
    timestamp: Annotated[int, Field(7)] = 0
    uinfo: Annotated[EntryUser, Field(22)] = field(default_factory=EntryUser)

class Handler(blivedm.BaseHandler):
    def __init__(self):
        """初始化对象需要的队列、参数或缓存。"""
        self.tasks = set()

    def _spawn(self, coro, name):
        """登记独立事件任务，以便退出时等待或清理。"""
        task = asyncio.create_task(self._run_event(coro, name), name=f'event:{name}')
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _run_event(self, coro, name):
        """执行单条事件回调并记录异常。"""
        try:
            await coro
        except Exception as e:
            add_log(f"[直播事件异常] {name}: {type(e).__name__}: {e}")

    async def close(self):
        """等待或结束当前事件处理任务。"""
        tasks = list(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def handle(self, client, command):
        """根据原始事件命令分发到对应处理函数。"""
        cmd = command.get('cmd', '').split(':', 1)[0]
        callbacks = {
            'SUPER_CHAT_MESSAGE': on_sc,
            'USER_TOAST_MSG': handle_toast,
            'ENTRY_EFFECT': on_entry_effect,
            'COMMON_NOTICE_DANMAKU': on_common_notice_danmaku,
            'LIVE': on_live,
            'PREPARING': on_preparing,
        }
        if cmd in callbacks:
            # 保留原业务函数的数据结构；只替换事件来源。
            self._spawn(callbacks[cmd]({'data': command}), cmd)
        elif cmd == 'INTERACT_WORD_V2':
            message = EntryMessage.loads(base64.b64decode(command['data']['pb']))
            decoded = {
                'uname': message.uname,
                'user_info': {
                    'uid': message.uinfo.uid or message.uid,
                    'medal': {'name': message.uinfo.medal.name, 'level': message.uinfo.medal.level},
                },
            }
            self._spawn(interact_word({'data': {'data': {'pb_decoded': decoded}}}), cmd)
        else:
            super().handle(client, command)

    def _on_user_toast_v2(self, client, message):
        # source=2 是伴随付费消息的赠送提示，不重复计入收入。
        """兼容新版大航海通知并避免与旧通知重复统计。"""
        if message.source == 2:
            return
        data = {
            'uid': message.uid, 'username': message.username,
            'guard_level': message.guard_level, 'price': message.price,
            'start_time': message.start_time,
        }
        self._spawn(handle_toast({'data': {'data': data}}), 'USER_TOAST_MSG_V2')

    def _on_gift(self, client: blivedm.BLiveClient, message: web_models.GiftMessage):
        """将库解析的礼物事件交给业务处理。"""
        self._spawn(handle_gift(message), 'SEND_GIFT')

    def _on_danmaku(self, client: blivedm.BLiveClient, message: web_models.DanmakuMessage):
        """将库解析的弹幕事件交给业务处理。"""
        self._spawn(handle_danmaku(message), 'DANMU_MSG')

async def handle_gift(message: web_models.GiftMessage):
    """处理普通礼物、盲盒和相关彩蛋回复。"""
    if config.LIVE_STATUS != 1:
        return
    # data = event['data']['data']
    # uid, gift_name, num = data.get('uid'), data.get('giftName'), data.get('num', 1)
    # uname = data.get('sender_uinfo', {}).get('base', {}).get('name', '用户')
    # blind_data = data.get('blind_gift') or (data.get('batch_combo_send') and data['batch_combo_send'].get('blind_gift'))
    uid = message.uid
    gift_name = message.gift_name
    num = message.num
    uname = message.uname
    blind_data = message.blind_gift_name or None

    if blind_data:
        # original_box_name = blind_data.get('original_gift_name', "盲盒")
        # bg_cost_battery = blind_data.get('original_gift_price', 0) / 100
        # g_profit_battery = blind_data.get('gift_tip_price', 0) / 100
        original_box_name = message.blind_gift_name
        box_cost = message.blind_price / 100
        gift_battery = message.price / 100
        update_box_summary(uid, uname, num, box_cost*num, gift_battery*num, original_box_name)
        save_json("/root/bili/files/box.json", MEMORY["box"])
        update_gift_summary(uid, uname, gift_name, num, gift_battery*num)
        update_all_log(uid, uname, gift_name, gift_battery*num, num)
        add_log(f"[盲盒] {uname} x{num} ({gift_battery*num:.1f} 电池)")

        await box_egg(uid, uname, gift_name, num, box_cost, gift_battery)
        await huli_egg(uid, gift_name)
        await check_gachi_egg(uid, None, gift_battery)
        await check_global_loss_warning(uid, uname)

        if gift_battery >= 1000:
        # if g_profit_battery >= 5000: # for annual
            reply = thank_gift(uid, uname, gift_name, gift_battery)
            if reply:
                await handle_thank_reply(uid, uname, reply)
        MEMORY["meta"]["total_battery"] += gift_battery*num
        await handle_total_gift_reply(YQZ_ID, MEMORY["meta"]["total_battery"])

    else:
        # total_coin = data.get('total_coin', 0)
        # if total_coin > 0:
        #     battery = total_coin / 100
        # else:
        #     battery = (data.get('price', 0) * num) / 100
        
        # single_battery = battery / num if num > 0 else battery
        battery = message.total_coin / 100
        # single_battery = message.price / 100
        single_battery = battery / num if num > 0 else battery
        
        update_gift_summary(uid, uname, gift_name, num, battery)
        update_all_log(uid, uname, gift_name, battery, num)
        add_log(f"[礼物] {uname} {gift_name}x{num} ({battery:.1f} 电池)")

        if battery >= 1000:
            reply = thank_gift(uid, uname, gift_name, single_battery)
            if reply:
                await handle_thank_reply(uid, uname, reply)
        MEMORY["meta"]["total_battery"] += battery
        await gift_egg(uid, uname, gift_name, num, single_battery)
        await huli_egg(uid, gift_name)
        await handle_total_gift_reply(YQZ_ID, MEMORY["meta"]["total_battery"])
        await check_gachi_egg(uid, None, single_battery)

async def handle_danmaku(message: web_models.DanmakuMessage):
    # data = event['data']['info']
    # msg, uid, uname = data[1], data[2][0], data[2][1]
    """识别弹幕查询命令、权限与彩蛋，并交给对应模块。"""
    msg = message.msg
    uid = message.uid
    uname = message.uname

    if msg == "呼叫礼物姬":
        await call_gift(uid, uname)
    elif "呼叫礼物姬@" in msg:
        await call_at_gift(uid, uname, msg)
    elif msg == "查盲盒":
        await call_box(uid, uname, "呼叫盲盒姬")

    elif msg in ["查时长", "查开播时长", "查直播时长"]:
        # if LIVE_STATUS != 1: return
        if uid not in PERMISSION["livetime"]: return
        live_start_timestamp = MEMORY["meta"]["live_time"]
        live_hours, live_mins = await load_livetime(MEMORY["meta"]["temp_timestamp"] or live_start_timestamp, config.LIVE_STATUS)
        if live_hours == 0 and live_mins == 0:
            if config.LIVE_STATUS == 0:
                reply = f"[推送姬]云宝本月还没有直播哦~"
            else:
                reply = f"[推送姬]云宝本月才刚开始直播哦~"
        elif live_hours == 0 and live_mins != 0:
            reply = f"[推送姬]本月云宝已经直播了{live_mins}分钟！继续加油！"
        elif live_hours != 0 and live_mins == 0:
            if live_hours >= 90:
                reply = f"[推送姬]本月云宝已经直播了{live_hours}小时！时长已经达标啦！"
            else:
                reply = f"[推送姬]本月云宝已经直播了{live_hours}小时！继续加油！"
        else:
            if live_hours >= 90:
                reply = f"[推送姬]本月云宝已经直播了{live_hours}小时{live_mins}分钟！时长已经达标啦！"
            else:
                reply = f"[推送姬]本月云宝已经直播了{live_hours}小时{live_mins}分钟！继续加油！"
        if uid == ADMIN_ID:
            await asyncio.sleep(3)
        await reply_queue.put((uid, reply))
        add_log(f"本月开播时长: {live_hours}h{live_mins}min")

    elif msg in ["查本场直播时长", "查本场时长", "查本次直播时长", "查本次时长"]:
        if config.LIVE_STATUS != 1: return
        if uid not in PERMISSION["livetime"]: return
        live_start_timestamp = MEMORY["meta"]["live_time"]
        live_hours, live_mins = await load_livetime_now(live_start_timestamp)
        if live_hours == 0 and live_mins == 0:
            reply = f"[推送姬]云宝才刚开始直播哦~"
        else:
            if live_hours == 0 and live_mins != 0:
                reply = f"[推送姬]本场云宝已经直播了{live_mins}分钟！"
            elif live_hours != 0 and live_mins == 0:
                reply = f"[推送姬]本场云宝已经直播了{live_hours}小时！"
            else:
                reply = f"[推送姬]本场云宝已经直播了{live_hours}小时{live_mins}分钟！"
            if live_hours * 60 + live_mins > 180:
                reply = reply + "要注意休息呀~"
            else:
                reply = reply + "继续加油！"
        if uid == ADMIN_ID:
            await asyncio.sleep(3)
        await reply_queue.put((uid, reply))
        add_log(f"本次开播时长: {live_hours}h{live_mins}min")

    elif msg in ["查今日时长", "查今日直播时长", "查今天时长", "查今天直播时长"]:
        if uid not in PERMISSION["livetime"]: return
        live_start_timestamp = MEMORY["meta"]["live_time"]
        live_hours, live_mins = await load_livetime_today(MEMORY["meta"]["temp_timestamp"] or live_start_timestamp, config.LIVE_STATUS)
        if live_hours == 0 and live_mins == 0:
            if config.LIVE_STATUS == 1:
                reply = f"[推送姬]云宝今天才刚开始直播哦~"
            else:
                reply = f"[推送姬]云宝今天还没有直播哦~"
        else:
            if live_hours == 0 and live_mins != 0:
                reply = f"[推送姬]今天云宝已经直播了{live_mins}分钟！"
            elif live_hours != 0 and live_mins == 0:
                reply = f"[推送姬]今天云宝已经直播了{live_hours}小时！"
            else:
                reply = f"[推送姬]今天云宝已经直播了{live_hours}小时{live_mins}分钟！"
            if live_hours * 60 + live_mins > 180:
                reply = reply + "要注意休息呀~"
            else:
                reply = reply + "继续加油！"
        if uid == ADMIN_ID:
            await asyncio.sleep(3)
        await reply_queue.put((uid, reply))
        add_log(f"今日开播时长: {live_hours}h{live_mins}min")
    
    elif msg in ["查天数", "查开播天数", "查直播天数"]:
        # if LIVE_STATUS != 1: return
        if uid not in PERMISSION["livetime"]: return
        live_start_timestamp = MEMORY["meta"]["live_time"]
        live_days = await load_livedays(live_start_timestamp, config.LIVE_STATUS)
        if live_days == 0:
            reply = f"[推送姬]本月云宝还没有直播天数哦～"
        else:
            if live_days >= 22:
                reply = f"[推送姬]本月云宝已经直播了{live_days}天！天数已经达标啦！"
            else:
                reply = f"[推送姬]本月云宝已经直播了{live_days}天！继续加油！"
        if uid == ADMIN_ID:
            await asyncio.sleep(3)
        await reply_queue.put((uid, reply))
        add_log(f"开播天数: {live_days}")

    # 月度全局盲盒姬
    elif re.search(rf'^呼叫(?:\d{{1,2}}|一|二|三|四|五|六|七|八|九|十|十一|十二)月(.*?)盲盒姬总部$', msg):
        await call_month_all_box(uid, uname, msg)
    
    # 指定uid月度盲盒姬
    elif re.search(rf'^呼叫(?:\d{{1,2}}|一|二|三|四|五|六|七|八|九|十|十一|十二)月(.*?)盲盒姬@(\d+)$', msg):
        await call_month_at_box(uid, uname, msg)
    
    # 月度盲盒姬
    elif re.search(rf'^呼叫(?:\d{{1,2}}|一|二|三|四|五|六|七|八|九|十|十一|十二)月(.*?)盲盒姬$', msg):
        await call_month_box(uid, uname, msg)
    
    # 全局盲盒姬
    elif re.search(rf'^呼叫(.*?)盲盒姬总部$', msg):
        await call_all_box(uid, uname, msg)
    
    # 指定uid盲盒姬
    elif re.search(rf'^呼叫(.*?)盲盒姬@(\d+)$', msg):
        await call_at_box(uid, uname, msg)
    
    # 盲盒姬
    elif re.search(rf'^呼叫(.*?)盲盒姬$', msg):
        await call_box(uid, uname, msg)

    if config.LIVE_STATUS == 1:
        await danmu_egg(uid, msg, DANMU_COUNT)
        update_danmu_log(uid, uname, msg)

async def run_blivedm():
    """连接直播事件流；断线时沿用原重连策略。"""
    while True:
        handler = Handler()
        try:
            async with aiohttp.ClientSession() as session:
                session.cookie_jar.update_cookies({
                    "SESSDATA": SESSDATA,
                    "bili_jct": BILI_JCT,
                    "buvid3": BUVID3,
                })
                client = blivedm.BLiveClient(ROOM_ID, session=session)
                client.set_handler(handler)
                client.start()
                add_log("blivedm WebSocket 已启动")
                try:
                    await client.join()
                finally:
                    await client.stop_and_close()
        except Exception as e:
            add_log(f"[blivedm异常] {type(e).__name__}: {e}")
        finally:
            await handler.close()
        add_log("[blivedm] 监听已退出，5秒后重新连接")
        await asyncio.sleep(5)

# FastAPI & SSL Patch
async def prepare_live_day(timestamp):
    """真实开播前切换已结束的旧业务日，普通重启不调用。"""
    if manual_status_review:
        return
    day = business_date(timestamp)
    if MEMORY["business_date"] != day:
        await reset_daily_data()
    MEMORY["business_date"] = day

async def request_daily_restart():
    """日分界只触发一次；在播时延后，由下播事件完成后再次触发。"""
    if config.LIVE_STATUS == 1 or closing_live or manual_status_review:
        add_log("[日清理] 当前在播、正在结算或待手动核对，保留当前业务日")
        return
    if MEMORY["business_date"] < business_date():
        restart_event.set()

async def reset_daily_data(archive=True):
    """归档成功才清理当日数据；files/state 中的月度时长等持久文件不删除。"""
    if archive:
        run_transfer()
    # 录播时间文件保留到新业务日首次开播，由 write_live_start 决定覆盖。
    MEMORY["business_date"] = business_date()
    MEMORY["day_livetime"] = 0
    for key in ("gift", "box", "all", "danmu"):
        MEMORY[key].clear()
    MEMORY["audience"] = {"total_audience": 0, "interact_cache": []}
    interact_cache.clear()
    processed_records.clear()
    processed_sc_records.clear()
    for key in MEMORY["flags"]:
        if key.startswith("is_"):
            MEMORY["flags"][key] = False
    MEMORY["meta"].update(total_battery=0,total_danmu_cnt_from_start=0,next_threshold=4000,current_gear=0)
    MEMORY["flags"]["dog"] = 0
    config.DISPLAY_MODE = 1
    for key in ("gift", "box", "all", "audience", "meta"):
        save_json(os.path.join(os.path.dirname(__file__), "files", key+".json"), MEMORY[key])
    for name in ("danmu.jsonl", "superchat.jsonl"):
        with open(os.path.join(os.path.dirname(__file__), "files", name), "w"):
            pass
    publish_web_data()

scheduler = AsyncIOScheduler(timezone=TIMEZONE)
restart_event = None

async def update_fans():
    """每分钟查询粉丝数，回到主程序后合并写入网页数据。"""
    follower = await get_fans()
    if follower is not None:
        path = ROOT / "files/state/web.json"
        web = read_json(path)
        web["follower"] = follower
        write_json(path, web)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """注册每天零点、月初零点和08:10的cron任务；退出时保存生日记录。"""
    hotglobal.load_push_times()
    birthday_cache_manage.load_birthday_cache()
    hour, minute = map(int, MIDNIGHT_RESET_TIME.split(':'))
    scheduler.add_job(hotglobal.daily_reset_push_times, 'cron', hour=hour, minute=minute, second=0)
    scheduler.add_job(birthday_cache_manage.daily_reset_birthday_cache, 'cron', hour=hour, minute=minute, second=0)
    scheduler.add_job(cross_month_task, 'cron', day=1, hour=hour, minute=minute, second=0)
    hour, minute = map(int, BUSINESS_DAY_START.split(":"))
    scheduler.add_job(request_daily_restart, "cron", hour=hour, minute=minute, second=0)
    # 首页粉丝数沿用每分钟频率；cron触发，不新增时间轮询。
    scheduler.add_job(update_fans, "cron", minute="*", second=0, max_instances=1, coalesce=True)
    await update_fans()
    scheduler.start()
    yield
    birthday_cache_manage.save_birthday_cache()
    scheduler.shutdown()

app = FastAPI(lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)







#### 热更新辅助函数
def _update_meta_gear(profit):
    """增加电池后检查并更新档位与下一阈值。"""
    threshold = MEMORY["meta"]["next_threshold"]
    gear = MEMORY["meta"]["current_gear"]
    triggered = False

    while profit >= threshold:
        gear += 1
        random_step = random.randint(4000, 5000)
        # random_step = random.randint(30000, 40000)
        threshold += random_step
        triggered = True
        # add_log(f"[礼物姬] 下一电池阈值: {next_t}")
    
    if triggered:
        MEMORY["meta"]["current_gear"] = gear
        MEMORY["meta"]["next_threshold"] = threshold
        add_log(f"[HOT GEAR UPDATE] gear={gear}, next_threshold={threshold}")

def _rollback_meta_gear(profit):
    """删除礼物后按剩余电池回退档位。"""
    threshold = MEMORY["meta"]["next_threshold"]
    gear = MEMORY["meta"]["current_gear"]
    triggered = False

    while gear > 0:
        gear_floor = gear * 4000
        
        if profit < gear_floor:
            gear -= 1
            step = random.randint(4000, 5000)
            # step = random.randint(30000, 40000)
            threshold -= step

            if gear == 0:
                min_next = random.randint(4000, 5000)
                # min_next = random.randint(30000, 40000)
            else:
                min_next = gear * 4000
                # min_next = gear * 30000
            if threshold < min_next:
                threshold = min_next
            triggered = True
        else:
            break

    if triggered:
        MEMORY["meta"]["current_gear"] = gear
        MEMORY["meta"]["next_threshold"] = threshold
        add_log(f"[HOT GEAR ROLLBACK] gear={gear}, next_threshold={threshold}")


#### 热更新，gift_price, blind_cost, blind_profit传单个成本与收益电池数
class HotGiftInput(BaseModel):
    uid: int
    uname: str
    gift_name: str
    gift_price: int
    timestamp: int
    count: int
    is_blind_box: bool = False
    blind_cost: Optional[float] = None
    original_box_name: Optional[str] = None
@app.post("/api/hot_gift")
async def api_hot_gift(data: HotGiftInput):
    """手动修正礼物数据，同时更新统计和网页 JSON。"""
    user_key = str(data.uid)
    total_price = data.gift_price * data.count

    if user_key in MEMORY["gift"]:
        if data.gift_name in MEMORY["gift"][user_key]["gift_list"]:
            MEMORY["gift"][user_key]["gift_list"][data.gift_name] += data.count
        else:
            MEMORY["gift"][user_key]["gift_list"][data.gift_name] = data.count
        MEMORY["gift"][user_key]["profit"] += total_price
    else:
        MEMORY["gift"][user_key] = {
            "uid": data.uid,
            "uname": data.uname,
            "gift_list": {data.gift_name: data.count},
            "profit": total_price
        }

    for _ in range(data.count):
        MEMORY["all"].append({
            "uid": data.uid,
            "uname": data.uname,
            "time": data.timestamp,
            "gift_name": data.gift_name,
            "gift_price": data.gift_price
        })

    if data.is_blind_box:
        profit = data.gift_price
        cost = data.blind_cost if data.blind_cost is not None else 0.0
        count = data.count
        box_name = data.original_box_name or data.gift_name
        update_box_summary(data.uid, data.uname, count, cost*count, profit*count, box_name)
        save_json("/root/bili/files/box.json", MEMORY["box"])

    MEMORY["meta"]["total_battery"] += total_price
    _update_meta_gear(MEMORY["meta"]["total_battery"])
    save_json("/root/bili/files/meta.json", MEMORY["meta"])

    log_suffix = f" [HOT UPDATE (BOX)] {box_name}x{count}]" if data.is_blind_box else ""
    add_log(f"[HOT UPDATE] {data.uname}: {data.gift_name} x {data.count}" + log_suffix)
    return {"status": "success", "message": "Hot update inject completed."}

# 热删除
class DeleteSpecificGiftInput(BaseModel):
    uid: int
    uname: str
    gift_name: str
    gift_price: Union[int, float]
    timestamp: int
    count: int
    is_blind_box: bool = False
    blind_cost: Optional[float] = None
    original_box_name: Optional[str] = None
    
@app.post("/api/delete_specific_gift")
async def api_delete_specific_gift(data: DeleteSpecificGiftInput):
    """删除指定记录，并回退对应累计统计。"""
    user_key = str(data.uid)
    
    target_indices = []
    for i, record in enumerate(MEMORY["all"]):
        record_price = record.get("gift_price", 0)
        price_match = (record_price == data.gift_price) or (isinstance(record_price, (int, float)) and abs(record_price - data.gift_price) < 0.01)
        
        if (record.get("uid") == data.uid and
            record.get("gift_name") == data.gift_name and
            price_match and
            record.get("time") == data.timestamp):
            target_indices.append(i)
            if len(target_indices) >= data.count:
                break
    
    if len(target_indices) < data.count:
        return {"status": "not_found", "message": f"仅找到{len(target_indices)}条记录，需要删除{data.count}条"}
    
    deleted_records = []
    for idx in reversed(target_indices):
        deleted = MEMORY["all"].pop(idx)
        deleted_records.append(deleted)
    
    actual_price = deleted_records[0].get("gift_price", 0)
    deduction = actual_price * data.count
    
    if user_key in MEMORY["gift"]:
        user_data = MEMORY["gift"][user_key]
        current_total = user_data.get("profit", 0)
        
        remaining_total = current_total - deduction
        user_data["profit"] = remaining_total if remaining_total > 0 else 0
        
        gift_list = user_data.get("gift_list", {})
        if data.gift_name in gift_list:
            gift_list[data.gift_name] -= data.count
            if gift_list[data.gift_name] <= 0:
                del gift_list[data.gift_name]
        
        if not gift_list:
            del MEMORY["gift"][user_key]
        else:
            user_data["gift_list"] = gift_list

        if data.is_blind_box:
            profit = actual_price
            cost = data.blind_cost if data.blind_cost is not None else 0.0
            box_name = data.original_box_name or data.gift_name
            # box_name = BOX_MEMORY_MAP.get(box_name, box_name)

            if user_key in MEMORY["box"]:
                box_user = MEMORY["box"][user_key]
                box_user["count"] = max(0, box_user.get("count", 0) - data.count)
                box_user["cost"] = max(0, box_user.get("cost", 0) - cost * data.count)
                box_user["profit"] = max(0, box_user.get("profit", 0) - profit * data.count)

                info = box_user.get("info", {})
                if box_name in info:
                    info[box_name] -= data.count
                    if info[box_name] <= 0:
                        del info[box_name]
                box_user["info"] = info

                cost_detail = box_user.setdefault("cost_detail", {})
                if box_name in cost_detail:
                    cost_detail[box_name] -= cost * data.count
                    if cost_detail[box_name] <= 0:
                        del cost_detail[box_name]
                box_user["cost_detail"] = cost_detail

                profit_detail = box_user.setdefault("profit_detail", {})
                if box_name in profit_detail:
                    profit_detail[box_name] -= profit * data.count
                    if profit_detail[box_name] <= 0:
                        del profit_detail[box_name]
                box_user["profit_detail"] = profit_detail

                if box_user["count"] <= 0 or not box_user.get("info", {}):
                    del MEMORY["box"][user_key]
            
            save_json("/root/bili/files/box.json", MEMORY["box"])

    MEMORY["meta"]["total_battery"] -= deduction
    if MEMORY["meta"]["total_battery"] < 0:
        MEMORY["meta"]["total_battery"] = 0
    _rollback_meta_gear(MEMORY["meta"]["total_battery"])
    
    save_json("/root/bili/files/all.json", MEMORY["all"])
    save_json("/root/bili/files/gift.json", MEMORY["gift"])
    save_json("/root/bili/files/meta.json", MEMORY["meta"])
    
    add_log(f"[HOT DELETE] {data.uname}({data.uid}) {data.gift_name}x{data.count}: "
            f"battery:{deduction}, time:{data.timestamp}")
    
    return {
        "status": "success",
        "deleted_count": data.count,
        "deleted_records": deleted_records,
        "gift_summary_remaining": MEMORY["gift"].get(user_key, "该用户已无记录")
    }

# 热发送弹幕
class SendDanmu(BaseModel):
    msg: str
    at_uid: Optional[int] = None
@app.post("/api/send_danmu")
async def api_send_danmu(data: SendDanmu):
    """将管理员提供的弹幕加入回复队列。"""
    msg = data.msg.strip()
    uid = data.at_uid

    if uid == 0:
        await reply_queue.put((None, msg))
    elif uid == -1:
        await reply_queue.put((YQZ_ID, msg))
    else:
        await reply_queue.put((uid, msg))

    add_log(f"[SEND DANMU] {msg}" + (f" @{uid}" if uid else ""))
    return {"status": "success", "sent": msg, "at_uid": uid}

# 更改STATUS状态
class DisplayModeInput(BaseModel):
    display_mode: int = ModelField(ge=0, le=3)
@app.post("/api/set_display_mode")
async def api_set_display_mode(data: DisplayModeInput):
    """修改展示模式并立即保存，不改变直播状态。"""
    config.DISPLAY_MODE = data.display_mode
    add_log(f"[HOT UPDATE] DISPLAY_MODE set to {config.DISPLAY_MODE}")
    save_json("/root/bili/files/meta.json", MEMORY["meta"])
    return {"status": "success", "current_display_mode": config.DISPLAY_MODE}

# 更改推送姬状态
class PushStatusInput(BaseModel):
    push_status: int = ModelField(ge=0, le=2)
@app.post("/api/push_status")
async def api_push_status(data: PushStatusInput):
    """修改QQ推送三档模式并保存，不改变邮件开关。"""
    hotglobal.PUSH_STATUS = data.push_status
    hotglobal.save_push_times()
    add_log(f"[HOT UPDATE] PUSH_STATUS set to {hotglobal.PUSH_STATUS}")
    return {"status": "success", "current_push_status": hotglobal.PUSH_STATUS}


class EmailEnabledInput(BaseModel):
    email_enabled: bool

@app.post("/api/set_email_enabled")
async def api_set_email_enabled(data: EmailEnabledInput):
    """单独调整邮件开关，QQ 推送档位保持原值。"""
    from mail import set_email_enabled
    set_email_enabled(data.email_enabled)
    return {"email_enabled": data.email_enabled}

## 紧急保存逻辑
def _do_emergency_save(source="unknown"):
    """退出或归档前保存缓冲；已写入弹幕立即清空，避免重复写入。"""
    add_log(f"[EMERGENCY SAVE] Source: {source}")
    try:
        save_json("/root/bili/files/box.json", MEMORY["box"])
        if MEMORY.get("gift"):
            save_json("/root/bili/files/gift.json", MEMORY["gift"])
        if MEMORY.get("all"):
            save_json("/root/bili/files/all.json", MEMORY["all"])
        if MEMORY.get("meta"):
            save_json("/root/bili/files/meta.json", MEMORY["meta"])
        if MEMORY.get("audience"):
            MEMORY["audience"]["interact_cache"] = list(interact_cache)
            # MEMORY["audience"]["birthday_cache"] = list(birthday_cache)
            save_json("/root/bili/files/audience.json", MEMORY["audience"])
        if MEMORY.get("danmu"):
            append_to_jsonl("/root/bili/files/danmu.jsonl", MEMORY["danmu"])
            MEMORY["meta"]["total_danmu_cnt_from_start"] += len(MEMORY["danmu"])
            MEMORY["danmu"].clear()
            save_json("/root/bili/files/meta.json", MEMORY["meta"])
        birthday_cache_manage.save_birthday_cache()
        add_log("[EMERGENCY SAVE] Completed successfully.")
        return True
    except Exception as e:
        add_log(f"[EMERGENCY SAVE FAILED] {e}")
        traceback.print_exc()
        return False


# __main__
async def main():
    """统一管理原有任务；QQ 故障不停止监听，定时重启先停止输入再保存归档。"""
    global qq, restart_event
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    restart_event = asyncio.Event()
    load_json_files()
    await init_get_room_status()
    if not manual_status_review and config.LIVE_STATUS == 0 and MEMORY["business_date"] < business_date():
        await reset_daily_data()
    if not manual_status_review:
        month_data = read_json(livetime.LIVETIME_FILE)
        if month_data["month"] != livetime.local_time(time.time()).strftime("%y%m"):
            await cross_month_task()
    save_json("files/meta.json", MEMORY["meta"])
    qq, qq_monitor = init_optional_qq(NAPCAT_API, TOKEN)
    tasks = [asyncio.create_task(periodic_tasks(),name="periodic"),
             asyncio.create_task(reply_worker(),name="reply"),
             asyncio.create_task(run_blivedm(),name="blivedm")]
    if qq_monitor is not None:
        tasks.extend([asyncio.create_task(supervise_qq(lambda: qq_monitor(qq),"动态监控")),
                      asyncio.create_task(supervise_qq(qq.run_sender,"消息发送"))])
    import uvicorn
    server = uvicorn.Server(uvicorn.Config(app,host="127.0.0.1",port=8000,loop="asyncio"))
    tasks.append(asyncio.create_task(server.serve(),name="uvicorn"))
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT,signal.SIGTERM):
        loop.add_signal_handler(sig,stop.set)
    stop_task = asyncio.create_task(stop.wait())
    restart_task = asyncio.create_task(restart_event.wait())
    try:
        done,_ = await asyncio.wait([*tasks,stop_task,restart_task],return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            if task in tasks:
                task.result()
    finally:
        server.should_exit = True
        for task in [*tasks,stop_task,restart_task]:
            task.cancel()
        await asyncio.gather(*tasks,stop_task,restart_task,return_exceptions=True)
        _do_emergency_save("finally")
    if restart_event.is_set() and not stop.is_set():
        await reset_daily_data()
        os.execv(sys.executable,[sys.executable,os.path.abspath(__file__)])

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        _do_emergency_save("KeyboardInterrupt")
    except Exception as e:
        add_log(f"[UNCAUGHT] {e}")
        traceback.print_exc()
        _do_emergency_save("uncaught_exception")
        raise

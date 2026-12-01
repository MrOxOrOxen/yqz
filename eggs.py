"""彩蛋和条件回复；冷却时间、阈值和用户规则仍按原业务配置。"""
from constants import MEMORY, XIAOZAO_ID, YQZ_ID, gachi_last_time, group_number_last_time, reply_queue
import time
from logger import add_log
from datetime import datetime
from json_handle import save_json
import json
import random

#### 彩蛋设置
async def check_gachi_egg(uid, guard_name, battery):
    """检查特定用户的彩蛋条件与冷却时间。"""
    now = time.time()
    if uid in [503308916, 3493110782887966, 3546860050450636, 129803120, 1224551233] and battery >= 52 and battery < 1000:
        if uid not in gachi_last_time or (now - gachi_last_time[uid] > 600):
            gachi_last_time[uid] = now
            await reply_queue.put((uid, "[礼物姬]唉gachi"))
            add_log(f"[礼物姬] check_gachi_egg")

async def box_egg(uid, uname, gift_name, num, cost, profit):
    """处理盲盒结果触发的彩蛋。"""
    async def huli_box(uid, num):
        if uid == 90437530:
            if str(uid) in MEMORY["box"]:
                current_count = MEMORY["box"][str(uid)]["count"]
                old_count = current_count - num
                for i in range(int(old_count) + 1, int(current_count) + 1):
                    if i % 50 == 10:
                        await reply_queue.put((uid, "[盲盒姬]狐狸老师你又在抽盲盒喔，休息一下好不好"))
                        add_log("[盲盒姬] huli_box")
                        break

    async def yqz_box(uid, num):
        if uid == XIAOZAO_ID:
            if str(uid) in MEMORY["box"]:
                current_count = MEMORY["box"][str(uid)]["count"]
                old_count = current_count - num
                for i in range(int(old_count) + 1, int(current_count) + 1):
                    if i % 50 == 1:
                        await reply_queue.put((uid, "[盲盒姬]云宝你也在抽盲盒喔"))
                        add_log("[盲盒姬] yqz_box")
                        break
    
    await huli_box(uid, num)
    await yqz_box(uid, num)

async def huli_egg(uid, gift_name):
    """处理指定用户礼物相关彩蛋。"""
    if uid != 90437530:
        return
    else:
        if MEMORY["flags"]["is_huli_egg_sent"]:
            return
        try:
            user_data = MEMORY["gift"].get(str(90437530), {})
            if user_data.get("profit", 0) > 1000 and gift_name != "总督":
                await reply_queue.put((uid, "[礼物姬]狐狸，你的总督不要啦？？！！"))
                add_log("[礼物姬] 狐狸又在送礼物")
                MEMORY["flags"]["is_huli_egg_sent"] = True
                save_json("/root/bili/files/meta.json", MEMORY["meta"])
        except Exception:
            return

async def check_global_loss_warning(uid, uname):
    """检查全体盲盒盈亏是否达到提醒阈值。"""
    user_key = str(uid)
    if MEMORY["flags"].get("is_loss_warning_sent", False):
        return

    if MEMORY["flags"].get("is_whole_profit_msg_sent", False):
        return

    if user_key not in MEMORY["box"]:
        return

    user_data = MEMORY["box"][user_key]
    personal_net = user_data.get("profit", 0) - user_data.get("cost", 0)

    if not user_data.get("is_personal_loss_egg_sent", False):
        if personal_net <= -1000:
            egg_msg = f"[盲盒姬]不赌盲盒不吃亏，一赌盲盒万事悲，哎"
            await reply_queue.put((uid, egg_msg))

            MEMORY["box"][user_key]["is_personal_loss_egg_sent"] = True
            save_json("/root/bili/files/box.json", MEMORY["box"])
            add_log(f"[盲盒姬] {uname} 净亏损超过阈值")

    total_net = sum(u["profit"] - u["cost"] for u in MEMORY["box"].values())
    
    if total_net <= -15000:
        warning_msg = f"[盲盒姬]天台拥挤不要插队，觉得风大的老板走后面楼梯下楼谢谢"
        await reply_queue.put((None, warning_msg))
        
        MEMORY["flags"]["is_loss_warning_sent"] = True
        save_json("/root/bili/files/meta.json", MEMORY["meta"])
        add_log(f"[盲盒姬] total_net < -15000")

    if total_net >= 15000:
        msg = f"[盲盒姬]ohhhhhhhhhh转运了转运了！云崎早的直播间竟然欧起来了!！"
        await reply_queue.put((YQZ_ID, msg))
        MEMORY["flags"]["is_whole_profit_msg_sent"] = True
        save_json("/root/bili/files/meta.json", MEMORY["meta"])
        add_log(f"[盲盒姬] total_net > 15000")

# danmu_egg不可热修改
async def danmu_egg(uid, msg, count):
    """检查生日、日期和关键词等弹幕彩蛋。"""
    async def birthday():
        if datetime.now().strftime("%m%d") != "0503":
            return False

        if MEMORY["flags"]["is_birthday_msg_sent"] == True:
            return False

        try:
            total_count = MEMORY["meta"].get("total_danmu_cnt_from_start", 0) + len(MEMORY["danmu"])
            if total_count >= 30:
                MEMORY["flags"]["is_birthday_msg_sent"] = True
                save_json("/root/bili/files/meta.json", MEMORY["meta"])
                birthday_msg = "[卡米宝宝]今天是全世界最最最可爱的云崎早的生日，让我们祝云宝生日快乐！"
                await reply_queue.put((YQZ_ID, birthday_msg))
                add_log("[卡米宝宝] birthday")
        except Exception as e:
            print(f"统计弹幕失败: {e}")
            return False


    async def kfc():
        if datetime.now().weekday() != 3:
            return False

        if datetime.now().hour < 12:
            return False

        if MEMORY["flags"]["is_kfc_msg_sent"] == True:
            return False

        try:
            total_count = MEMORY["meta"].get("total_danmu_cnt_from_start", 0) + len(MEMORY["danmu"])

            if total_count >= count:
                MEMORY["flags"]["is_kfc_msg_sent"] = True
                save_json("/root/bili/files/meta.json", MEMORY["meta"])
                kfc_msg = "[礼物姬]疯狂疯狂星期四，早崎鸭一只九块九"
                await reply_queue.put((YQZ_ID, kfc_msg))
                add_log(f"[礼物姬] kfc")
        except Exception as e:
            print(f"统计弹幕失败: {e}")
            return False

    async def castle():
        if datetime.now().weekday() != 4:
            return False

        if datetime.now().hour < 12:
            return False

        if MEMORY["flags"]["is_castle_msg_sent"] == True:
            return False

        try:
            total_count = MEMORY["meta"].get("total_danmu_cnt_from_start", 0) + len(MEMORY["danmu"])
            if total_count >= count:
                MEMORY["flags"]["is_castle_msg_sent"] = True
                save_json("/root/bili/files/meta.json", MEMORY["meta"])
                castle_msg = "[盲盒姬]今天星期五！戒赌所来开会啦！"
                if 90437530 in MEMORY["audience"]["interact_cache"]:
                    await reply_queue.put((90437530, castle_msg))
                else:
                    await reply_queue.put((YQZ_ID, castle_msg))
                add_log(f"[盲盒姬] castle")

        except Exception as e:
            print(f"统计弹幕失败: {e}")
            return False

    async def oil():
        if MEMORY["flags"]["is_oil_msg_sent"] == True:
            return False

        if 15247674 in MEMORY["audience"]["interact_cache"]:
            return False

        try:
            total_count = MEMORY["meta"].get("total_danmu_cnt_from_start", 0) + len(MEMORY["danmu"])
            if total_count >= count:
                MEMORY["flags"]["is_oil_msg_sent"] = True
                save_json("/root/bili/files/meta.json", MEMORY["meta"])
                oil_msg = "[云崎早的闹钟]提醒喵！记得吃鱼油喵！"
                await reply_queue.put((YQZ_ID, oil_msg))
                add_log(f"[云崎早的闹钟] oil")

        except Exception as e:
            print(f"统计弹幕失败: {e}")
            return False

    async def group_number(uid, msg):
        global group_number_last_time
        if msg == "查询粉丝群" or msg == "查询粉丝群号" or msg == "粉丝群号":
            group_number_now_time = time.time()
            if group_number_now_time - group_number_last_time > 10:
                reply = "[推送姬]粉丝群号是572530723，欢迎早崎鸭加入！"
                group_number_last_time = group_number_now_time
                await reply_queue.put((int(uid), reply))
                add_log("[推送姬]粉丝群号")
            else:
                return

    await birthday()
    await kfc()
    await castle()
    await oil()
    await group_number(uid, msg)

    # await gachi_combo()
    # await question_mark_combo()
    # await circle_combo()
    # await good_night_combo()
    # await haha_combo()

    

async def gift_egg(uid, uname, gift_name, num, single_battery):
    """保留普通礼物彩蛋入口。"""
    pass

async def sc_egg(uid, uname, battery, message):
    """处理SC内容触发的彩蛋。"""
    async def shennai(uid, message):
        keywords = ["购", "溜", "狗", "66", "√", "遛"]
        if uid == 51422524 and any(k in message for k in keywords):
            MEMORY["flags"]["dog"] += 1
            save_json("/root/bili/files/meta.json", MEMORY["meta"])
            dog_msg = f"[礼物姬]每日遛狗（{MEMORY['flags']['dog']}/1）"
            await reply_queue.put((uid, dog_msg))
            add_log(f"[礼物姬] shennai")
    
    await shennai(uid, message)

async def guard_egg(uid, uname, guard_name, price, cnt):
    # 由于thank_guard中@的人不一样，需要单独列出
    """处理大航海购买触发的感谢和彩蛋。"""
    async def birthday_thank_guard(uid, uname, guard_name):
        if guard_name == "总督":
            if uid == 129803120:
                reply = "[from 庄生梦方宜]云宝，生日快乐！你这么好，值得这世上所有温柔的对待！"
                await reply_queue.put((YQZ_ID, reply))
            else:
                reply1 = "[礼物姬]哇谢谢早崎鸭大人的……不对这是什么？！这不会是总督吧！！！"
                reply2 = "[礼物姬]哇呜呜呜呜呜谢谢老板的总督，这也是给我的生日礼物吗 T_T！"
                reply3 = "[礼物姬]云崎早有你真的好幸福好幸福！生日同乐！！"
                await reply_queue.put((uid, reply1))
                await reply_queue.put((uid, reply2))
                await reply_queue.put((uid, reply3))
            add_log("[礼物姬] 总督")
        elif guard_name == "提督":
            if uid == 129803120:
                reply = "[from 庄生梦方宜]我会一直在这里，看你发光，也等你休息。"
                await reply_queue.put((YQZ_ID, reply))
            else:
                reply1 = "[礼物姬]哇谢谢早崎鸭大人的提督！提督大人生日同乐！"
                reply2 = "[礼物姬]谢谢你愿意给云崎早分一口生日蛋糕！！"
                await reply_queue.put((uid, reply1))
                await reply_queue.put((uid, reply2))
        elif guard_name == "舰长" and uid != 671139769:
            if uid == 129803120:
                reply = "[from 庄生梦方宜]新的一岁，愿你被人爱，也被人照顾。"
                await reply_queue.put((YQZ_ID, reply))
            else:
                reply = "[礼物姬]谢谢早崎鸭大人的舰长！生日同乐！不死族又可以+1了！！"
                await reply_queue.put((uid, reply))
        else:
            pass
        add_log(f"[礼物姬]感谢{uname}的{guard_name}")

    async def annual_thank_guard(uid, uname, guard_name):
        if guard_name == "舰长":
            reply = "[礼物姬]感谢上舰！让我们今后依旧风雨同行，携手共度！"
            await reply_queue.put((uid, reply))
        elif guard_name == "提督":
            reply1 = "[礼物姬]感谢早崎鸭大人的提督！你的支持与信任是我最宝贵的礼物！"
            reply2 = "[礼物姬]以后我们也要一起走下去呀！"
            await reply_queue.put((uid, reply1))
            await reply_queue.put((uid, reply2))
        elif guard_name == "总督":
            reply1 = "[礼物姬]感谢早崎鸭大人的总督！！我的天呢竟然还有总督！"
            reply2 = "[礼物姬]我没准备这段词啊啊啊啊！"
            reply3 = "[礼物姬]能遇到你是我最幸运的事，以后让我跟随你吧大人！！"
            await reply_queue.put((uid, reply1))
            await reply_queue.put((uid, reply2))
            await reply_queue.put((uid, reply3))
        add_log(f"[礼物姬] 感谢{uname}的{guard_name}")

    # await birthday_thank_guard(uid, uname, guard_name)
    # await annual_thank_guard(uid, uname, guard_name)
    pass
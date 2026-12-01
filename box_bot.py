"""盲盒查询与汇总：按用户、全体、当天或月份计算，保留原命令及计算规则。"""
from constants import ADMIN_ID, CN_MONTHS, MEMORY, PERMISSION, asyncio, credential, last_query_time, reply_queue
from logger import add_log
from bilibili_api import user
import re, os, json
from datetime import datetime
import time
import asyncio

# 呼叫盲盒姬
async def call_box(uid, uname, msg):
    """查询指定用户当天的盲盒统计。"""
    global last_query_time
    now = time.time()
    user_key = str(uid)
    if user_key in last_query_time and now - last_query_time[user_key] < 10:
        return

    if uid == ADMIN_ID:
        add_log("[盲盒姬] 卡米宝宝触发盲盒姬")
        await asyncio.sleep(3)

    box_name = extract_type(msg)
    # reply_box_name = BOX_MEMORY_MAP.get(box_name, "盲盒")
    reply_box_name = box_name

    data_type = "box" if box_name == "盲盒" else "gift"

    if data_type == "box":
        cnt, cost, profit = await load_daily_data(uid, data_type, box_name=box_name, check_user_type="single")
        net = profit - cost
    elif data_type == "gift":
        base_box_name = re.sub(r'(盲盒)+$', '', reply_box_name.strip())
        cnt, cost, profit = await load_daily_data(uid, data_type, box_name=base_box_name, check_user_type="single")
        net = profit - cost
        if cnt == 0:
            retry_box_name = f"{base_box_name}盲盒"
            retry_cnt, retry_cost, retry_profit = await load_daily_data(uid, data_type, box_name=retry_box_name, check_user_type="single")
            if retry_cnt > 0:
                box_name = retry_box_name
                cnt, cost, profit = retry_cnt, retry_cost, retry_profit
                net = profit - cost
                reply_box_name = f"{base_box_name}盲盒"
            else:
                if reply_box_name.strip().endswith("盲盒"):
                    reply_box_name = reply_box_name.strip()
                else:
                    reply_box_name = f"{reply_box_name}盲盒"

    if cnt > 0:
        if uid == ADMIN_ID:
            reply = f"[盲盒姬]卡米宝宝今天已抽取{cnt}个{reply_box_name}，净收益{net:.0f}电池"
        else:
            reply = f"[盲盒姬]{uname}老师今天已抽取{cnt}个{reply_box_name}，净收益{net:.0f}电池"

        if net < -10000:
            reply += "!？"
        elif net < -2000:
            reply += "？"
        elif net > 10000:
            reply += "?！"
        elif net > 2000:
            reply += "!！"
        else:
            reply += "！"
    
    elif cnt == 0:
        if uid == ADMIN_ID:
            reply = f"[盲盒姬]卡米宝宝今天还没有开过{reply_box_name}哦"
        else:
            reply = f"[盲盒姬]{uname}老师今天还没有开过{reply_box_name}哦"
    
    if len(reply) <= 40:
        await reply_queue.put((uid, reply))
    else:
        part1 = reply[:40]
        part2 = "[盲盒姬]" + reply[40:]
        await reply_queue.put((uid, part1))
        await reply_queue.put((uid, part2))

    add_log(f"[盲盒姬] 回复 {uname}")
    last_query_time[user_key] = now

# 呼叫盲盒姬总部
async def call_all_box(uid, uname, msg):
    """查询当天全体盲盒汇总。"""
    global last_query_time
    now = time.time()
    user_key = str(uid)
    if user_key in last_query_time and now - last_query_time[user_key] < 10:
        return

    if uid == ADMIN_ID:
        add_log("[盲盒姬] 卡米宝宝触发全局盲盒姬")
        await asyncio.sleep(3)
    
    box_name = extract_type(msg)
    # reply_box_name = BOX_MEMORY_MAP.get(box_name, "盲盒")
    reply_box_name = box_name

    data_type = "box" if box_name == "盲盒" else "gift"

    if data_type == "box":
        cnt, cost, profit = await load_daily_data(uid, data_type, box_name=box_name, check_user_type="all")
        net = profit - cost
    elif data_type == "gift":
        base_box_name = re.sub(r'(盲盒)+$', '', reply_box_name.strip())
        cnt, cost, profit = await load_daily_data(uid, data_type, box_name=base_box_name, check_user_type="all")
        net = profit - cost
        if cnt == 0:
            retry_box_name = f"{base_box_name}盲盒"
            retry_cnt, retry_cost, retry_profit = await load_daily_data(uid, data_type, box_name=retry_box_name, check_user_type="all")
            if retry_cnt > 0:
                box_name = retry_box_name
                cnt, cost, profit = retry_cnt, retry_cost, retry_profit
                net = profit - cost
                reply_box_name = f"{base_box_name}盲盒"
            else:
                if reply_box_name.strip().endswith("盲盒"):
                    reply_box_name = reply_box_name.strip()
                else:
                    reply_box_name = f"{reply_box_name}盲盒"

    if cnt > 0:
        reply = f"[盲盒姬]今天全场已抽取{cnt}个{reply_box_name}，净收益{net:.0f}电池"

        if net < -20000:
            reply += "!？"
        elif net < -4000:
            reply += "？"
        elif net > 20000:
            reply += "?！"
        elif net > 4000:
            reply += "!！"
        else:
            reply += "！"
    
    elif cnt == 0:
        reply = f"[盲盒姬]今天还没有人开过{reply_box_name}哦"
    
    if len(reply) <= 40:
        await reply_queue.put((uid, reply))
    else:
        part1 = reply[:40]
        part2 = "[盲盒姬]" + reply[40:]
        await reply_queue.put((uid, part1))
        await reply_queue.put((uid, part2))

    add_log(f"[盲盒姬] 全局回复 {uname}")
    last_query_time[user_key] = now

# 指定uid盲盒姬
async def call_at_box(uid, uname, msg):
    """解析被提及用户并查询其盲盒统计。"""
    global last_query_time
    now = time.time()
    user_key = str(uid)
    if user_key in last_query_time and now - last_query_time[user_key] < 10:
        return

    if uid not in PERMISSION["at"]:
        return

    if uid == ADMIN_ID:
        add_log("[盲盒姬] 卡米宝宝触发盲盒姬")
        await asyncio.sleep(3)

    at_match = re.search(r'@(\d+)$', msg)
    target_key = at_match.group(1) if at_match else "0"
    clean_msg = re.sub(r'@\d+$', '', msg)

    user_data = MEMORY["box"].get(target_key)
    if user_data:
        target_uid = user_data.get("uid", 0)
        target_name = user_data.get("uname", "您指定的")
    else:
        target_uid = int(target_key.strip())
        try:
            u = user.User(target_uid, credential=credential)
            to_check_info = await u.get_user_info()
            target_name = to_check_info.get("name", "您指定的")
        except Exception as e:
            target_name = "Default"
            print(f"ERROR when loading to_check_uname: {e}")

    box_name = extract_type(clean_msg)
    # reply_box_name = BOX_MEMORY_MAP.get(box_name, "盲盒")
    reply_box_name = box_name

    data_type = "box" if box_name == "盲盒" else "gift"

    if data_type == "box":
        cnt, cost, profit = await load_daily_data(target_uid, data_type, box_name=box_name, check_user_type="single")
        net = profit - cost
    elif data_type == "gift":
        base_box_name = re.sub(r'(盲盒)+$', '', reply_box_name.strip())
        cnt, cost, profit = await load_daily_data(target_uid, data_type, box_name=base_box_name, check_user_type="single")
        net = profit - cost
        if cnt == 0:
            retry_box_name = f"{base_box_name}盲盒"
            retry_cnt, retry_cost, retry_profit = await load_daily_data(target_uid, data_type, box_name=retry_box_name, check_user_type="single")
            if retry_cnt > 0:
                box_name = retry_box_name
                cnt, cost, profit = retry_cnt, retry_cost, retry_profit
                net = profit - cost
                reply_box_name = f"{base_box_name}盲盒"
            else:
                if reply_box_name.strip().endswith("盲盒"):
                    reply_box_name = reply_box_name.strip()
                else:
                    reply_box_name = f"{reply_box_name}盲盒"

    if cnt > 0:
        if target_uid == ADMIN_ID:
            reply = f"[盲盒姬]卡米宝宝今天已抽取{cnt}个{reply_box_name}，净收益{net:.0f}电池"
        else:
            reply = f"[盲盒姬]{target_name}老师今天已抽取{cnt}个{reply_box_name}，净收益{net:.0f}电池"

        if net < -10000:
            reply += "!？"
        elif net < -2000:
            reply += "？"
        elif net > 10000:
            reply += "?！"
        elif net > 2000:
            reply += "!！"
        else:
            reply += "！"
    
    elif cnt == 0:
        if target_uid == ADMIN_ID:
            reply = f"[盲盒姬]卡米宝宝今天还没有开过{reply_box_name}哦"
        else:
            reply = f"[盲盒姬]{target_name}老师今天还没有开过{reply_box_name}哦"
    
    if len(reply) <= 40:
        await reply_queue.put((uid, reply))
    else:
        part1 = reply[:40]
        part2 = "[盲盒姬]" + reply[40:]
        await reply_queue.put((uid, part1))
        await reply_queue.put((uid, part2))

    add_log(f"[盲盒姬] 回复 {uname}（指定查询用户: {target_name}）")
    last_query_time[user_key] = now

# 月度盲盒姬
async def call_month_box(uid, uname, msg):
    """查询指定用户的月度盲盒数据。"""
    global last_query_time
    add_log(f"[盲盒姬] {uname}触发月份盲盒姬")
    now = time.time()
    user_key = str(uid)
    if user_key in last_query_time and now - last_query_time[user_key] < 10:
        return

    if uid == ADMIN_ID:
        add_log("[盲盒姬] 卡米宝宝触发盲盒姬")
        await asyncio.sleep(3)

    month, box_name = extract_month_and_type(msg)
    
    if month is None:
        return

    # reply_box_name = BOX_MEMORY_MAP.get(box_name, "盲盒")
    reply_box_name = box_name

    year = datetime.now().year
    data_type = "box" if box_name == "盲盒" else "gift"

    if data_type == "box":
        month_cnt, month_cost, month_profit = await load_month_data(uid, month, year, data_type, box_name=box_name, check_user_type="single")
        month_net = month_profit - month_cost
        
    elif data_type == "gift":
        base_box_name = re.sub(r'(盲盒)+$', '', reply_box_name.strip())
        month_cnt, month_cost, month_profit = await load_month_data(uid, month, year, data_type, box_name=base_box_name, check_user_type="single")
        month_net = month_profit - month_cost
        if month_cnt == 0:
            retry_box_name = f"{base_box_name}盲盒"
            retry_cnt, retry_cost, retry_profit = await load_month_data(uid, month, year, data_type, box_name=retry_box_name, check_user_type="single")
            if retry_cnt > 0:
                box_name = retry_box_name
                month_cnt, month_cost, month_profit = retry_cnt, retry_cost, retry_profit
                month_net = month_profit - month_cost
                reply_box_name = f"{base_box_name}盲盒"
            else:
                if reply_box_name.strip().endswith("盲盒"):
                    reply_box_name = reply_box_name.strip()
                else:
                    reply_box_name = f"{reply_box_name}盲盒"
    
    if month_cnt > 0:
        if uid == ADMIN_ID:
            reply = f"[盲盒姬]卡米宝宝{month}月已抽取{month_cnt}个{reply_box_name}，净收益{month_net:.0f}电池"
        else:
            reply = f"[盲盒姬]{uname}老师{month}月已抽取{month_cnt}个{reply_box_name}，净收益{month_net:.0f}电池"
    
        if month_net < -50000:
            reply += "!？"
        elif month_net < -10000:
            reply += "？"
        elif month_net > 50000:
            reply += "?！"
        elif month_net > 10000:
            reply += "!！"
        else:
            reply += "！"

    elif month_cnt == 0:
        if uid == ADMIN_ID:
            reply = f"[盲盒姬]卡米宝宝{month}月还没有抽取过{reply_box_name}哦"
        else:
            reply = f"[盲盒姬]{uname}老师{month}月还没有抽取过{reply_box_name}哦"
    
    if len(reply) <= 40:
        await reply_queue.put((uid, reply))
    else:
        part1 = reply[:40]
        part2 = "[盲盒姬]" + reply[40:]
        await reply_queue.put((uid, part1))
        await reply_queue.put((uid, part2))
    
    add_log(f"[盲盒姬] 发送月份统计")
    last_query_time[user_key] = now

# 月度全局盲盒姬
async def call_month_all_box(uid, uname, msg):
    """查询指定月份的全体盲盒数据。"""
    global last_query_time
    add_log(f"[盲盒姬] {uname}触发全局月份盲盒姬")
    now = time.time()
    user_key = str(uid)
    if user_key in last_query_time and now - last_query_time[user_key] < 10:
        return

    if uid == ADMIN_ID:
        add_log("[盲盒姬] 卡米宝宝触发全局盲盒姬")
        await asyncio.sleep(3)

    month, box_name = extract_month_and_type(msg)
    if month is None:
        return

    # reply_box_name = BOX_MEMORY_MAP.get(box_name, "盲盒")
    reply_box_name = box_name

    year = datetime.now().year
    data_type = "box" if box_name == "盲盒" else "gift"

    if data_type == "box":
        month_cnt, month_cost, month_profit = await load_month_data(uid, month, year, data_type, box_name=box_name, check_user_type="all")
        month_net = month_profit - month_cost
    elif data_type == "gift":
        base_box_name = re.sub(r'(盲盒)+$', '', reply_box_name.strip())
        month_cnt, month_cost, month_profit = await load_month_data(uid, month, year, data_type, box_name=base_box_name, check_user_type="all")
        month_net = month_profit - month_cost
        if month_cnt == 0:
            retry_box_name = f"{base_box_name}盲盒"
            retry_cnt, retry_cost, retry_profit = await load_month_data(uid, month, year, data_type, box_name=retry_box_name, check_user_type="all")
            if retry_cnt > 0:
                box_name = retry_box_name
                month_cnt, month_cost, month_profit = retry_cnt, retry_cost, retry_profit
                month_net = month_profit - month_cost
                reply_box_name = f"{base_box_name}盲盒"
            else:
                if reply_box_name.strip().endswith("盲盒"):
                    reply_box_name = reply_box_name.strip()
                else:
                    reply_box_name = f"{reply_box_name}盲盒"
    if month_cnt > 0:
        reply = f"[盲盒姬]{month}月全场已抽取{month_cnt}个{reply_box_name}，净收益{month_net:.0f}电池"

        if month_net < -50000:
            reply += "!？"
        elif month_net < -10000:
            reply += "？"
        elif month_net > 50000:
            reply += "?！"
        elif month_net > 10000:
            reply += "!！"
        else:
            reply += "！"
        
        if len(reply) <= 40:
            await reply_queue.put((uid, reply))
        else:
            part1 = reply[:40]
            part2 = "[盲盒姬]" + reply[40:]
            await reply_queue.put((uid, part1))
            await reply_queue.put((uid, part2))

    elif month_cnt == 0:
        reply = f"[盲盒姬]{month}月还没有人抽取过{reply_box_name}哦"
        await reply_queue.put((uid, reply))
    
    add_log(f"[盲盒姬] 发送月份全局统计")
    last_query_time[user_key] = now

# 指定uid月度盲盒姬
async def call_month_at_box(uid, uname, msg):
    """查询被提及用户的月度盲盒数据。"""
    global last_query_time
    now = time.time()
    user_key = str(uid)
    if user_key in last_query_time and now - last_query_time[user_key] < 10:
        return

    if uid not in PERMISSION["at"]:
        return

    if uid == ADMIN_ID:
        add_log("[盲盒姬] 卡米宝宝触发盲盒姬")
        await asyncio.sleep(3)

    at_match = re.search(r'@(\d+)$', msg)
    target_key = at_match.group(1) if at_match else "0"
    clean_msg = re.sub(r'@\d+$', '', msg)

    user_data = MEMORY["box"].get(target_key)
    if user_data:
        target_uid = user_data.get("uid", 0)
        target_name = user_data.get("uname", "您指定的")
    else:
        target_uid = int(target_key.strip())
        try:
            u = user.User(target_uid, credential=credential)
            to_check_info = await u.get_user_info()
            target_name = to_check_info.get("name", "您指定的")
        except Exception as e:
            target_name = "Default"
            print(f"ERROR when loading to_check_uname: {e}")

    month, box_name = extract_month_and_type(clean_msg)

    if month is None:
        return

    # reply_box_name = BOX_MEMORY_MAP.get(box_name, "盲盒")
    reply_box_name = box_name

    year = datetime.now().year
    data_type = "box" if box_name == "盲盒" else "gift"
    if data_type == "box":
        month_cnt, month_cost, month_profit = await load_month_data(target_uid, month, year, data_type, box_name=box_name, check_user_type="single")
        month_net = month_profit - month_cost
    elif data_type == "gift":
        base_box_name = re.sub(r'(盲盒)+$', '', reply_box_name.strip())
        month_cnt, month_cost, month_profit = await load_month_data(target_uid, month, year, data_type, box_name=base_box_name, check_user_type="single")
        month_net = month_profit - month_cost
        if month_cnt == 0:
            retry_box_name = f"{base_box_name}盲盒"
            retry_cnt, retry_cost, retry_profit = await load_month_data(target_uid, month, year, data_type, box_name=retry_box_name, check_user_type="single")
            if retry_cnt > 0:
                box_name = retry_box_name
                month_cnt, month_cost, month_profit = retry_cnt, retry_cost, retry_profit
                month_net = month_profit - month_cost
                reply_box_name = f"{base_box_name}盲盒"
            else:
                if reply_box_name.strip().endswith("盲盒"):
                    reply_box_name = reply_box_name.strip()
                else:
                    reply_box_name = f"{reply_box_name}盲盒"
    if month_cnt > 0:
        if target_uid == ADMIN_ID:
            reply = f"[盲盒姬]卡米宝宝{month}月已抽取{month_cnt}个{reply_box_name}，净收益{month_net:.0f}电池"
        else:
            reply = f"[盲盒姬]{target_name}老师{month}月已抽取{month_cnt}个{reply_box_name}，净收益{month_net:.0f}电池"

        if month_net < -50000:
            reply += "!？"
        elif month_net < -10000:
            reply += "？"
        elif month_net > 50000:
            reply += "?！"
        elif month_net > 10000:
            reply += "!！"
        else:
            reply += "！"

    elif month_cnt == 0:
        if target_uid == ADMIN_ID:
            reply = f"[盲盒姬]卡米宝宝{month}月还没有抽取过{reply_box_name}哦"
        else:
            reply = f"[盲盒姬]{target_name}老师{month}月还没有抽取过{reply_box_name}哦"
    
    if len(reply) <= 40:
        await reply_queue.put((uid, reply))
    else:
        part1 = reply[:40]
        part2 = "[盲盒姬]" + reply[40:]
        await reply_queue.put((uid, part1))
        await reply_queue.put((uid, part2))
    
    add_log(f"[盲盒姬] 回复 {uname}（指定查询用户：{target_name}）")
    last_query_time[user_key] = now


#################################
# 辅助函数
def box_calculate(user_key, daily_data, check_user_type):
    # check_user_type: "single" or "all"
    """按原公式计算单条盲盒记录的收益。"""
    daily_cnt, daily_cost, daily_profit = 0, 0, 0
    if check_user_type == "single":
        for key, value in daily_data.items():
            if key == user_key:
                daily_cnt += value.get("count", 0)
                daily_cost += value.get("cost", 0)
                daily_profit += value.get("profit", 0)
                break
    else:
        for key, value in daily_data.items():
            daily_cnt += value.get("count", 0)
            daily_cost += value.get("cost", 0)
            daily_profit += value.get("profit", 0)

    return daily_cnt, daily_cost, daily_profit

def boxn_calculate(user_key, daily_data, box_name, check_user_type):
    # box_list = globals().get(f"BOX_LIST_{n}", {})
    """汇总多条盲盒记录的投入、产出和盈亏。"""
    daily_cnt, daily_cost, daily_profit = 0, 0, 0
    # single_cost = [50, 500, 150, 250, 250, 90, 90, 500, 90, 90]
    '''
    if check_user_type == "single":
        for key, value in daily_data.items():
            if key == uid_str:
                for gift_name, cnt in value.get("gift_list", {}).items():
                    if gift_name in box_list:
                        price = box_list[gift_name]
                        daily_cnt += cnt
                        daily_cost += cnt * single_cost[n-1]
                        daily_profit += cnt * price
    else:
        for key, value in daily_data.items():
            for gift_name, cnt in value.get("gift_list", {}).items():
                if gift_name in box_list:
                    price = box_list[gift_name]
                    daily_cnt += cnt
                    daily_cost += cnt * single_cost[n-1]
                    daily_profit += cnt * price

    return daily_cnt, daily_cost, daily_profit
    '''

    if check_user_type == "single":
        user_data = daily_data.get(user_key)
        if user_data:
            daily_cnt = user_data.get("info", {}).get(box_name, 0)
            daily_cost = user_data.get("cost_detail", {}).get(box_name, 0)
            daily_profit = user_data.get("profit_detail", {}).get(box_name, 0)
    else:
        for key, value in daily_data.items():
            daily_cnt += value.get("info", {}).get(box_name, 0)
            daily_cost += value.get("cost_detail", {}).get(box_name, 0)
            daily_profit += value.get("profit_detail", {}).get(box_name, 0)

    return daily_cnt, daily_cost, daily_profit

async def load_month_data(uid, month, year, data_type, box_name="盲盒", check_user_type="single"):
    # data_type(str): "box", "gift"
    """读取指定月份的历史记录并合并。"""
    month_cnt = 0
    month_cost = 0
    month_profit = 0
    user_key = str(uid)

    now = datetime.now()
    if month > now.month:
        year -= 1
    year = year % 100
    month_str = f"{month:02d}"

    pattern = re.compile(rf'box{year}{month_str}(\d{{2}})\.json')
    all_data = {}
    files_dir = f"/root/bili/history_files/box/"

    if not os.path.exists(files_dir):
        return (0, 0, 0)

    for filename in os.listdir(files_dir):
        match = pattern.match(filename)
        if not match:
            continue

        if filename == "box" + MEMORY["business_date"].replace("-", "")[2:] + ".json":
            continue  # 当前业务日以 files 中的完整数据为准，不重复加归档快照。
        day = int(match.group(1))
        try:
            with open(files_dir + filename, "r", encoding="utf-8") as f:
                daily_data = json.load(f)
        except Exception as e:
            print(f"Error when loading {filename}: {e}")
            continue

        if data_type == "box":
            daily_cnt, daily_cost, daily_profit = box_calculate(user_key, daily_data, check_user_type=check_user_type)
            
        # elif data_type == "gift" and box_name in GIFT_BOX_MAP:
        elif data_type == "gift" and box_name != "盲盒":
            # full_box_name = BOX_MEMORY_MAP.get(box_name, box_name)
            full_box_name = box_name
            daily_cnt, daily_cost, daily_profit = boxn_calculate(user_key, daily_data, box_name=full_box_name, check_user_type=check_user_type)
            
        month_cnt += daily_cnt
        month_cost += daily_cost
        month_profit += daily_profit

    if MEMORY["business_date"][:7] != f"{2000+year:04d}-{month:02d}":
        return month_cnt, month_cost, month_profit

    # 当天的盲盒数据
    # if data_type == "box":
    try:
        with open("/root/bili/files/box.json", "r", encoding="utf-8") as f:
            daily_data = json.load(f)
        if data_type == "box":
            daily_cnt, daily_cost, daily_profit = box_calculate(user_key, daily_data, check_user_type=check_user_type)
        # month_cnt += daily_cnt
        # month_cost += daily_cost
        # month_profit += daily_profit
    # except Exception as e:
    #     print(f"No box.json: {e}, command passed")

        # elif data_type == "gift" and box_name in BOX_MEMORY_MAP:
        elif data_type == "gift":
            # try:
                # with open("/root/bili/files/gift.json", "r", encoding="utf-8") as f:
                #     daily_data = json.load(f)
            # full_box_name = BOX_MEMORY_MAP.get(box_name, box_name)
            full_box_name = box_name
            daily_cnt, daily_cost, daily_profit = boxn_calculate(user_key, daily_data, box_name=full_box_name, check_user_type=check_user_type)
            # except Exception as e:
            #     print(f"No gift.json: {e}, command passed")
        else:
            daily_cnt, daily_cost, daily_profit = 0, 0, 0
        
        month_cnt += daily_cnt
        month_cost += daily_cost
        month_profit += daily_profit

    except Exception as e:
        print(f"No box.json: {e}, command passed")

    return month_cnt, month_cost, month_profit

async def load_daily_data(uid, data_type, box_name="盲盒", check_user_type="single"):
    """读取指定日期的历史记录。"""
    daily_cnt = 0
    daily_cost = 0
    daily_profit = 0
    user_key = str(uid)

    try:
        with open("/root/bili/files/box.json", "r", encoding="utf-8") as f:
            daily_data = json.load(f)
        if data_type == "box":
            daily_cnt, daily_cost, daily_profit = box_calculate(user_key, daily_data, check_user_type=check_user_type)
            return daily_cnt, daily_cost, daily_profit

        # elif data_type == "gift" and box_name in BOX_MEMORY_MAP:
        elif data_type == "gift":
            # with open("/root/bili/files/gift.json", "r", encoding="utf-8") as f:
            #     daily_data = json.load(f)
            # full_box_name = BOX_MEMORY_MAP.get(box_name, box_name)
            full_box_name = box_name
            daily_cnt, daily_cost, daily_profit = boxn_calculate(user_key, daily_data, box_name=full_box_name, check_user_type=check_user_type)
            return daily_cnt, daily_cost, daily_profit
        
        return daily_cnt, daily_cost, daily_profit

    except Exception as e:
        print(f"No box.json: {e}, command passed")
        return 0, 0, 0

def extract_month_and_type(msg):
    # box_names_pattern = '|'.join(re.escape(name) for name in BOX_NAME_LIST)
    """从弹幕命令中提取月份和盲盒类型。"""
    match = re.search(rf'呼叫(\d{{1,2}})月(.*?)盲盒姬', msg)
    # match = re.search(r'呼叫(\d{1,2})月(心动|幸运S|幸运|真爱|梦幻之夏|噜噜|棕意|大航海|欧气|猪猪侠)?盲盒姬', msg)
    if match:
        month = int(match.group(1))
        box_name = match.group(2) or "盲盒"
        if 1 <= month <= 12:
            return month, box_name
    
    # match = re.search(r'呼叫(一|二|三|四|五|六|七|八|九|十|十一|十二)月(心动|幸运S|幸运|真爱|梦幻之夏|噜噜|棕意|大航海|欧气|猪猪侠)?盲盒姬', msg)
    match = re.search(rf'呼叫(一|二|三|四|五|六|七|八|九|十|十一|十二)月(.*?)盲盒姬', msg)
    if match:
        box_name = match.group(2) or "盲盒"
        return CN_MONTHS[match.group(1)], box_name
    
    return None, "盲盒"

def extract_type(msg):
    # box_names_pattern = '|'.join(re.escape(name) for name in BOX_NAME_LIST)
    """从查询文字中识别盲盒类型。"""
    pattern = rf'呼叫(.*?)盲盒姬'
    # match = re.search(r'呼叫(心动|幸运S|幸运|真爱|梦幻之夏|噜噜|棕意|大航海|欧气|猪猪侠)?盲盒姬', msg)
    match = re.search(pattern, msg)
    if match:
        box_name = match.group(1) or "盲盒"
        return box_name
    return "盲盒"
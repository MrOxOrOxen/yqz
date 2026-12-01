"""首页粉丝数采集：由主程序每分钟定时调用，不另开常驻进程。"""
import asyncio
from bilibili_api import user
from constants import YQZ_ID, credential
from logger import add_log


async def get_fans():
    """只查询并返回粉丝数；文件写入由主程序负责。"""
    try:
        info = await asyncio.wait_for(user.User(YQZ_ID, credential=credential).get_relation_info(), timeout=15)
        return int(info["follower"])
    except Exception as error:
        add_log(f"[粉丝数更新失败] {type(error).__name__}: {error}")


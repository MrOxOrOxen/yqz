"""QQ 发送队列和动态监控；发送超时、离线和队列满只影响通知，不阻塞直播统计。"""
import asyncio, aiohttp, json
from logger import add_log
from constants import CHECK_INTERVAL, TARGET_GROUP_LIST, YQZ_ID, asyncio, credential
from bilibili_api import live, sync, Credential, user
import json
import time
import uuid
import os
import base64
from datetime import datetime, date
import hotglobal
from find_comment import find_comment_from_dynamic

async def download_image(url: str) -> str:
    """把远程图片转成QQ可发送的内容；保留原超时限制。"""
    if not url or not str(url).startswith("http"):
        return url

    timeout_cfg = aiohttp.ClientTimeout(total=8, connect=3)
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, timeout=timeout_cfg) as resp:
                if resp.status == 200:
                    content = await resp.read()
                    b64_data = base64.b64encode(content).decode("utf-8")
                    return f"base64://{b64_data}"
    except Exception as e:
        print(f"图片下载失败: {e}")
    
    return url

class QQBot:
    def __init__(self, api_url: str, token: str = ""):
        """初始化对象需要的队列、参数或缓存。"""
        self.api_url = api_url
        self.token = token
        self.send_queue = asyncio.Queue(maxsize=100)

    async def send(self, message_segments: list, group_id: str):
        """向NapCat发送一条消息，失败由发送任务统一处理。"""
        gid = int(group_id)

        async def process_segment(seg):
            if seg.get("type") == "image":
                file_url = seg.get("data", {}).get("file", "")
                if file_url.startswith("http"):
                    local_file = await download_image(file_url)
                    return {"type": "image", "data": {"file": local_file}}
            return seg

        processed_segments = await asyncio.gather(*[process_segment(s) for s in message_segments])
        timeout_cfg = aiohttp.ClientTimeout(total=4, connect=2)
        headers = {"Content-Type": "application/json", "Connection": "close"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        payload = {"group_id": gid, "message": list(processed_segments)}
        async with aiohttp.ClientSession() as session:
            async with session.post(f"{self.api_url}/send_group_msg", json=payload,
                                    headers=headers, timeout=timeout_cfg) as resp:
                resp.raise_for_status()
                result = await resp.json()
                if result.get("status") != "ok" or result.get("retcode") != 0:
                    raise RuntimeError(f"NapCat发送失败 retcode={result.get('retcode')}")
        add_log(f"[NapCat推送完成] 群{gid}")

    async def run_sender(self):
        """消费有界QQ队列，跳过过期消息并隔离发送失败。"""
        while True:
            segments, group_id, queued_at, notice = await self.send_queue.get()
            try:
                if time.monotonic() - queued_at > 60:
                    add_log("[NapCat推送跳过] 消息等待超过60秒，避免恢复后补发过期通知")
                    continue
                # 真正发送时复核档位和每日名额，避免多条动态排队时都带 @全体。
                if hotglobal.PUSH_STATUS == 2:
                    continue
                today = date.today().isoformat()
                at_all = (notice is not None and notice["kind"] in ("forward", "original")
                          and hotglobal.PUSH_STATUS == 1
                          and (notice["counted_on"] == today or hotglobal.PUSH_COUNTS[notice["kind"]] < 1))
                # 队列只保存正文；发送时决定是否添加 @全体。
                outgoing = list(segments)
                if at_all:
                    outgoing.insert(0, {"type": "at", "data": {"qq": "all"}})
                await asyncio.wait_for(self.send(outgoing, group_id), timeout=15)
                if at_all:
                    confirmed_on = date.today().isoformat()
                    if notice["counted_on"] != confirmed_on:
                        notice["counted_on"] = confirmed_on
                        hotglobal.increment_dynamic_push_times(notice["kind"])
            except asyncio.TimeoutError:
                add_log("[NapCat响应超时] 本条通知结果未知，不自动重发；其他功能继续运行")
            except Exception as e:
                add_log(f"[NapCat推送异常] {type(e).__name__}: {e}")
            finally:
                self.send_queue.task_done()

    async def send_mixed(self, segments: list, at_all: bool = False, *, group_id: str, notice=None):
        """segments 是 [{"type":"text"/"image", "data":{...}}, ...] 的列表"""
        final_segments = []
        final_segments.extend(segments)
        try:
            self.send_queue.put_nowait((final_segments, group_id, time.monotonic(), notice if at_all else None))
        except asyncio.QueueFull:
            add_log("[NapCat推送跳过] 待发队列已满；其他功能继续运行")

async def dynamic_monitor(qq_bot):
    """按原间隔查询新动态，解析文字图片并按推送档位发送。"""
    from bilibili_api import client
    u = user.User(uid=YQZ_ID, credential=credential)

    seen_ids = set()
    first_run = True
    max_id = "0"
    
    TYPE_MAP = {
        'DYNAMIC_TYPE_FORWARD': "转发动态",
        'DYNAMIC_TYPE_DRAW': "图文动态",
        'DYNAMIC_TYPE_WORD': "纯文字动态",
        'DYNAMIC_TYPE_AV': "视频",
        'DYNAMIC_TYPE_SHORT': "小视频",
        'DYNAMIC_TYPE_MUSIC': "音频",
        'DYNAMIC_TYPE_ARTICLE': "专栏",
    }

    def extract_info(item):
        """从新版 Opus 动态结构中提取通用信息"""
        dynamic_id = item.get('id_str', '')
        dynamic_type = item.get('type', '')
        modules = item.get('modules', {})
        module_dynamic = modules.get('module_dynamic', {})
        major = module_dynamic.get('major', {}) or {}
        basic = item.get('basic', {})
        
        link = basic.get('jump_url', '')
        if link and not link.startswith('http'):
            link = 'https:' + link
        
        info = {
            'id': dynamic_id,
            'type': dynamic_type,
            'link': link,
            'title': '',
            'text': '',
            'images': [],
            'cover': '',
        }
        
        major_type = major.get('type', '')
        
        # Opus 类型（图文、部分纯文字）
        if major_type == 'MAJOR_TYPE_OPUS':
            opus = major.get('opus', {})
            info['title'] = opus.get('title', '')
            summary = opus.get('summary', {})
            info['text'] = summary.get('text', '')
            info['images'] = [p.get('url', '') for p in opus.get('pics', []) if p.get('url')]
            if not link:
                jump_url = opus.get('jump_url', '')
                if jump_url and not jump_url.startswith('http'):
                    jump_url = 'https:' + jump_url
                info['link'] = jump_url
                
        # 视频
        elif major_type == 'MAJOR_TYPE_ARCHIVE':
            archive = major.get('archive', {})
            info['title'] = archive.get('title', '')
            info['text'] = archive.get('desc', '')
            info['cover'] = archive.get('cover', '')
            if not link:
                jump_url = archive.get('jump_url', '')
                if jump_url and not jump_url.startswith('http'):
                    jump_url = 'https:' + jump_url
                info['link'] = jump_url
                
        # 专栏
        elif major_type == 'MAJOR_TYPE_ARTICLE':
            article = major.get('article', {})
            info['title'] = article.get('title', '')
            info['text'] = article.get('desc', '') or article.get('summary', '')
            info['cover'] = article.get('cover', '')
            if not link:
                jump_url = article.get('jump_url', '')
                if jump_url and not jump_url.startswith('http'):
                    jump_url = 'https:' + jump_url
                info['link'] = jump_url
                
        # 音频
        elif major_type == 'MAJOR_TYPE_MUSIC':
            music = major.get('music', {})
            info['title'] = music.get('title', '')
            info['text'] = music.get('intro', '') or music.get('desc', '')
            info['cover'] = music.get('cover', '')
            if not link:
                jump_url = music.get('jump_url', '')
                if jump_url and not jump_url.startswith('http'):
                    jump_url = 'https:' + jump_url
                info['link'] = jump_url
                
        # 绘图/相册（另一种图文形式）
        elif major_type == 'MAJOR_TYPE_DRAW':
            draw = major.get('draw', {})
            info['title'] = draw.get('title', '')
            info['text'] = draw.get('desc', '')
            info['images'] = [p.get('url', '') for p in draw.get('items', []) if p.get('url')]
            if not link:
                jump_url = draw.get('jump_url', '')
                if jump_url and not jump_url.startswith('http'):
                    jump_url = 'https:' + jump_url
                info['link'] = jump_url
        
        # 纯文字或无 major 的情况
        if not info['text'] and not major_type:
            desc = module_dynamic.get('desc', {})
            if desc:
                info['text'] = desc.get('text', '')
            topic = module_dynamic.get('topic', {})
            if not info['text'] and topic:
                info['text'] = topic.get('name', '') or topic.get('desc', '')
        
        # 兜底链接
        if not info['link'] and dynamic_id:
            info['link'] = f"https://t.bilibili.com/{dynamic_id}"
            
        return info

    def _id_greater(a, b):
        if len(a) != len(b):
            return len(a) > len(b)
        return a > b

    while True:
        try:
            dynamics = await u.get_dynamics_new()
            items = dynamics.get('items', [])

            # for item in items:
            #     print(item)
            #     print('\n')

            # dyns = await get_dynamics_raw(ADMIN_ID, credential)
            # items = dyns.get('items', [])

            if not items:
                await asyncio.sleep(CHECK_INTERVAL)
                continue

            # 收集当前所有ID
            current_ids = [item.get('id_str', '') for item in items if item.get('id_str')]

            if first_run:
                seen_ids = set(current_ids)
                max_id = max(current_ids, key=lambda x:(len(x), x)) if current_ids else "0"
                add_log(f"[推送姬] 动态监测启动，已记录{len(seen_ids)}条历史动态")
                first_run = False
                await asyncio.sleep(CHECK_INTERVAL)
                continue

            new_ids = {
                cid for cid in current_ids 
                if cid not in seen_ids and _id_greater(cid, max_id)
            }

            if not new_ids:
                await asyncio.sleep(CHECK_INTERVAL)
                continue

            new_items = [item for item in items if item.get('id_str', '') in new_ids]
            new_items.reverse()

            total_new = len(new_items)
            for index, item in enumerate(new_items):
                # if item.get('type') == 'DYNAMIC_TYPE_FORWARD':
                #     print(json.dumps(item, ensure_ascii=False, indent=2))
                info = extract_info(item)
                dynamic_id = info['id']
                dynamic_type = info['type']
                link = info['link']
                segments = []
                header = "【推送姬】动态提醒"
   
                # ========== 转发动态 ==========
                if dynamic_type == 'DYNAMIC_TYPE_FORWARD':

                    try:
                        result = await find_comment_from_dynamic(
                            item,
                            credential=credential,
                            on_progress=lambda msg: add_log(f"[评论查询] {msg}")
                        )
                    except Exception as e:
                        result = {
                            "status": "incomplete",
                            "reason": str(e)
                        }

                    status = result.get("status", "incomplete")
                    add_log(f"[评论查询] ID:{dynamic_id} 状态:{status} 统计:{result.get('stats', {})} 错误:{result.get('errors', [])}")

                    if status == "reply":
                        add_log(f"[推送姬] 检测到楼中楼回复，跳过推送 ID:{dynamic_id}")
                        continue

                    elif status == "incomplete":
                        add_log(
                            f"[推送姬] 评论查询未完成，继续正常推送 ID:{dynamic_id} "
                            f"原因:{result.get('reason')}"
                        )

                    orig = item.get('orig')
                    original_info = extract_info(orig) if orig else None
                    
                    # 转发者自己的评论
                    modules = item.get('modules', {})
                    module_dynamic = modules.get('module_dynamic', {})
                    forward_text = ''
                    desc = module_dynamic.get('desc', {})
                    if desc:
                        forward_text = desc.get('text', '')
                    topic = module_dynamic.get('topic', {})
                    if not forward_text and topic:
                        forward_text = topic.get('name', '') or topic.get('desc', '')

                    segments.append({"type": "text", "data": {"text": f"{header}\n云崎早_haya 转发了动态！\n\n"}})

                    if forward_text.strip():
                        segments.append({"type": "text", "data": {"text": f"{forward_text}\n\n"}})

                    # 原动态信息
                    if original_info:
                        display_imgs = original_info['images'] if original_info['images'] else []
                        if original_info['cover'] and not display_imgs:
                            display_imgs = [original_info['cover']]
                        
                        if display_imgs:
                            for img in display_imgs[:1]:
                                if img:
                                    segments.append({"type": "image", "data": {"file": img}})
                            segments.append({"type": "text", "data": {"text": "\n"}})

                        origin_text = original_info['text']
                        if original_info['title'] and original_info['title'] != original_info['text']:
                            if origin_text and len(origin_text) > 250:
                                origin_text = origin_text[:250] + "...\n（该动态较长，后面的部分已被省略）"
                            origin_text = f"{original_info['title']}\n{origin_text}" if origin_text else original_info['title']
                        else:
                            if origin_text and len(origin_text) > 250:
                                origin_text = origin_text[:250] + "...\n（该动态较长，后面的部分已被省略）"

                        if not origin_text:
                            origin_text = "[该动态无文字内容]"
                        
                        # 原动态作者
                        original_author = '未知用户'
                        if orig:
                            orig_modules = orig.get('modules', {})
                            orig_author_module = orig_modules.get('module_author', {})
                            original_author = orig_author_module.get('name', '未知用户')
                        
                        segments.append({"type": "text", "data": {"text": f"===\n原动态：{original_author}\n\n{origin_text}\n===\n"}})
                    else:
                        segments.append({"type": "text", "data": {"text": "===\n原动态已删除或不可见\n===\n"}})

                    segments.append({"type": "text", "data": {"text": f"动态地址：{link}"}})


                    # current_time = datetime.now()
                    if hotglobal.PUSH_STATUS == 2:
                        add_log("PUSH_STATUS = 2, cancel pushing")
                    elif (qq_bot and segments and hotglobal.PUSH_STATUS == 1
                          and hotglobal.PUSH_COUNTS["forward"] < 1
                          and str(item.get("modules", {}).get("module_author", {}).get("mid", "")) == str(YQZ_ID)):
                        notice = {"kind": "forward", "counted_on": None}
                        tasks = [qq_bot.send_mixed(segments, at_all=True, group_id=gid, notice=notice) for gid in TARGET_GROUP_LIST]
                        await asyncio.gather(*tasks, return_exceptions=True)
                    else:
                        tasks = [qq_bot.send_mixed(segments, at_all=False, group_id=gid) for gid in TARGET_GROUP_LIST]
                        await asyncio.gather(*tasks, return_exceptions=True)
                        add_log("[QQ推送] 普通通知，不占用 @全体名额")
                        # else:
                        #     pass
                        # await asyncio.sleep(5)
                    add_log(f"[推送姬] 转发提醒 ID:{dynamic_id}")
                    continue

                # ========== 图文动态 ==========
                elif dynamic_type == 'DYNAMIC_TYPE_DRAW':
                    segments.append({"type": "text", "data": {"text": f"{header}\n云崎早_haya 发布了新动态！\n\n"}})
                    
                    if info['title']:
                        segments.append({"type": "text", "data": {"text": f"{info['title']}\n"}})
                    
                    if info['text']:
                        segments.append({"type": "text", "data": {"text": f"{info['text']}\n\n"}})

                    if info['images']:
                        for img in info['images'][:1]:
                            if img:
                                segments.append({"type": "image", "data": {"file": img}})
                        segments.append({"type": "text", "data": {"text": "\n"}})

                    segments.append({"type": "text", "data": {"text": f"===\n动态地址：{link}"}})

                # ========== 纯文字动态 ==========
                elif dynamic_type == 'DYNAMIC_TYPE_WORD':
                    segments.append({"type": "text", "data": {"text": f"{header}\n云崎早_haya 发布了新动态！\n\n"}})

                    if info['text']:
                        segments.append({"type": "text", "data": {"text": f"{info['text']}\n\n"}})

                    segments.append({"type": "text", "data": {"text": f"===\n动态地址：{link}"}})

                # ========== 视频 ==========
                elif dynamic_type == 'DYNAMIC_TYPE_AV':
                    if "【直播回放】" in info['title']:
                        continue

                    segments.append({"type": "text", "data": {"text": f"{header}\n云崎早_haya 发布了新视频！\n\n"}})

                    if info['title']:
                        segments.append({"type": "text", "data": {"text": f"{info['title']}\n"}})

                    if info['cover']:
                        segments.append({"type": "image", "data": {"file": info['cover']}})
                        segments.append({"type": "text", "data": {"text": "\n"}})

                    if info['text']:
                        segments.append({"type": "text", "data": {"text": f"{info['text']}\n\n"}})

                    segments.append({"type": "text", "data": {"text": f"===\n视频地址：{link}"}})

                # ========== 小视频 ==========
                elif dynamic_type == 'DYNAMIC_TYPE_SHORT':
                    segments.append({"type": "text", "data": {"text": f"{header}\n云崎早_haya 发布了新视频！\n\n"}})

                    if info['title']:
                        segments.append({"type": "text", "data": {"text": f"{info['title']}\n"}})

                    if info['cover']:
                        segments.append({"type": "image", "data": {"file": info['cover']}})
                        segments.append({"type": "text", "data": {"text": "\n"}})

                    if info['text']:
                        segments.append({"type": "text", "data": {"text": f"{info['text']}\n\n"}})

                    segments.append({"type": "text", "data": {"text": f"===\n视频地址：{link}"}})

                # ========== 音频 ==========
                elif dynamic_type == 'DYNAMIC_TYPE_MUSIC':
                    segments.append({"type": "text", "data": {"text": f"{header}\n云崎早_haya 发布了新音频！\n\n"}})

                    if info['title']:
                        segments.append({"type": "text", "data": {"text": f"{info['title']}\n"}})

                    if info['cover']:
                        segments.append({"type": "image", "data": {"file": info['cover']}})
                        segments.append({"type": "text", "data": {"text": "\n"}})

                    if info['text']:
                        segments.append({"type": "text", "data": {"text": f"{info['text']}\n\n"}})

                    segments.append({"type": "text", "data": {"text": f"===\n音频地址：{link}"}})

                # ========== 专栏 ==========
                elif dynamic_type == 'DYNAMIC_TYPE_ARTICLE':
                    segments.append({"type": "text", "data": {"text": f"{header}\n云崎早_haya 发布了新专栏！\n\n"}})

                    if info['title']:
                        segments.append({"type": "text", "data": {"text": f"{info['title']}\n"}})

                    if info['cover']:
                        segments.append({"type": "image", "data": {"file": info['cover']}})
                        segments.append({"type": "text", "data": {"text": "\n"}})

                    if info['text']:
                        segments.append({"type": "text", "data": {"text": f"{info['text']}\n\n"}})

                    segments.append({"type": "text", "data": {"text": f"===\n专栏地址：{link}"}})

                # ========== 其他未知类型 ==========
                    '''
                    segments.append({"type": "text", "data": {"text": f"{header}\n云崎早_haya 发布了新动态！\n\n（该动态类型暂不支持解析：{dyn_type}）\n\n===\n动态地址：{link}"}})
                    '''
                    add_log("[推送姬] LIVE跳过推送")
                    continue
                
                # current_time = datetime.now()
                if hotglobal.PUSH_STATUS == 2:
                    add_log("PUSH_STATUS = 2, cancel pushing")
                elif (qq_bot and segments and hotglobal.PUSH_STATUS == 1
                      and hotglobal.PUSH_COUNTS["original"] < 1
                      and str(item.get("modules", {}).get("module_author", {}).get("mid", "")) == str(YQZ_ID)
                      and dynamic_type != "DYNAMIC_TYPE_FORWARD"):
                    # if current_time > baseline_end:
                    notice = {"kind": "original", "counted_on": None}
                    tasks = [qq_bot.send_mixed(segments, at_all=True, group_id=gid, notice=notice) for gid in TARGET_GROUP_LIST]
                    await asyncio.gather(*tasks, return_exceptions=True)
                else:
                    tasks = [qq_bot.send_mixed(segments, at_all=False, group_id=gid) for gid in TARGET_GROUP_LIST]
                    await asyncio.gather(*tasks, return_exceptions=True)
                    add_log("[QQ推送] 普通通知，不占用 @全体名额")
                    # else:
                    #     pass
                    # await asyncio.sleep(5)
                    
                add_log(f"[推送姬] {TYPE_MAP.get(dynamic_type, '未知')}提醒 ID:{dynamic_id}")
                
                if index < total_new - 1:
                    delay_seconds = 3
                    add_log(f"[推送姬] 存在多条动态，等待 {delay_seconds} 秒后再发送下一条...")
                    await asyncio.sleep(delay_seconds)
                    
            seen_ids = set(current_ids) | seen_ids
            if len(seen_ids) > 20:
                seen_ids = set(sorted(seen_ids, key=lambda x: (len(x), x))[-20:])

            if new_ids:
                new_max = max(new_ids, key=lambda x: (len(x), x))
                if _id_greater(new_max, max_id):
                    max_id = new_max

            add_log(f"[推送姬] 本次推送完成，更新最大ID: {max_id}")

        except Exception as e:
            add_log(f"[推送姬] 动态监测异常：{e}")
            # print(f"[DEBUG] 异常: {e}")

        await asyncio.sleep(CHECK_INTERVAL)

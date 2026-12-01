"""查询直播礼物信息并生成价格表，供礼物统计使用。"""
import requests
import json

def get_bilibili_gift_map(room_id=27885573):    
    """获取直播礼物及价格并保存为JSON。"""
    url = "https://api.live.bilibili.com/xlive/web-room/v1/giftPanel/giftConfig"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Referer": f"https://live.bilibili.com/{room_id}"
    }
    params = {
        "room_id": room_id,
        "platform": "pc"
    }

    try:
        response = requests.get(url, headers=headers, params=params)
        response.raise_for_status()
        
        data = response.json()
        if data['code'] != 0:
            print(f"Socket error: {data['message']}")
            return

        gift_list = data['data']['list']
        gift_map = {}
        
        for gift in gift_list:
            g_id = str(gift['id'])
            gift_map[g_id] = {
                "name": gift['name'],
                "price": gift['price'] / 1000
            }
        
        with open("/root/bili/bili_gift_map.json", "w", encoding="utf-8") as f:
            json.dump(gift_map, f, ensure_ascii=False, indent=4)
        
        print(f"{len(gift_map)} gifts caught")
        print(f"Saved at: bili_gift_map.json")

    except Exception as e:
        print(f"Error: {e}")

if __name__ == "__main__":
    get_bilibili_gift_map()
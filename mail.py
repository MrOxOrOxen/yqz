"""通用邮件函数：调用者提供文字、图片和标题，配置不含密码副本。"""
import asyncio
import html
import json
import smtplib
from pathlib import Path
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.mime.image import MIMEImage
from email.header import Header
from email.utils import formataddr
import aiohttp
from constants import email_password
from logger import add_log

CONFIG_FILE = Path(__file__).resolve().parent / "files/state/mail_config.json"
EMAIL_CONFIG = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))

def set_email_enabled(enabled):
    """单独保存邮件开关，不改变 QQ 推送档位。"""
    EMAIL_CONFIG["enabled"] = enabled
    CONFIG_FILE.write_text(json.dumps(EMAIL_CONFIG,ensure_ascii=False,indent=2),encoding="utf-8")

async def send_email(text, cover=None, subject="【推送姬】通知"):
    """发送文字及可选图片；SMTP 在线程中执行，避免阻塞直播处理。"""
    if not EMAIL_CONFIG.get("enabled", False):
        return
    try:
        if cover:
            msg = MIMEMultipart("related")
            # 恢复原版段落与封面样式，文字仍由调用方提供。
            body = html.escape(text).replace("\n", "<br>\n")
            body = ('<html><body><p>' + body + '<br></p>'
                    '<br><img src="cid:live_cover" '
                    'style="max-width:600px; width:100%; height:auto;"><br>'
                    '</body></html>')
            msg.attach(MIMEText(body, "html", "utf-8"))
            try:
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
                    async with session.get(cover) as response:
                        response.raise_for_status()
                        image = MIMEImage(await response.read())
                image.add_header("Content-ID", "<live_cover>")
                image.add_header("Content-Disposition", "inline", filename="live_cover.jpg")
                msg.attach(image)
            except Exception as error:
                # 沿用旧行为：封面失败仍发送正文，不漏掉下播记录。
                add_log(f"[邮件封面下载失败] {type(error).__name__}: {error}")
        else:
            msg = MIMEText(text, "plain", "utf-8")
        msg["From"] = formataddr(("推送姬", EMAIL_CONFIG["sender_email"]))
        msg["To"] = EMAIL_CONFIG["receiver_email"]
        msg["Subject"] = str(Header(subject, "utf-8"))
        def deliver():
            with smtplib.SMTP_SSL(EMAIL_CONFIG["smtp_server"], EMAIL_CONFIG["smtp_port"], timeout=15) as server:
                server.login(EMAIL_CONFIG["sender_email"], email_password)
                server.sendmail(EMAIL_CONFIG["sender_email"], EMAIL_CONFIG["receiver_email"], msg.as_string())
        await asyncio.to_thread(deliver)
        add_log("[邮件] 已发送")
    except Exception as error:
        add_log(f"[邮件发送失败] {type(error).__name__}: {error}")

async def send_email_text(text, subject="【推送姬】通知"):
    """保留原纯文字入口名称，文字内容由调用者传入。"""
    await send_email(text, subject=subject)

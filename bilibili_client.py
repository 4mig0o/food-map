"""Read-only Bilibili requests. Never log or return the login cookie."""

import hashlib
import html
import json
import os
import re
import time
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlparse
from urllib.request import Request, urlopen

SPACE_URL = "https://space.bilibili.com/544336675/upload/video"
VIDEO_ID = re.compile(r"BV[0-9A-Za-z]{10}")
# Permutation used by the public space web client (checked 2026-10-16).
MIXIN_ORDER = (
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
    27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
    37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
    22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
)


class BilibiliError(RuntimeError):
    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


def get_cookie():
    value = os.environ.get("BILIBILI_COOKIE", "")
    if os.name == "nt":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
                value = winreg.QueryValueEx(key, "BILIBILI_COOKIE")[0]
        except OSError:
            pass
    value = str(value or "").strip()
    if value.lower().startswith("cookie:"):
        value = value.split(":", 1)[1].strip()
    if "\r" in value or "\n" in value or any(ord(char) > 255 for char in value):
        raise BilibiliError("Cookie 格式不正确，请只粘贴请求标头中的 Cookie 值。")
    return value


def auth_headers(url):
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in {
        "www.bilibili.com", "api.bilibili.com", "space.bilibili.com"
    } or parsed.port not in (None, 443) or parsed.username or parsed.password:
        raise BilibiliError("仅允许访问 B 站的 HTTPS 页面和接口。")
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36",
        "Referer": SPACE_URL,
    }
    cookie = get_cookie()
    if cookie:
        headers["Cookie"] = cookie
    return headers


def api_json(path, params=None):
    url = "https://api.bilibili.com" + path
    if params:
        url += "?" + urlencode(params, quote_via=quote)
    try:
        # Redirects are rejected so credentials cannot be forwarded to another host.
        from urllib.request import HTTPRedirectHandler, build_opener
        class NoRedirect(HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None
        with build_opener(NoRedirect()).open(Request(url, headers=auth_headers(url)), timeout=20) as response:
            raw = response.read(4_000_001)
        if len(raw) > 4_000_000:
            raise BilibiliError("B 站返回的数据过大，未导入。")
        payload = json.loads(raw.decode("utf-8"))
    except HTTPError as error:
        raise BilibiliError(f"B 站请求失败（HTTP {error.code}），请稍后重试。", code=error.code) from None
    except (URLError, TimeoutError, OSError, HTTPException):
        raise BilibiliError("连接 B 站失败，请检查网络后重试。") from None
    except (ValueError, UnicodeError):
        raise BilibiliError("B 站未返回可识别的数据，请稍后重试。") from None
    if not isinstance(payload, dict):
        raise BilibiliError("B 站数据格式不正确。")
    code = payload.get("code")
    if code != 0:
        if code in (-101, -111):
            raise BilibiliError("B 站登录状态失效，请重新保存登录 Cookie。", code=code)
        if code in (-352, -412, -509):
            raise BilibiliError("B 站要求验证或限制了请求，请在浏览器完成验证后稍后重试。", code=code)
        raise BilibiliError(f"B 站未提供请求的数据（{code}）。", code=code)
    data = payload.get("data")
    if not isinstance(data, dict):
        raise BilibiliError("B 站数据缺少详情。")
    return data


def sign_params(params, images, timestamp=None):
    keys = "".join(urlparse(images.get(field, "")).path.rsplit("/", 1)[-1].split(".")[0]
                   for field in ("img_url", "sub_url"))
    if not re.fullmatch(r"[0-9a-fA-F]{64}", keys):
        raise BilibiliError("无法取得 B 站请求签名信息。")
    mixin = "".join(keys[index] for index in MIXIN_ORDER)[:32]
    signed = {key: re.sub(r"[!'()*]", "", str(value)) for key, value in params.items()}
    signed["wts"] = str(round(time.time()) if timestamp is None else timestamp)
    query = urlencode(sorted(signed.items()), quote_via=quote)
    signed["w_rid"] = hashlib.md5((query + mixin).encode("utf-8")).hexdigest()
    return signed


def auth_status():
    try:
        if not get_cookie():
            return {"status": "missing", "message": "尚未设置 B 站 Cookie。"}
    except BilibiliError:
        return {"status": "invalid", "message": "Cookie 格式无效；请通过本机设置工具重新保存。"}
    try:
        data = api_json("/x/web-interface/nav")
    except BilibiliError as error:
        message = str(error)
        if "登录状态失效" in message:
            return {"status": "invalid", "message": message}
        if "限制" in message or "验证" in message:
            return {"status": "unknown", "message": message}
        return {"status": "unknown", "message": "暂时无法验证登录状态，请检查网络后重试。"}
    if data.get("isLogin") is True:
        return {"status": "valid", "message": "B 站登录状态有效。"}
    return {"status": "invalid", "message": "B 站没有认可当前登录状态；请通过本机设置工具更新 Cookie。"}


def fetch_recent_videos():
    nav = api_json("/x/web-interface/nav")
    params = sign_params({"mid": "544336675", "pn": 1, "ps": 30,
                          "order": "pubdate", "platform": "web", "order_avoided": "true"},
                         nav.get("wbi_img", {}))
    data = api_json("/x/space/wbi/arc/search", params)
    rows = (data.get("list") or {}).get("vlist")
    if not isinstance(rows, list):
        raise BilibiliError("视频列表格式已变化，未导入旧数据冒充新视频。")
    videos = {}
    for row in rows:
        if not isinstance(row, dict) or not VIDEO_ID.fullmatch(str(row.get("bvid", ""))):
            raise BilibiliError("视频列表包含无效 BV 号。")
        video_id = row["bvid"]
        cover = str(row.get("pic") or "")
        if cover.startswith("//"):
            cover = "https:" + cover
        if cover.startswith("http:"):
            cover = "https:" + cover[5:]
        if cover and (urlparse(cover).scheme != "https" or not (urlparse(cover).hostname or "").endswith(".hdslb.com")):
            cover = ""
        videos[video_id] = {"id": video_id, "title": html.unescape(str(row.get("title") or "")),
                            "cover": cover, "url": f"https://www.bilibili.com/video/{video_id}/",
                            "publishedAt": row.get("created")}
    return list(videos.values())

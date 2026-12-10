import hashlib
import json
import random
import re
import string
import time
from copy import deepcopy

import config
import setting
from error import CookieError, StokenError
from loghelper import log
from request import http

headers = setting.headers.copy()
headers.pop("DS")
headers.pop("Origin")
headers.pop("Referer")

PASSPORT_EXCHANGE_SALT = "JwYDpKvLj6MrMqqYU6jTKF17KNO2PXoS"


def login():
    if not config.config["account"]["cookie"]:
        log.error("请填入 Cookies！")
        config.clear_cookie()
        raise CookieError('No cookie')
    if config.config['account']['stoken'] == "":
        log.error("无 Stoken 请手动填入 stoken！")
        raise StokenError('no stoken')
    uid = get_uid()
    if uid is None:
        log.error("cookie 缺少 UID，请重新抓取 bbs 的 cookie")
        config.clear_cookie()
        raise CookieError('Cookie expires')
    config.config["account"]["stuid"] = uid
    if require_mid():
        config.config["account"]["mid"] = get_mid()
    log.info("登录成功！")
    log.info("正在保存 Config！")
    config.save_config()


def get_login_ticket() -> str:
    ticket_match = re.search(r'login_ticket=(.*?)(?:;|$)', config.config["account"]["cookie"])
    return ticket_match.group(1) if ticket_match else None


def get_mid() -> str:
    mid = re.search(r'(account_mid_v2|ltmid_v2|mid)=(.*?)(?:;|$)', config.config["account"]["cookie"])
    return mid.group(2) if mid else None


def get_uid():
    uid = None
    uid_match = re.search(r"(account_id|ltuid|login_uid|ltuid_v2|account_id_v2)=(\d+)",
                          config.config["account"]["cookie"])
    if uid_match is None:
        return uid
    uid = uid_match.group(2)
    return uid


def get_stoken(login_ticket: str, uid: str) -> str:
    data = http.get(url=setting.bbs_get_multi_token_by_login_ticket,
                    params={"login_ticket": login_ticket, "token_types": "3", "uid": uid},
                    headers=headers).json()
    if data["retcode"] == 0:
        return data["data"]["list"][0]["token"]
    else:
        log.error("login_ticket（只有半小时有效期）已失效,请重新登录米游社抓取 cookie")
        config.clear_cookie()
        raise CookieError('Cookie expires')


def get_passport_ds(body: str) -> str:
    timestamp = str(time.time_ns() // 1_000_000_000)
    nonce = "".join(random.choices(string.ascii_letters + string.digits, k=6))
    raw = f"salt={PASSPORT_EXCHANGE_SALT}&t={timestamp}&r={nonce}&b={body}&q="
    return f"{timestamp},{nonce},{hashlib.md5(raw.encode('utf-8')).hexdigest()}"


def exchange_cookie_token_by_stoken() -> str:
    """用当前 App 会话接口把 stoken 换成 cookie_token。"""
    stoken = config.config["account"].get("stoken", "")
    mid = config.config["account"].get("mid", "")
    if not stoken or not mid:
        return ""
    body = json.dumps(
        {
            "src_token": {"token": stoken, "token_type": 1},
            "mid": mid,
            "dst_token_type": 4,
        },
        separators=(",", ":"),
    )
    device = config.config.get("device", {})
    request_headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "okhttp/4.9.3",
        "DS": get_passport_ds(body),
        "x-rpc-app_id": "bll8iq97cem8",
        "x-rpc-client_type": "2",
        "x-rpc-device_id": device.get("id", ""),
        "x-rpc-device_fp": device.get("fp", ""),
        "x-rpc-device_name": device.get("name", "Xiaomi MI 6"),
        "x-rpc-device_model": device.get("model", "Mi 6"),
        "x-rpc-sys_version": "14",
        "x-rpc-game_biz": "bbs_cn",
        "x-rpc-app_version": "2.113.1",
        "x-rpc-sdk_version": "2.42.0",
        "x-rpc-lifecycle_id": "2d5e1f6a-7b7c-4f5e-a8e9-8f7a6b5c4d3e",
        "x-rpc-account_version": "2.42.0",
    }
    try:
        url = f"{setting.passport_api}/account/ma-cn-session/app/exchange"
        try:
            response = http.post(url=url, content=body, headers=request_headers)
        except TypeError:
            response = http.post(url=url, data=body, headers=request_headers)
        data = response.json()
    except Exception as exc:
        log.warning(f"新版 CookieToken 刷新接口请求失败：{exc}")
        return ""
    if data.get("retcode") != 0:
        log.warning(f"新版 CookieToken 刷新失败：{data.get('retcode')} {data.get('message')}")
        return ""
    token = (data.get("data") or {}).get("token")
    if isinstance(token, dict):
        token = token.get("token")
    return token or ""


def get_cookie_token_by_stoken():
    if config.config["account"]["stoken"] == "" and config.config["account"]["stuid"] == "":
        log.error("Stoken 和 Suid 为空，无法自动更新 CookieToken")
        config.clear_cookie()
        raise CookieError('Cookie expires')
    new_token = exchange_cookie_token_by_stoken()
    if new_token:
        return new_token
    header = deepcopy(headers)
    header["cookie"] = get_stoken_cookie()
    data = http.get(url=setting.bbs_get_cookie_token_by_stoken,
                    headers=header).json()
    if data.get("retcode", -1) != 0:
        log.error("stoken 已失效，请重新抓取 cookie")
        config.clear_stoken()
        raise StokenError('Stoken expires')
    return data["data"]["cookie_token"]


def update_cookie_token() -> bool:
    log.info("CookieToken 失效，尝试刷新")
    old_token_match = re.search(r'cookie_token=(.*?)(?:;|$)', config.config["account"]["cookie"])
    if old_token_match:
        new_token = get_cookie_token_by_stoken()
        log.info("CookieToken 刷新成功")
        config.config["account"]["cookie"] = config.config["account"]["cookie"].replace(
            old_token_match.group(1), new_token)
        config.save_config()
        return True
    return False


def require_mid() -> bool:
    """
    判断是否需要mid

    :return: 是否需要mid
    """
    if config.config["account"]["stoken"].startswith("v2_"):
        return True
    return False


def get_stoken_cookie() -> str:
    """
    获取带stoken的cookie

    :return: 正确的stoken的cookie
    """
    cookie = f"stuid={config.config['account']['stuid']};stoken={config.config['account']['stoken']}"
    if require_mid():
        if config.config['account']['mid']:
            cookie += f";mid={config.config['account']['mid']}"
        else:
            log.error(f"v2_stoken 需要 mid 参数")
            raise CookieError(f"cookie require mid parament")
    return cookie

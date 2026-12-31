# -*- coding: utf-8 -*-
"""
小米云直连客户端（不经过 Home Assistant）。

链路：
    passToken  --(serviceLogin)-->  ssecurity + location
    location   --(sts)-->          serviceToken
    然后以 ssecurity 签名调用 api.io.mi.com 的 miotspec 读写接口。

只依赖 requests 和 micloud 里的加解密工具。
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import requests

APP_DIR = Path(__file__).resolve().parent
CACHE_NAME = "cloud_cache.json"
CA_NAME = "cacert.pem"

ACCOUNT_LOGIN = "https://account.xiaomi.com/pass/serviceLogin"
API_ROOT = "https://api.io.mi.com/app"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# token 一般能用很久，但保守起见六小时换一次
CACHE_TTL = 6 * 3600


class CloudError(RuntimeError):
    """云端返回的错误，带上服务端的 message 便于排查。"""


def app_dir() -> Path:
    """打包成 exe 后，配置和缓存要跟着 exe 走，而不是临时解包目录。"""
    import sys

    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return APP_DIR


def _ensure_ca_bundle() -> str | None:
    """把证书链拷一份到程序目录，别让它留在临时解包目录里。

    单文件 exe 解包出来的 _MEIxxxx 目录会被系统清理工具（存储感知、各种管家）
    整目录删掉，certifi 的 cacert.pem 跟着消失，之后每个 HTTPS 请求都报
    "Could not find a suitable TLS CA certificate bundle, invalid path ..."。
    拷到 exe 同目录就与解包目录无关了，重启也不用再拷。
    """
    target = app_dir() / CA_NAME
    try:
        import certifi

        source = Path(certifi.where())
    except Exception:
        return None
    import sys as _sys

    if not getattr(_sys, "frozen", False):
        # 源码运行时证书就在 site-packages 里，不会丢，不用拷
        return str(source) if source.exists() else None
    try:
        if target.exists() and target.stat().st_size > 1024:
            return str(target)
    except OSError:
        pass
    try:
        if source.exists():
            target.write_bytes(source.read_bytes())
            return str(target)
    except Exception:
        pass
    return None


def _apply_ca_bundle() -> None:
    """让 requests / ssl 走程序目录里的证书，而不是解包目录里的那份。"""
    path = _ensure_ca_bundle()
    if not path:
        return
    os.environ["REQUESTS_CA_BUNDLE"] = path
    os.environ["CURL_CA_BUNDLE"] = path
    os.environ["SSL_CERT_FILE"] = path


_apply_ca_bundle()


class MiCloudClient:
    def __init__(self, user_id: str, pass_token: str, did: str,
                 cache_path: Path | None = None, timeout: float = 12.0):
        self.user_id = str(user_id).strip()
        self.pass_token = str(pass_token).strip()
        self.did = str(did).strip()
        self.timeout = timeout
        self.cache_path = Path(cache_path) if cache_path else app_dir() / CACHE_NAME
        self.ssecurity: str | None = None
        self.service_token: str | None = None
        self._lock = threading.RLock()
        self._load_cache()

    # ------------------------------------------------------------ 凭据缓存
    def _load_cache(self) -> None:
        try:
            data = json.loads(self.cache_path.read_text("utf-8"))
        except Exception:
            return
        if (
            str(data.get("user_id")) == self.user_id
            and float(data.get("expire", 0)) > time.time()
            and data.get("ssecurity")
            and data.get("service_token")
        ):
            self.ssecurity = data["ssecurity"]
            self.service_token = data["service_token"]

    def _save_cache(self) -> None:
        payload = {
            "user_id": self.user_id,
            "ssecurity": self.ssecurity,
            "service_token": self.service_token,
            "expire": time.time() + CACHE_TTL,
            "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        try:
            self.cache_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except Exception:
            pass

    # ------------------------------------------------------------ 登录
    def relogin(self) -> None:
        """用 passToken 免密换一对新的 ssecurity / serviceToken。"""
        with self._lock:
            session = requests.Session()
            session.headers.update({"User-Agent": USER_AGENT})
            session.cookies.set("passToken", self.pass_token, domain="account.xiaomi.com")
            session.cookies.set("userId", self.user_id, domain="account.xiaomi.com")

            resp = session.get(
                ACCOUNT_LOGIN,
                params={"_json": "true", "sid": "xiaomiio", "_locale": "zh_CN"},
                timeout=self.timeout,
            )
            body = resp.text.split("&&&START&&&")[-1]
            try:
                data = json.loads(body)
            except Exception as exc:
                raise CloudError(f"登录响应无法解析：{body[:120]}") from exc

            if data.get("code") != 0 or not data.get("ssecurity"):
                raise CloudError(
                    f"passToken 失效（code={data.get('code')}），"
                    "请重新从浏览器复制 passToken"
                )

            location = data.get("location")
            if not location:
                raise CloudError("登录响应里没有 location，无法换取 serviceToken")

            session.get(location, timeout=self.timeout)
            token = session.cookies.get("serviceToken")
            if not token:
                raise CloudError("sts 没有返回 serviceToken")

            self.ssecurity = data["ssecurity"]
            self.service_token = token
            self._save_cache()

    def _ensure_login(self) -> None:
        if not (self.ssecurity and self.service_token):
            self.relogin()

    # ------------------------------------------------------------ 请求
    def _post(self, path: str, data_text: str) -> str:
        """自己发这一次 POST。

        micloud 的 request 直接 session.post 且不给超时，网络半死不活时线程会
        永远挂在里面；界面上的按钮点一次就置灰等结果，于是整排按钮全部点不动，
        只能重启。这里统一给连接/读取超时，失败立刻抛错，界面能解锁。
        """
        from micloud import miutils

        _apply_ca_bundle()
        url = API_ROOT + path
        session = requests.Session()
        session.headers.update(
            {
                "User-Agent": USER_AGENT,
                "Accept-Encoding": "identity",
                "x-xiaomi-protocal-flag-cli": "PROTOCAL-HTTP2",
                "content-type": "application/x-www-form-urlencoded",
                "MIOT-ENCRYPT-ALGORITHM": "ENCRYPT-RC4",
            }
        )
        session.cookies.update(
            {
                "userId": str(self.user_id),
                "yetAnotherServiceToken": self.service_token,
                "serviceToken": self.service_token,
                "locale": "zh_CN",
                "timezone": time.strftime("%z") or "GMT+08:00",
                "is_daylight": str(time.daylight),
                "dst_offset": str(time.localtime().tm_isdst * 60 * 60 * 1000),
                "channel": "MI_APP_STORE",
            }
        )

        nonce = miutils.gen_nonce()
        signed_nonce = miutils.signed_nonce(self.ssecurity, nonce)
        params = {"data": data_text}
        post_data = miutils.generate_enc_params(
            url, "POST", signed_nonce, nonce, params, self.ssecurity
        )

        try:
            resp = session.post(url, data=post_data, timeout=(6.0, self.timeout))
        except requests.RequestException as exc:
            raise CloudError(f"请求失败：{exc.__class__.__name__}") from exc

        if resp.status_code == 403:
            raise CloudError("云端拒绝了这次请求（403）")
        if resp.status_code != 200:
            raise CloudError(f"云端返回 HTTP {resp.status_code}")

        try:
            body = miutils.decrypt_rc4(
                miutils.signed_nonce(self.ssecurity, post_data["_nonce"]), resp.text
            )
        except Exception as exc:
            raise CloudError(f"响应解密失败：{exc}") from exc
        if isinstance(body, bytes):
            body = body.decode("utf-8", "replace")
        return body

    def _call(self, path: str, payload, allow_retry: bool = True, raw: bool = False) -> dict:
        self._ensure_login()

        data_text = payload if raw else json.dumps(payload)
        raw_resp = self._post(path, data_text)
        if not raw_resp:
            if allow_retry:
                self.relogin()
                return self._call(path, payload, allow_retry=False, raw=raw)
            raise CloudError("云端无响应")

        try:
            data = json.loads(raw_resp)
        except Exception as exc:
            raise CloudError(f"响应不是 JSON：{raw_resp[:120]}") from exc

        if not isinstance(data, dict):
            raise CloudError(f"响应格式异常：{raw_resp[:120]}")

        code = data.get("code")
        if code != 0:
            # 2 / 3 都是认证类错误，换一次 token 再试
            if allow_retry and code in (2, 3, 401):
                self.relogin()
                return self._call(path, payload, allow_retry=False, raw=raw)
            raise CloudError(f"{data.get('message') or '未知错误'} (code={code})")
        return data

    # ------------------------------------------------------------ 业务
    def get_props(self, siids) -> dict[int, bool]:
        """读若干路的 power 属性，返回 {siid: bool}。"""
        siids = [int(s) for s in siids]
        if not siids:
            return {}
        payload = {
            "datasource": 2,
            "params": [{"did": self.did, "siid": s, "piid": 1} for s in siids],
        }
        data = self._call("/miotspec/prop/get", payload)
        result: dict[int, bool] = {}
        for item in data.get("result") or []:
            if item.get("code") == 0 and "value" in item:
                result[int(item["siid"])] = bool(item["value"])
        return result

    def probe_switch_channels(self, limit: int = 20) -> list[int]:
        """数一数这台设备有几路开关，给换了插排之后自动补按钮用。

        插排的 siid 编号不连续（总开关可能在前面，孔位跳着来），
        所以不能按孔数推，只能逐个 siid 读 piid 1：值是真布尔才算一路。
        """
        siids = list(range(1, max(1, int(limit)) + 1))
        payload = {
            "datasource": 2,
            "params": [{"did": self.did, "siid": s, "piid": 1} for s in siids],
        }
        data = self._call("/miotspec/prop/get", payload)
        found: list[int] = []
        for item in data.get("result") or []:
            if item.get("code") != 0:
                continue
            if not isinstance(item.get("value"), bool):
                continue  # 数字/字符串说明这一路不是开关
            found.append(int(item["siid"]))
        return sorted(set(found))

    def set_prop(self, siid: int, on: bool) -> None:
        """开关某一路。"""
        payload = {
            "params": [{"did": self.did, "siid": int(siid), "piid": 1, "value": bool(on)}]
        }
        data = self._call("/miotspec/prop/set", payload)
        for item in data.get("result") or []:
            if int(item.get("siid", -1)) == int(siid) and item.get("code") != 0:
                raise CloudError(f"第 {siid} 路设置失败 code={item.get('code')}")

    def device_list(self) -> list[dict]:
        """整账号的设备清单，填「设备号」时让人从列表里挑，不用手抄 did。"""
        data = self._call(
            "/home/device_list",
            json.dumps({"getVirtualModel": False, "getHuamiDevices": 1}),
            raw=True,
        )
        result = data.get("result") or []
        if isinstance(result, dict):
            result = result.get("list") or []
        items = []
        for item in result:
            if not isinstance(item, dict):
                continue
            did = item.get("did")
            if not did:
                continue
            items.append(
                {
                    "did": str(did),
                    "name": str(item.get("name") or ""),
                    "model": str(item.get("model") or ""),
                    "online": bool(item.get("isOnline")),
                }
            )
        return items

    def device_online(self) -> bool:
        data = self._call(
            "/home/device_list",
            json.dumps({"getVirtualModel": False, "getHuamiDevices": 1}),
            raw=True,
        )
        result = data.get("result") or []
        # 设备列表接口外面套了一层 {"list": [...]}
        if isinstance(result, dict):
            result = result.get("list") or []
        for item in result:
            if isinstance(item, dict) and str(item.get("did")) == self.did:
                return bool(item.get("isOnline"))
        return False

    def invalidate(self) -> None:
        """丢弃缓存，下次调用强制重新登录。"""
        with self._lock:
            self.ssecurity = None
            self.service_token = None
            try:
                self.cache_path.unlink()
            except Exception:
                pass

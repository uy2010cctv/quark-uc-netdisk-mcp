#!/usr/bin/env python3
"""Quark + UC Netdisk local MCP Server (pure Python stdlib, zero dependencies).

Supports both MCP stdio JSON-RPC 2.0 mode and CLI self-test / connectivity check.

Security:
- Never hardcode or commit cookies. Credentials are read exclusively from environment
  variables or a local permission-600 file (~/.config/netdisk.env, overridable via
  NETDISK_ENV_FILE).
- Includes a default 1.0s per-file upload throttle to avoid rate-limiting.

MCP Tools:
1. netdisk_status                 - Check Quark / UC cookie config and online status
2. netdisk_list_dir               - List files and subfolders in a directory
3. netdisk_mkdir                  - Create (or reuse existing) subfolder
4. netdisk_upload_folder          - Recursively upload a local folder (instant upload + OSS multipart)
5. netdisk_create_permanent_share - Create a permanent share link (optional/required passcode)

CLI Usage:
    python3 server.py --self-test
    python3 server.py --check
"""

from __future__ import annotations

import argparse
import base64
import email.utils
import hashlib
import json
import mimetypes
import os
import secrets
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_ENV_FILE = Path.home() / ".config" / "netdisk.env"
SERVER_NAME = "quark-uc-netdisk-mcp"
SERVER_VERSION = "1.0.0"

PLATFORM_CFG: dict[str, dict[str, Any]] = {
    "quark": {
        "name": "夸克网盘",
        "api_base": "https://drive-pc.quark.cn/1/clouddrive",
        "referer": "https://pan.quark.cn/",
        "origin": "https://pan.quark.cn",
        "pr": "ucpro",
        "cookie_env": "QUARK_COOKIE",
        "root_envs": ("QUARK_ROOT_FID", "QUARK_SKU_ROOT_FID"),
    },
    "uc": {
        "name": "UC网盘",
        "api_base": "https://pc-api.uc.cn/1/clouddrive",
        "referer": "https://drive.uc.cn/",
        "origin": "https://drive.uc.cn",
        "pr": "UCBrowser",
        "cookie_env": "UC_COOKIE",
        "root_envs": ("UC_ROOT_FID", "UC_SKU_ROOT_FID"),
    },
}

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
OSS_UA = "aliyun-sdk-js/6.6.1 Chrome 98.0.4758.80 on Windows 10 64-bit"


def get_env_file() -> Path:
    override = os.environ.get("NETDISK_ENV_FILE", "").strip()
    if override:
        return Path(override).expanduser()
    return DEFAULT_ENV_FILE


def load_env_file(path: Path | None = None) -> dict[str, str]:
    target = path if path is not None else get_env_file()
    env: dict[str, str] = {}
    if not target.exists():
        return env
    for raw in target.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        env[k] = v
    return env


def get_setting(key: str) -> str:
    if os.environ.get(key):
        return os.environ[key].strip()
    return load_env_file().get(key, "").strip()


def get_first_setting(keys: tuple[str, ...]) -> str:
    for key in keys:
        val = get_setting(key)
        if val:
            return val
    return ""


class CloudDriveClient:
    def __init__(self, platform: str, cookie: str) -> None:
        if platform not in PLATFORM_CFG:
            raise ValueError(f"Unsupported platform: {platform} (expected 'quark' or 'uc')")
        self.platform = platform
        self.cfg = PLATFORM_CFG[platform]
        self.cookie = cookie.strip()
        if not self.cookie:
            raise RuntimeError(
                f"未配置 {self.cfg['name']} Cookie，请将 {self.cfg['cookie_env']} 填入环境变量或 {get_env_file()}"
            )

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        h = {
            "Cookie": self.cookie,
            "User-Agent": UA,
            "Referer": self.cfg["referer"],
            "Origin": self.cfg["origin"],
            "Accept": "application/json, text/plain, */*",
        }
        if extra:
            h.update(extra)
        return h

    def _api(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        q = {"pr": self.cfg["pr"], "fr": "pc", "uc_param_str": ""}
        if params:
            q.update(params)
        url = f"{self.cfg['api_base']}/{path.lstrip('/')}?{urllib.parse.urlencode(q)}"
        data: bytes | None = None
        extra: dict[str, str] = {}
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            extra["Content-Type"] = "application/json;charset=UTF-8"
        req = urllib.request.Request(url, data=data, headers=self._headers(extra), method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                res = json.loads(raw)
        except urllib.error.HTTPError as exc:
            err_txt = exc.read().decode("utf-8", errors="replace")[:400]
            raise RuntimeError(f"{self.cfg['name']} API {path} HTTP {exc.code}: {err_txt}") from exc
        if res.get("status", 200) >= 400 or res.get("code", 0) != 0:
            raise RuntimeError(
                f"{self.cfg['name']} API {path} error (code={res.get('code')}, msg={res.get('message')})"
            )
        return res

    def list_dir(self, parent_fid: str = "0", page: int = 1, size: int = 100) -> list[dict[str, Any]]:
        res = self._api(
            "GET",
            "file/sort",
            params={
                "pdir_fid": parent_fid,
                "_page": page,
                "_size": size,
                "_fetch_total": 1,
                "_fetch_sub_dirs": 0,
                "_sort": "file_type:asc,updated_at:desc",
            },
        )
        items = (res.get("data") or {}).get("list") or []
        return [
            {
                "fid": it.get("fid"),
                "file_name": it.get("file_name"),
                "dir": bool(it.get("dir")),
                "size": it.get("size", 0),
                "updated_at": it.get("updated_at"),
            }
            for it in items
        ]

    def ensure_dir(self, name: str, parent_fid: str = "0") -> str:
        for item in self.list_dir(parent_fid=parent_fid):
            if item["dir"] and item["file_name"] == name:
                return str(item["fid"])
        res = self._api(
            "POST",
            "file",
            payload={
                "pdir_fid": parent_fid,
                "file_name": name,
                "dir_path": "",
                "dir_init_lock": False,
            },
        )
        return str((res.get("data") or {}).get("fid", ""))

    def upload_file(self, local_path: Path, parent_fid: str) -> dict[str, Any]:
        raw = local_path.read_bytes()
        size = len(raw)
        md5_hex = hashlib.md5(raw).hexdigest()
        sha1_hex = hashlib.sha1(raw).hexdigest()
        mime_type, _ = mimetypes.guess_type(local_path.name)
        mime_type = mime_type or "application/octet-stream"
        now_ms = int(time.time() * 1000)

        pre = self._api(
            "POST",
            "file/upload/pre",
            payload={
                "ccp_hash_update": True,
                "parallel_upload": True,
                "pdir_fid": parent_fid,
                "dir_name": "",
                "size": size,
                "file_name": local_path.name,
                "format_type": mime_type,
                "l_updated_at": now_ms,
                "l_created_at": now_ms,
            },
        )
        pdata = pre.get("data") or {}
        if pdata.get("finish"):
            return {"file_name": local_path.name, "fid": pdata.get("fid"), "mode": "instant_pre"}

        task_id = pdata["task_id"]
        hash_res = self._api(
            "POST",
            "file/update/hash",
            payload={"md5": md5_hex, "sha1": sha1_hex, "task_id": task_id},
        )
        if (hash_res.get("data") or {}).get("finish"):
            return {"file_name": local_path.name, "fid": pdata.get("fid"), "mode": "instant_hash"}

        part_size = int((pre.get("metadata") or {}).get("part_size") or (4 * 1024 * 1024))
        bucket = pdata["bucket"]
        obj_key = pdata["obj_key"]
        upload_id = pdata["upload_id"]
        auth_info = pdata["auth_info"]
        callback = pdata.get("callback") or {}
        upload_url_raw = (
            str(pdata["upload_url"]).replace("https://", "").replace("http://", "").strip("/")
        )
        oss_host = f"https://{bucket}.{upload_url_raw}"

        etags: list[tuple[int, str]] = []
        part_num = 1
        for offset in range(0, max(1, size), part_size):
            chunk = raw[offset : offset + part_size]
            gmt = email.utils.formatdate(usegmt=True)
            auth_meta = (
                f"PUT\n\n{mime_type}\n{gmt}\n"
                f"x-oss-date:{gmt}\n"
                f"x-oss-user-agent:{OSS_UA}\n"
                f"/{bucket}/{obj_key}?partNumber={part_num}&uploadId={upload_id}"
            )
            auth_res = self._api(
                "POST",
                "file/upload/auth",
                payload={"auth_info": auth_info, "auth_meta": auth_meta, "task_id": task_id},
            )
            auth_key = (auth_res.get("data") or {})["auth_key"]
            put_url = f"{oss_host}/{obj_key}?partNumber={part_num}&uploadId={upload_id}"
            put_req = urllib.request.Request(
                put_url,
                data=chunk,
                headers={
                    "Authorization": auth_key,
                    "Content-Type": mime_type,
                    "x-oss-date": gmt,
                    "x-oss-user-agent": OSS_UA,
                },
                method="PUT",
            )
            with urllib.request.urlopen(put_req, timeout=60) as put_resp:
                etag = put_resp.headers.get("ETag", "").strip('"')
                etags.append((part_num, etag))
            part_num += 1

        # CompleteMultipartUpload
        parts_xml = "".join(
            f'<Part><PartNumber>{pn}</PartNumber><ETag>"{et}"</ETag></Part>' for pn, et in etags
        )
        xml_bytes = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            f"<CompleteMultipartUpload>{parts_xml}</CompleteMultipartUpload>"
        ).encode("utf-8")
        content_md5 = base64.b64encode(hashlib.md5(xml_bytes).digest()).decode("ascii")
        cb_b64 = base64.b64encode(
            json.dumps(callback, separators=(",", ":")).encode("utf-8")
        ).decode("ascii")
        gmt = email.utils.formatdate(usegmt=True)
        commit_meta = (
            f"POST\n{content_md5}\napplication/xml\n{gmt}\n"
            f"x-oss-callback:{cb_b64}\n"
            f"x-oss-date:{gmt}\n"
            f"x-oss-user-agent:{OSS_UA}\n"
            f"/{bucket}/{obj_key}?uploadId={upload_id}"
        )
        commit_auth = self._api(
            "POST",
            "file/upload/auth",
            payload={"auth_info": auth_info, "auth_meta": commit_meta, "task_id": task_id},
        )
        commit_key = (commit_auth.get("data") or {})["auth_key"]
        commit_req = urllib.request.Request(
            f"{oss_host}/{obj_key}?uploadId={upload_id}",
            data=xml_bytes,
            headers={
                "Authorization": commit_key,
                "Content-Type": "application/xml",
                "Content-MD5": content_md5,
                "x-oss-callback": cb_b64,
                "x-oss-date": gmt,
                "x-oss-user-agent": OSS_UA,
            },
            method="POST",
        )
        with urllib.request.urlopen(commit_req, timeout=60) as _:
            pass

        self._api("POST", "file/upload/finish", payload={"obj_key": obj_key, "task_id": task_id})
        return {"file_name": local_path.name, "fid": pdata.get("fid"), "mode": "oss_multipart"}

    def upload_folder(
        self,
        local_dir: Path,
        parent_fid: str,
        folder_name: str = "",
        throttle_sec: float = 1.0,
    ) -> dict[str, Any]:
        if not local_dir.is_dir():
            raise FileNotFoundError(f"本地目录不存在: {local_dir}")
        target_name = folder_name.strip() or local_dir.name
        root_fid = self.ensure_dir(target_name, parent_fid=parent_fid)
        uploaded: list[dict[str, Any]] = []

        def _walk(cur_local: Path, cur_fid: str) -> None:
            existing_files = {
                it["file_name"]: it["fid"]
                for it in self.list_dir(parent_fid=cur_fid)
                if not it["dir"]
            }
            for entry in sorted(cur_local.iterdir()):
                if entry.name.startswith("."):
                    continue
                if entry.is_dir():
                    sub_fid = self.ensure_dir(entry.name, parent_fid=cur_fid)
                    _walk(entry, sub_fid)
                elif entry.is_file():
                    if entry.name in existing_files:
                        uploaded.append(
                            {
                                "file_name": entry.name,
                                "fid": existing_files[entry.name],
                                "mode": "already_exists",
                            }
                        )
                        continue
                    res = self.upload_file(entry, parent_fid=cur_fid)
                    uploaded.append(res)
                    if throttle_sec > 0:
                        time.sleep(throttle_sec)

        _walk(local_dir, root_fid)
        return {
            "platform": self.platform,
            "folder_name": target_name,
            "folder_fid": root_fid,
            "uploaded_count": len(uploaded),
            "files": uploaded,
        }

    def create_permanent_share(
        self,
        fid: str,
        title: str,
        with_passcode: bool = False,
    ) -> dict[str, Any]:
        # url_type: 1=no passcode (preferred on Quark), 2=with 4-char passcode (required on UC)
        url_type = 2 if with_passcode else 1
        payload: dict[str, Any] = {
            "fid_list": [fid],
            "title": title,
            "url_type": url_type,
            "expired_type": 1,  # 1 = permanent
        }
        if with_passcode:
            alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz23456789"
            payload["passcode"] = "".join(secrets.choice(alphabet) for _ in range(4))
        share_res = self._api("POST", "share", payload=payload)
        task_id = (share_res.get("data") or {}).get("task_id")
        if not task_id:
            raise RuntimeError(f"创建分享未返回 task_id: {share_res}")

        share_id = ""
        for idx in range(15):
            t_res = self._api("GET", "task", params={"task_id": task_id, "retry_index": idx})
            tdata = t_res.get("data") or {}
            if tdata.get("status") == 2 and tdata.get("share_id"):
                share_id = str(tdata["share_id"])
                break
            time.sleep(0.6)
        if not share_id:
            raise RuntimeError(f"轮询分享任务超时: task_id={task_id}")

        pw_res = self._api("POST", "share/password", payload={"share_id": share_id})
        pw_data = pw_res.get("data") or {}
        return {
            "platform": self.platform,
            "title": title,
            "share_id": share_id,
            "share_url": pw_data.get("share_url", ""),
            "passcode": pw_data.get("passcode") or "无需提取码",
            "expired_type": "永久有效",
        }


# ---------------------------------------------------------------------------
# MCP Stdio JSON-RPC 2.0 Server
# ---------------------------------------------------------------------------

TOOLS_SCHEMA = [
    {
        "name": "netdisk_status",
        "description": "检查环境变量或 ~/.config/netdisk.env 中的夸克/UC Cookie 配置与在线登录状态，返回已配置的默认上传根目录 ID。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "netdisk_list_dir",
        "description": "列出夸克网盘或 UC 网盘指定目录中的文件与子文件夹。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "platform": {"type": "string", "enum": ["quark", "uc"]},
                "parent_fid": {
                    "type": "string",
                    "description": "父目录 fid，根目录为 '0'，留空则使用默认根目录配置",
                },
            },
            "required": ["platform"],
        },
    },
    {
        "name": "netdisk_mkdir",
        "description": "在夸克或 UC 网盘指定目录下创建（或复用同名）文件夹并返回其 fid。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "platform": {"type": "string", "enum": ["quark", "uc"]},
                "name": {"type": "string", "description": "要创建的文件夹名称"},
                "parent_fid": {
                    "type": "string",
                    "description": "父目录 fid，留空则使用默认根目录配置",
                },
            },
            "required": ["platform", "name"],
        },
    },
    {
        "name": "netdisk_upload_folder",
        "description": "将本地整个文件夹递归上传到夸克或 UC 网盘（自动秒传 + 阿里云 OSS 分片 + 默认 1s 防频控节流），返回网盘文件夹 fid 与文件清单。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "platform": {"type": "string", "enum": ["quark", "uc"]},
                "local_dir": {"type": "string", "description": "本地目录绝对路径"},
                "parent_fid": {
                    "type": "string",
                    "description": "目标父目录 fid（留空则自动读取默认根目录环境变量，未配置则使用 '0'）",
                },
                "folder_name": {
                    "type": "string",
                    "description": "网盘内新建目录名（默认同 local_dir 目录名）",
                },
                "throttle_sec": {
                    "type": "number",
                    "description": "每文件上传间隔秒数，默认 1.0",
                },
            },
            "required": ["platform", "local_dir"],
        },
    },
    {
        "name": "netdisk_create_permanent_share",
        "description": "为夸克或 UC 网盘中的文件夹/文件生成永久有效分享链接与提取码。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "platform": {"type": "string", "enum": ["quark", "uc"]},
                "fid": {"type": "string", "description": "目标文件或文件夹 fid"},
                "title": {"type": "string", "description": "分享标题"},
                "with_passcode": {
                    "type": "boolean",
                    "description": "是否带提取码（夸克默认 false，UC 默认 true 且接口要求 4 位提取码）",
                },
            },
            "required": ["platform", "fid", "title"],
        },
    },
]


def _client_for(platform: str) -> CloudDriveClient:
    if platform not in PLATFORM_CFG:
        raise ValueError(f"Unsupported platform: {platform} (expected 'quark' or 'uc')")
    cfg = PLATFORM_CFG[platform]
    return CloudDriveClient(platform, get_setting(cfg["cookie_env"]))


def _resolve_parent_fid(platform: str, explicit_fid: str | None) -> str:
    if explicit_fid:
        return str(explicit_fid)
    if platform not in PLATFORM_CFG:
        raise ValueError(f"Unsupported platform: {platform} (expected 'quark' or 'uc')")
    return get_first_setting(PLATFORM_CFG[platform]["root_envs"]) or "0"


def dispatch_tool(name: str, args: dict[str, Any]) -> Any:
    if name == "netdisk_status":
        env_file = get_env_file()
        out: dict[str, Any] = {
            "env_file": str(env_file),
            "env_exists": env_file.exists(),
            "platforms": {},
        }
        for pf, cfg in PLATFORM_CFG.items():
            ck = get_setting(cfg["cookie_env"])
            rfid = get_first_setting(cfg["root_envs"]) or "0"
            info: dict[str, Any] = {"configured": bool(ck), "default_root_fid": rfid}
            if ck:
                try:
                    items = CloudDriveClient(pf, ck).list_dir(parent_fid=rfid, size=5)
                    info["online"] = True
                    info["sample_items_count"] = len(items)
                except Exception as exc:
                    info["online"] = False
                    info["error"] = str(exc)
            out["platforms"][pf] = info
        return out

    if name == "netdisk_list_dir":
        pf = args["platform"]
        fid = _resolve_parent_fid(pf, args.get("parent_fid"))
        return {"platform": pf, "parent_fid": fid, "items": _client_for(pf).list_dir(fid)}

    if name == "netdisk_mkdir":
        pf = args["platform"]
        fid = _resolve_parent_fid(pf, args.get("parent_fid"))
        new_fid = _client_for(pf).ensure_dir(args["name"], parent_fid=fid)
        return {"platform": pf, "name": args["name"], "fid": new_fid}

    if name == "netdisk_upload_folder":
        pf = args["platform"]
        fid = _resolve_parent_fid(pf, args.get("parent_fid"))
        return _client_for(pf).upload_folder(
            local_dir=Path(args["local_dir"]),
            parent_fid=fid,
            folder_name=str(args.get("folder_name") or ""),
            throttle_sec=float(args.get("throttle_sec", 1.0)),
        )

    if name == "netdisk_create_permanent_share":
        pf = args["platform"]
        with_pass = bool(args.get("with_passcode", pf == "uc"))
        return _client_for(pf).create_permanent_share(
            fid=str(args["fid"]),
            title=str(args["title"]),
            with_passcode=with_pass,
        )

    raise ValueError(f"Unknown tool: {name}")


def handle_rpc(msg: dict[str, Any]) -> dict[str, Any] | None:
    method = msg.get("method")
    req_id = msg.get("id")
    if method == "notifications/initialized":
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "initialize":
        proto = (msg.get("params") or {}).get("protocolVersion") or "2025-03-26"
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": proto,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS_SCHEMA}}
    if method == "tools/call":
        params = msg.get("params") or {}
        tname = params.get("name", "")
        targs = params.get("arguments") or {}
        try:
            res = dispatch_tool(tname, targs)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [
                        {"type": "text", "text": json.dumps(res, ensure_ascii=False, indent=2)}
                    ],
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"ERROR: {exc}"}],
                    "isError": True,
                },
            }
    if req_id is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve_stdio() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        resp = handle_rpc(msg)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0


def self_test() -> int:
    """Run an offline JSON-RPC 2.0 handshake and schema verification."""
    r1 = handle_rpc(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-03-26"},
        }
    )
    assert r1 and r1["result"]["serverInfo"]["name"] == SERVER_NAME
    r_ping = handle_rpc({"jsonrpc": "2.0", "id": 2, "method": "ping"})
    assert r_ping and r_ping["result"] == {}
    r2 = handle_rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    tools = r2["result"]["tools"]
    assert len(tools) == 5

    # Run netdisk_status against an isolated non-existent env path so --self-test stays offline
    saved = {
        k: os.environ.pop(k, None)
        for k in (
            "NETDISK_ENV_FILE",
            "QUARK_COOKIE",
            "UC_COOKIE",
            "QUARK_ROOT_FID",
            "UC_ROOT_FID",
            "QUARK_SKU_ROOT_FID",
            "UC_SKU_ROOT_FID",
        )
    }
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            os.environ["NETDISK_ENV_FILE"] = str(Path(tmpdir) / "missing.env")
            r3 = handle_rpc(
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "netdisk_status", "arguments": {}},
                }
            )
            assert r3 and not r3["result"]["isError"]
    finally:
        os.environ.pop("NETDISK_ENV_FILE", None)
        for k, v in saved.items():
            if v is not None:
                os.environ[k] = v

    print(f"SELF-TEST PASS: {SERVER_NAME} JSON-RPC OK, {len(tools)} tools registered:")
    for t in tools:
        print(f"  - {t['name']}: {t['description']}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Quark + UC Netdisk local MCP Server")
    parser.add_argument("--self-test", action="store_true", help="运行离线协议与工具注册自检")
    parser.add_argument("--check", action="store_true", help="联网检测已配置的夸克/UC Cookie 连通性")
    args = parser.parse_args()
    if args.self_test:
        return self_test()
    if args.check:
        print(json.dumps(dispatch_tool("netdisk_status", {}), ensure_ascii=False, indent=2))
        return 0
    return serve_stdio()


if __name__ == "__main__":
    raise SystemExit(main())

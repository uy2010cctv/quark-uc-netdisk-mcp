# Quark + UC Netdisk MCP Server

[English](README_EN.md) | 简体中文

面向 **夸克网盘（Quark）** 与 **UC 网盘** 的本地 stdio MCP Server，基于纯 Python 3.10+ 标准库实现，零第三方依赖，下载即用。支持 Claude Desktop、Cursor、Windsurf、Claude Code、Codex 与 Antigravity 等兼容 Model Context Protocol（JSON-RPC 2.0）的客户端。

核心能力：

- 双平台统一接入：同一套工具参数切换 `platform="quark"` 或 `platform="uc"`。
- 零外部依赖：仅使用 Python 标准库（`urllib`、`hashlib`、`json` 等），无需 `pip install` 即可直接运行 `python3 server.py`。
- 递归整夹上传：支持目录自动创建/复用、同名文件跳过、MD5/SHA-1 秒传校验与阿里云 OSS 分片上传。
- 永久分享链接：一键生成永久分享链接（夸克默认无提取码，UC 自动生成 4 位提取码）。
- 本地凭据隔离：Cookie 仅从环境变量或权限 `600` 的本机 `~/.config/netdisk.env` 读取，绝不写入代码仓。

---

## MCP 工具列表

| 工具名称 | 功能说明 | 必填参数 | 可选参数 |
| --- | --- | --- | --- |
| `netdisk_status` | 检查夸克/UC Cookie 配置状态、默认根目录 ID 及在线连通性 | 无 | 无 |
| `netdisk_list_dir` | 列出指定目录下的文件与子文件夹 | `platform` (`quark` / `uc`) | `parent_fid`（留空读默认根目录，否则 `'0'`） |
| `netdisk_mkdir` | 创建文件夹；若同名目录已存在则直接返回其 `fid` | `platform`, `name` | `parent_fid` |
| `netdisk_upload_folder` | 递归上传本地整个目录（秒传优先 + OSS 分片 + 节流） | `platform`, `local_dir` | `parent_fid`, `folder_name`, `throttle_sec`（默认 `1.0`） |
| `netdisk_create_permanent_share` | 为指定文件或文件夹生成永久分享链接与提取码 | `platform`, `fid`, `title` | `with_passcode`（夸克默认 `false`，UC 默认 `true`） |

---

## 快速开始

### 1. 获取代码

```bash
git clone https://github.com/uy2010cctv/quark-uc-netdisk-mcp.git
cd quark-uc-netdisk-mcp
```

运行离线自检（无需配置 Cookie）：

```bash
python3 server.py --self-test
```

### 2. 配置 Cookie（推荐本机文件，权限 600）

将示例模板复制到 `~/.config/netdisk.env`：

```bash
mkdir -p ~/.config
cp .env.example ~/.config/netdisk.env
chmod 600 ~/.config/netdisk.env
```

编辑 `~/.config/netdisk.env` 填入你自己的登录 Cookie：

```dotenv
QUARK_COOKIE="从 pan.quark.cn 浏览器开发者工具复制的完整 Cookie"
QUARK_ROOT_FID="0"

UC_COOKIE="从 drive.uc.cn 浏览器开发者工具复制的完整 Cookie"
UC_ROOT_FID="0"
```

Cookie 获取方法：

1. 浏览器登录 [pan.quark.cn](https://pan.quark.cn/)（夸克）或 [drive.uc.cn](https://drive.uc.cn/)（UC）。
2. 打开开发者工具（F12）→ **Network** → 刷新页面，点击任意一条 `file/sort` 请求。
3. 复制 Request Headers 中的整段 `Cookie` 字符串填入 `~/.config/netdisk.env`。
4. 若只需要用其中一个网盘，另一个留空即可。

配置完成后测试实际连通性：

```bash
python3 server.py --check
```

环境变量说明：

- `QUARK_COOKIE` / `UC_COOKIE`：对应平台的登录 Cookie（环境变量优先级高于 `.env` 文件）。
- `QUARK_ROOT_FID` / `UC_ROOT_FID`：可选默认父目录 `fid`，不填默认为根目录 `"0"`（兼容旧变量名 `QUARK_SKU_ROOT_FID` / `UC_SKU_ROOT_FID`）。
- `NETDISK_ENV_FILE`：可选，自定义 `.env` 文件路径（默认为 `~/.config/netdisk.env`）。

---

## MCP 客户端配置示例

### Claude Desktop (`claude_desktop_config.json`) / Antigravity (`mcp_config.json`)

```json
{
  "mcpServers": {
    "netdisk": {
      "command": "python3",
      "args": ["/ABSOLUTE/PATH/TO/quark-uc-netdisk-mcp/server.py"]
    }
  }
}
```

### Cursor (`.cursor/mcp.json`)

如果希望直接通过 MCP `env` 传入参数而不是读 `~/.config/netdisk.env`：

```json
{
  "mcpServers": {
    "netdisk": {
      "command": "python3",
      "args": ["/ABSOLUTE/PATH/TO/quark-uc-netdisk-mcp/server.py"],
      "env": {
        "NETDISK_ENV_FILE": "/Users/yourname/.config/netdisk.env",
        "no_proxy": "*"
      }
    }
  }
}
```

### 可选：作为命令安装

```bash
pip install git+https://github.com/uy2010cctv/quark-uc-netdisk-mcp.git
quark-uc-netdisk-mcp --self-test
```

---

## 已知边界与排障说明

本工具基于实际本地使用场景提炼，以下限制请在使用前了解：

1. **非官方 Web 接口**：调用的是夸克（`drive-pc.quark.cn`）与 UC（`pc-api.uc.cn`）PC 网页端接口；若上游调整字段或风控策略，部分接口可能需要跟进适配。
2. **Cookie 会定期失效**：登录后一段时间或异地登录可能导致接口返回 `HTTP 401/403` 或业务错误码，需手动重新从浏览器复制 Cookie 更新。
3. **macOS 系统代理握手超时**：若本机开启了全局 HTTP/SOCKS 代理，Python `urllib` 直连阿里云 OSS 分片上传时可能触发超时。运行前或在 MCP `env` 中设置 `no_proxy="*"` 可规避。
4. **UC 与夸克提取码差异**：UC 网盘永久分享接口要求传入 4 位字母数字提取码（`url_type=2`），因此 `netdisk_create_permanent_share` 对 UC 默认 `with_passcode=true`；夸克支持无提取码分享（默认 `with_passcode=false`）。
5. **大文件内存占用**：当前 `upload_file` 会先通过 `read_bytes()` 将单个文件读入内存以计算 MD5/SHA-1 并切片，不适合单个多 GB 的超大视频文件；建议用于常规文档、代码包与中小型素材目录。
6. **内置上传节流**：`upload_folder` 默认每上传一个文件休眠 `1.0` 秒（可通过 `throttle_sec` 调整），避免高频并发触发平台限流。

---

## 测试

```bash
python3 server.py --self-test
python3 -m unittest discover -s tests -v
```

---

## 安全与合规声明

- 本项目仅在本地运行，不会向任何第三方服务器发送你的 Cookie 或文件内容。
- 请勿将真实 Cookie 提交到 Git 仓库、日志或公开文档中。
- 使用者需自行遵守夸克网盘、UC 网盘的服务条款及相关版权法规，仅上传和分享拥有合法权限的文件。

## License

MIT

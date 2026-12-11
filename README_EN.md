# Quark + UC Netdisk MCP Server

English | [简体中文](README.md)

A local stdio Model Context Protocol (MCP) server for **Quark Netdisk (夸克网盘)** and **UC Netdisk (UC网盘)** written in pure Python 3.10+ standard library with zero external runtime dependencies.

Works with Claude Desktop, Cursor, Windsurf, Claude Code, Codex, Antigravity, and any MCP client speaking stdio JSON-RPC 2.0.

Key features:

- Unified dual-drive interface: switch between Quark (`platform="quark"`) and UC (`platform="uc"`) using the same 5 tools.
- Zero runtime dependencies: stdlib-only single-file server (`python3 server.py`), no build step or `pip install` required.
- Recursive folder sync: creates or reuses folders, skips existing filenames, checks MD5/SHA-1 instant upload first, and falls back to Aliyun OSS multipart upload.
- Permanent share links: generates permanent links for files or folders (passcode-free by default on Quark; 4-char passcode by default on UC).
- Local-only credentials: reads cookies exclusively from environment variables or `~/.config/netdisk.env` (`chmod 600`).

---

## MCP Tools

| Tool | Description | Required Args | Optional Args |
| --- | --- | --- | --- |
| `netdisk_status` | Check Quark / UC cookie configuration, default root folder ID, and online status | None | None |
| `netdisk_list_dir` | List files and subfolders under a directory | `platform` (`quark` \| `uc`) | `parent_fid` (defaults to configured root or `"0"`) |
| `netdisk_mkdir` | Create a folder, or reuse existing folder with the same name | `platform`, `name` | `parent_fid` |
| `netdisk_upload_folder` | Recursively upload a local directory (instant hash check + OSS multipart + throttling) | `platform`, `local_dir` | `parent_fid`, `folder_name`, `throttle_sec` (default `1.0`) |
| `netdisk_create_permanent_share` | Create a permanent share URL and optional/required passcode | `platform`, `fid`, `title` | `with_passcode` (`false` default for Quark, `true` default for UC) |

---

## Quick Start

### 1. Clone and run offline self-test

```bash
git clone https://github.com/uy2010cctv/quark-uc-netdisk-mcp.git
cd quark-uc-netdisk-mcp
python3 server.py --self-test
```

### 2. Configure cookies locally

```bash
mkdir -p ~/.config
cp .env.example ~/.config/netdisk.env
chmod 600 ~/.config/netdisk.env
```

Edit `~/.config/netdisk.env` with cookies copied from your browser DevTools Network tab (`pan.quark.cn` for Quark, `drive.uc.cn` for UC):

```dotenv
QUARK_COOKIE="your_quark_cookie_string"
QUARK_ROOT_FID="0"

UC_COOKIE="your_uc_cookie_string"
UC_ROOT_FID="0"
```

Verify live connectivity:

```bash
python3 server.py --check
```

Supported environment variables:

- `QUARK_COOKIE` / `UC_COOKIE`: session cookies (environment variables override `~/.config/netdisk.env`).
- `QUARK_ROOT_FID` / `UC_ROOT_FID`: optional default parent `fid` (defaults to `"0"`; also falls back to legacy `QUARK_SKU_ROOT_FID` / `UC_SKU_ROOT_FID`).
- `NETDISK_ENV_FILE`: optional override path for the `.env` file.

---

## MCP Client Configuration

### Claude Desktop / Antigravity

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

### Optional CLI installation

```bash
pip install git+https://github.com/uy2010cctv/quark-uc-netdisk-mcp.git
quark-uc-netdisk-mcp --self-test
```

---

## Known Limitations & Troubleshooting

1. **Unofficial Web APIs**: Talks to Quark (`drive-pc.quark.cn`) and UC (`pc-api.uc.cn`) desktop web endpoints. Upstream header or parameter changes may break requests until updated.
2. **Cookie expiration**: Session cookies expire periodically and return HTTP 401/403 or API error codes; refresh them manually from browser DevTools.
3. **macOS system proxy timeouts**: If a local HTTP/SOCKS system proxy is active, Python `urllib` uploads to Aliyun OSS endpoints can time out during TLS handshake. Set `no_proxy="*"` when running or inside the MCP `env` block.
4. **UC passcode requirement**: UC permanent share creation expects a 4-character alphanumeric passcode (`url_type=2`), so `with_passcode` defaults to `true` on UC and `false` on Quark.
5. **Memory usage on very large files**: `upload_file` currently reads each file via `read_bytes()` to hash and chunk it, so multi-GB single files are not streamed yet.
6. **Rate-limit throttle**: `upload_folder` sleeps `1.0` second between uploaded files by default (`throttle_sec`).

---

## Testing

```bash
python3 server.py --self-test
python3 -m unittest discover -s tests -v
```

---

## Security & Compliance

- Runs locally; cookies and files are sent only to Quark/UC and their Aliyun OSS upload endpoints.
- Never commit real cookies to git.
- You are responsible for complying with Quark Netdisk and UC Netdisk terms of service and applicable copyright laws.

## License

MIT

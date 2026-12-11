from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import server


class FakeHTTPResponse:
    def __init__(self, body: dict | bytes, headers: dict[str, str] | None = None) -> None:
        if isinstance(body, dict):
            self._raw = json.dumps(body).encode("utf-8")
        else:
            self._raw = body
        self.headers = headers or {}

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> "FakeHTTPResponse":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None


class ServerProtocolTest(unittest.TestCase):
    def test_initialize_and_ping_and_tools_list(self) -> None:
        init_resp = server.handle_rpc(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26"},
            }
        )
        assert init_resp is not None
        self.assertEqual(init_resp["result"]["serverInfo"]["name"], server.SERVER_NAME)
        self.assertEqual(init_resp["result"]["protocolVersion"], "2025-03-26")

        ping_resp = server.handle_rpc({"jsonrpc": "2.0", "id": 2, "method": "ping"})
        self.assertEqual(ping_resp, {"jsonrpc": "2.0", "id": 2, "result": {}})

        notif_resp = server.handle_rpc({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertIsNone(notif_resp)

        list_resp = server.handle_rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        assert list_resp is not None
        names = [t["name"] for t in list_resp["result"]["tools"]]
        self.assertEqual(
            names,
            [
                "netdisk_status",
                "netdisk_list_dir",
                "netdisk_mkdir",
                "netdisk_upload_folder",
                "netdisk_create_permanent_share",
            ],
        )

    def test_unknown_method_and_tool_errors(self) -> None:
        unknown_m = server.handle_rpc({"jsonrpc": "2.0", "id": 9, "method": "nonexistent/method"})
        assert unknown_m is not None
        self.assertEqual(unknown_m["error"]["code"], -32601)

        unknown_t = server.handle_rpc(
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {"name": "no_such_tool", "arguments": {}},
            }
        )
        assert unknown_t is not None
        self.assertTrue(unknown_t["result"]["isError"])
        self.assertIn("Unknown tool", unknown_t["result"]["content"][0]["text"])

    def test_stdio_loop(self) -> None:
        stdin_data = (
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"})
            + "\n"
            + "not-json\n"
            + json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
            + "\n"
        )
        fake_in = io.StringIO(stdin_data)
        fake_out = io.StringIO()
        with mock.patch.object(server.sys, "stdin", fake_in), mock.patch.object(
            server.sys, "stdout", fake_out
        ):
            rc = server.serve_stdio()
        self.assertEqual(rc, 0)
        lines = [line for line in fake_out.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0])["result"], {})


class EnvAndSettingsTest(unittest.TestCase):
    def test_env_file_parsing_and_legacy_root_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / "netdisk.env"
            env_path.write_text(
                "\n".join(
                    [
                        "# comment",
                        'QUARK_COOKIE="k1=v1; k2=v2"',
                        "QUARK_SKU_ROOT_FID='legacy_q_root'",
                        "UC_COOKIE=uc_k=uc_v",
                        "UC_ROOT_FID=uc_new_root",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            clean_env = {"NETDISK_ENV_FILE": str(env_path)}
            with mock.patch.dict(os.environ, clean_env, clear=True):
                self.assertEqual(server.get_setting("QUARK_COOKIE"), "k1=v1; k2=v2")
                self.assertEqual(server._resolve_parent_fid("quark", None), "legacy_q_root")
                self.assertEqual(server._resolve_parent_fid("uc", None), "uc_new_root")
                self.assertEqual(server._resolve_parent_fid("uc", "explicit_fid"), "explicit_fid")


class CloudDriveClientTest(unittest.TestCase):
    def test_list_dir_and_ensure_dir(self) -> None:
        client = server.CloudDriveClient("quark", "sid=test")
        responses = [
            FakeHTTPResponse(
                {
                    "status": 200,
                    "code": 0,
                    "data": {
                        "list": [
                            {"fid": "d1", "file_name": "docs", "dir": True, "size": 0},
                            {"fid": "f1", "file_name": "readme.txt", "dir": False, "size": 42},
                        ]
                    },
                }
            ),
            FakeHTTPResponse({"status": 200, "code": 0, "data": {"list": []}}),
            FakeHTTPResponse({"status": 200, "code": 0, "data": {"fid": "d_created"}}),
        ]
        with mock.patch("urllib.request.urlopen", side_effect=responses):
            self.assertEqual(client.ensure_dir("docs", parent_fid="0"), "d1")
            self.assertEqual(client.ensure_dir("new_dir", parent_fid="0"), "d_created")

    def test_upload_file_instant_hash_and_oss_multipart(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            f = Path(tmpdir) / "sample.txt"
            f.write_bytes(b"hello quark and uc")

            client = server.CloudDriveClient("quark", "sid=test")
            instant_responses = [
                FakeHTTPResponse(
                    {"status": 200, "code": 0, "data": {"finish": False, "task_id": "t1", "fid": "f_fast"}}
                ),
                FakeHTTPResponse({"status": 200, "code": 0, "data": {"finish": True}}),
            ]
            with mock.patch("urllib.request.urlopen", side_effect=instant_responses):
                res = client.upload_file(f, parent_fid="0")
            self.assertEqual(res["mode"], "instant_hash")
            self.assertEqual(res["fid"], "f_fast")

            multipart_responses = [
                FakeHTTPResponse(
                    {
                        "status": 200,
                        "code": 0,
                        "metadata": {"part_size": 10},
                        "data": {
                            "finish": False,
                            "task_id": "t2",
                            "fid": "f_oss",
                            "bucket": "test-bucket",
                            "obj_key": "obj/1",
                            "upload_id": "u1",
                            "auth_info": "ai",
                            "upload_url": "https://oss-cn-hangzhou.aliyuncs.com",
                            "callback": {"callbackUrl": "https://example.invalid"},
                        },
                    }
                ),
                FakeHTTPResponse({"status": 200, "code": 0, "data": {"finish": False}}),
                # Part 1 auth + PUT
                FakeHTTPResponse({"status": 200, "code": 0, "data": {"auth_key": "OSS k:s1"}}),
                FakeHTTPResponse(b"", headers={"ETag": '"etag-1"'}),
                # Part 2 auth + PUT
                FakeHTTPResponse({"status": 200, "code": 0, "data": {"auth_key": "OSS k:s2"}}),
                FakeHTTPResponse(b"", headers={"ETag": '"etag-2"'}),
                # CompleteMultipartUpload auth + POST
                FakeHTTPResponse({"status": 200, "code": 0, "data": {"auth_key": "OSS k:commit"}}),
                FakeHTTPResponse(b"<CompleteMultipartUploadResult/>"),
                # Finalize
                FakeHTTPResponse({"status": 200, "code": 0, "data": {}}),
            ]
            with mock.patch("urllib.request.urlopen", side_effect=multipart_responses):
                res2 = client.upload_file(f, parent_fid="0")
            self.assertEqual(res2["mode"], "oss_multipart")
            self.assertEqual(res2["fid"], "f_oss")

    def test_create_permanent_share_uc_with_passcode(self) -> None:
        client = server.CloudDriveClient("uc", "sid=test")
        seen_payloads: list[dict] = []

        def fake_urlopen(req, timeout=30):
            if req.data:
                seen_payloads.append(json.loads(req.data.decode("utf-8")))
            url = req.full_url
            if "/share?" in url:
                return FakeHTTPResponse({"status": 200, "code": 0, "data": {"task_id": "st1"}})
            if "/task?" in url:
                return FakeHTTPResponse(
                    {"status": 200, "code": 0, "data": {"status": 2, "share_id": "sh_123"}}
                )
            if "/share/password?" in url:
                return FakeHTTPResponse(
                    {
                        "status": 200,
                        "code": 0,
                        "data": {"share_url": "https://drive.uc.cn/s/demo", "passcode": "Ab23"},
                    }
                )
            raise AssertionError(f"Unexpected URL: {url}")

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = client.create_permanent_share(fid="f1", title="Demo Pack", with_passcode=True)

        self.assertEqual(res["platform"], "uc")
        self.assertEqual(res["share_id"], "sh_123")
        self.assertEqual(res["share_url"], "https://drive.uc.cn/s/demo")
        self.assertEqual(res["passcode"], "Ab23")
        self.assertEqual(seen_payloads[0]["url_type"], 2)
        self.assertEqual(len(seen_payloads[0]["passcode"]), 4)


if __name__ == "__main__":
    unittest.main()

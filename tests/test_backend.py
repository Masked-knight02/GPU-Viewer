from __future__ import annotations

import importlib.util
import json
import os
import socket
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

try:
    import paramiko  # type: ignore[import-not-found]

    HAS_REAL_PARAMIKO = True
    paramiko_stub: types.ModuleType | None = None
    ssh_exc_stub: types.ModuleType | None = None
except ImportError:
    HAS_REAL_PARAMIKO = False

    class SSHException(Exception):
        pass

    class AuthenticationException(SSHException):
        pass

    class PasswordRequiredException(SSHException):
        pass

    class BadHostKeyException(SSHException):
        pass

    class NoValidConnectionsError(OSError):
        pass

    class _StubPKey:
        @classmethod
        def from_private_key_file(cls, filename: str, password: str | None = None) -> "_StubPKey":
            raise SSHException("abstract PKey")

    class _StubEd25519Key(_StubPKey):
        @classmethod
        def from_private_key_file(cls, filename: str, password: str | None = None) -> "_StubEd25519Key":
            return cls()

    class _StubRSAKey(_StubPKey):
        @classmethod
        def from_private_key_file(cls, filename: str, password: str | None = None) -> "_StubRSAKey":
            return cls()

    class _StubECDSAKey(_StubPKey):
        @classmethod
        def from_private_key_file(cls, filename: str, password: str | None = None) -> "_StubECDSAKey":
            return cls()

    class _StubAutoAddPolicy:
        pass

    class _StubSSHClient:
        def set_missing_host_key_policy(self, policy: Any) -> None:
            pass

        def connect(self, **kwargs: Any) -> None:
            pass

        def exec_command(self, command: str, timeout: float | None = None) -> tuple[Any, Any, Any]:
            raise SSHException("stub")

        def get_transport(self) -> Any:
            return None

        def close(self) -> None:
            pass

    paramiko_stub = types.ModuleType("paramiko")
    ssh_exc_stub = types.ModuleType("paramiko.ssh_exception")
    ssh_exc_stub.SSHException = SSHException  # type: ignore[attr-defined]
    ssh_exc_stub.AuthenticationException = AuthenticationException  # type: ignore[attr-defined]
    ssh_exc_stub.PasswordRequiredException = PasswordRequiredException  # type: ignore[attr-defined]
    ssh_exc_stub.BadHostKeyException = BadHostKeyException  # type: ignore[attr-defined]
    ssh_exc_stub.NoValidConnectionsError = NoValidConnectionsError  # type: ignore[attr-defined]

    paramiko_stub.ssh_exception = ssh_exc_stub  # type: ignore[attr-defined]
    paramiko_stub.SSHException = SSHException  # type: ignore[attr-defined]
    paramiko_stub.AuthenticationException = AuthenticationException  # type: ignore[attr-defined]
    paramiko_stub.PasswordRequiredException = PasswordRequiredException  # type: ignore[attr-defined]
    paramiko_stub.BadHostKeyException = BadHostKeyException  # type: ignore[attr-defined]
    paramiko_stub.NoValidConnectionsError = NoValidConnectionsError  # type: ignore[attr-defined]
    paramiko_stub.AutoAddPolicy = _StubAutoAddPolicy  # type: ignore[attr-defined]
    paramiko_stub.PKey = _StubPKey  # type: ignore[attr-defined]
    paramiko_stub.Ed25519Key = _StubEd25519Key  # type: ignore[attr-defined]
    paramiko_stub.RSAKey = _StubRSAKey  # type: ignore[attr-defined]
    paramiko_stub.ECDSAKey = _StubECDSAKey  # type: ignore[attr-defined]
    paramiko_stub.SSHClient = _StubSSHClient  # type: ignore[attr-defined]

    paramiko = paramiko_stub

import app  # noqa: E402
import ssh_monitor  # noqa: E402


def _make_stream(text: str, exit_code: int = 0) -> MagicMock:
    stream = MagicMock()
    stream.read.return_value = text.encode("utf-8")
    channel = MagicMock()
    channel.recv_exit_status.return_value = exit_code
    stream.channel = channel
    return stream


def _make_exec_result(stdout_text: str, stderr_text: str = "", exit_code: int = 0) -> tuple[MagicMock, MagicMock, MagicMock]:
    return (MagicMock(), _make_stream(stdout_text, exit_code), _make_stream(stderr_text, exit_code))


SAMPLE_PROBE_OUTPUT = "\n".join(
    [
        "===GPU===",
        "0, GPU-aaaa-1111, NVIDIA GeForce RTX 4090, 1024, 24564, 5, 42, 35.50, 450.00",
        "1, GPU-bbbb-2222, NVIDIA GeForce RTX 4090, 22000, 24564, 96, 83, 410.25, 450.00",
        "===GPU_RC:0===",
        "===PROC===",
        "GPU-bbbb-2222, 12345, python, 18000",
        "GPU-bbbb-2222, 23456, python3, 4000",
        "===PS===",
        "12345 alice_researcher python train.py --epochs 100 --batch 32,64",
        "23456 root /opt/conda/bin/python eval.py",
        "===STAT1===",
        "cpu  1000 0 200 8800 0 0 0 0 0 0",
        "===STAT2===",
        "cpu  1300 0 300 9400 0 0 0 0 0 0",
        "===MEM===",
        "MemTotal:       65536000 kB",
        "MemFree:        10000000 kB",
        "MemAvailable:   32768000 kB",
        "===DISK===",
        "Filesystem     1-blocks      Used Available Capacity Mounted on",
        "/dev/sda1   107374182400 42949672960 64424509440      40% /",
        "Filesystem     1-blocks      Used Available Capacity Mounted on",
        "/dev/nvme0n1 214748364800 53687091200 161061273600      25% /root/autodl-tmp",
        "===END===",
    ]
)


class TestParseSshCommand(unittest.TestCase):
    def test_autodl_standard_p_space(self) -> None:
        res = ssh_monitor.parse_ssh_command("ssh -p 38123 root@connect.bjb1.seetacloud.com")
        self.assertEqual(res["host"], "connect.bjb1.seetacloud.com")
        self.assertEqual(res["port"], 38123)
        self.assertEqual(res["username"], "root")
        self.assertEqual(res["ssh_command"], "ssh -p 38123 root@connect.bjb1.seetacloud.com")

    def test_compact_p_flag(self) -> None:
        res = ssh_monitor.parse_ssh_command("ssh -p38123 root@connect.bjb1.seetacloud.com")
        self.assertEqual(res["port"], 38123)
        self.assertEqual(res["host"], "connect.bjb1.seetacloud.com")

    def test_trailing_p_flag_after_target(self) -> None:
        res = ssh_monitor.parse_ssh_command("ssh alice@10.0.0.5 -p 2222")
        self.assertEqual(res["host"], "10.0.0.5")
        self.assertEqual(res["port"], 2222)
        self.assertEqual(res["username"], "alice")

    def test_omitted_port_defaults_to_22(self) -> None:
        res = ssh_monitor.parse_ssh_command("ssh researcher@192.168.1.100")
        self.assertEqual(res["port"], 22)
        self.assertEqual(res["ssh_command"], "ssh researcher@192.168.1.100")

    def test_extra_ssh_flags_and_l_user(self) -> None:
        res = ssh_monitor.parse_ssh_command(
            'ssh -N -i "~/.ssh/lab key" -o StrictHostKeyChecking=no -L 8888:localhost:8888 -l labuser gpu.example.edu'
        )
        self.assertEqual(res["host"], "gpu.example.edu")
        self.assertEqual(res["port"], 22)
        self.assertEqual(res["username"], "labuser")

    def test_outer_quotes_and_line_continuations(self) -> None:
        res = ssh_monitor.parse_ssh_command('"ssh -p 22022 \\\n root@connect.west.gpuhub.com"')
        self.assertEqual(res["host"], "connect.west.gpuhub.com")
        self.assertEqual(res["port"], 22022)
        self.assertEqual(res["username"], "root")

        res2 = ssh_monitor.parse_ssh_command('"ssh -p 38123 root@host"')
        self.assertEqual(res2["host"], "host")
        self.assertEqual(res2["port"], 38123)
        self.assertEqual(res2["username"], "root")

        res3 = ssh_monitor.parse_ssh_command(r'"C:\Windows\System32\OpenSSH\ssh.exe -p 2222 user@host"')
        self.assertEqual(res3["host"], "host")
        self.assertEqual(res3["port"], 2222)
        self.assertEqual(res3["username"], "user")

    def test_individually_quoted_executable_and_target(self) -> None:
        res1 = ssh_monitor.parse_ssh_command(r'"ssh.exe" -p 2222 "user@host"')
        self.assertEqual(res1["host"], "host")
        self.assertEqual(res1["port"], 2222)
        self.assertEqual(res1["username"], "user")
        self.assertEqual(res1["ssh_command"], "ssh -p 2222 user@host")

        res2 = ssh_monitor.parse_ssh_command(r'"C:\Program Files\OpenSSH\ssh.exe" -p 2222 "user@host"')
        self.assertEqual(res2["host"], "host")
        self.assertEqual(res2["port"], 2222)
        self.assertEqual(res2["username"], "user")
        self.assertEqual(res2["ssh_command"], "ssh -p 2222 user@host")

    def test_inline_host_port_and_ipv6(self) -> None:
        res1 = ssh_monitor.parse_ssh_command("ubuntu@192.168.10.2:22222")
        self.assertEqual(res1["host"], "192.168.10.2")
        self.assertEqual(res1["port"], 22222)
        self.assertEqual(res1["username"], "ubuntu")

        res2 = ssh_monitor.parse_ssh_command("ssh root@[2001:db8::1]:2022")
        self.assertEqual(res2["host"], "2001:db8::1")
        self.assertEqual(res2["port"], 2022)

        res3 = ssh_monitor.parse_ssh_command("ssh root@::1")
        self.assertEqual(res3["host"], "::1")
        self.assertEqual(res3["port"], 22)

        res4 = ssh_monitor.parse_ssh_command("ssh root@[::1]")
        self.assertEqual(res4["host"], "::1")
        self.assertEqual(res4["port"], 22)

    def test_windows_ssh_exe_backslash_path(self) -> None:
        res1 = ssh_monitor.parse_ssh_command(r"C:\Windows\System32\OpenSSH\ssh.exe -p 2222 user@host")
        self.assertEqual(res1["host"], "host")
        self.assertEqual(res1["port"], 2222)
        self.assertEqual(res1["username"], "user")
        self.assertEqual(res1["ssh_command"], "ssh -p 2222 user@host")

        res2 = ssh_monitor.parse_ssh_command(r'"C:\Program Files\OpenSSH\ssh.exe" -p 2200 alice@10.0.0.8')
        self.assertEqual(res2["host"], "10.0.0.8")
        self.assertEqual(res2["port"], 2200)
        self.assertEqual(res2["username"], "alice")

    def test_invalid_commands_raise_value_error(self) -> None:
        bad_inputs = [
            "",
            "   ",
            "ssh",
            "ssh -p 38123",
            "ssh -p abc root@host",
            "ssh -p +38123 root@host",
            "ssh -p 38_123 root@host",
            "ssh -p 70000 root@host",
            "ssh -p 0 root@host",
            "ssh -p",
            "ssh root@1.2.3.4:abc",
            "ssh root@[::1]:abc",
            "ssh root@[::1",
            "ssh host_without_user",
            'ssh -p 22 "unclosed@host',
        ]
        for raw in bad_inputs:
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    ssh_monitor.parse_ssh_command(raw)

    def test_parse_ssh_precedence_flags_and_errors(self) -> None:
        r1 = ssh_monitor.parse_ssh_command("ssh -p 2222 root@host:3333")
        self.assertEqual((r1["port"], r1["host"]), (2222, "host"))

        r2 = ssh_monitor.parse_ssh_command("ssh -l bob alice@host")
        self.assertEqual(r2["username"], "alice")

        r3 = ssh_monitor.parse_ssh_command("ssh -4 -6 -A -C -v -p 2222 -- root@host")
        self.assertEqual((r3["port"], r3["username"], r3["host"]), (2222, "root", "host"))

        for bad in ("ssh -o", 'ssh -l "" host', "ssh root@host:"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    ssh_monitor.parse_ssh_command(bad)


class TestParseNvidiaSmiGpus(unittest.TestCase):
    def test_multi_gpu_parse(self) -> None:
        csv_text = (
            "0, GPU-111, NVIDIA GeForce RTX 4090, 2456, 24564, 15, 45, 55.25, 450.00\n"
            "1, GPU-222, NVIDIA A100-SXM4-80GB, 80000, 81920, 99, 76, 380.00, 400.00\n"
        )
        gpus = ssh_monitor.parse_nvidia_smi_gpus(csv_text)
        self.assertEqual(len(gpus), 2)
        self.assertEqual(gpus[0]["index"], 0)
        self.assertEqual(gpus[0]["uuid"], "GPU-111")
        self.assertEqual(gpus[0]["memory_used_mb"], 2456)
        self.assertEqual(gpus[0]["memory_total_mb"], 24564)
        self.assertEqual(gpus[0]["memory_percent"], 10.0)
        self.assertEqual(gpus[0]["power_draw_w"], 55.25)
        self.assertEqual(gpus[1]["utilization_gpu"], 99)

    def test_na_and_not_supported_become_none(self) -> None:
        csv_text = "0, GPU-111, Tesla V100, 1000, 16384, [N/A], [Not Supported], Err!, [Unknown Error]\n"
        gpus = ssh_monitor.parse_nvidia_smi_gpus(csv_text)
        self.assertEqual(len(gpus), 1)
        self.assertIsNone(gpus[0]["utilization_gpu"])
        self.assertIsNone(gpus[0]["temperature_gpu"])
        self.assertIsNone(gpus[0]["power_draw_w"])
        self.assertIsNone(gpus[0]["power_limit_w"])

    def test_zero_total_vram_guard(self) -> None:
        csv_text = "0, GPU-111, Virtual GPU, 0, 0, 0, 40, 10, 100\n"
        gpus = ssh_monitor.parse_nvidia_smi_gpus(csv_text)
        self.assertIsNone(gpus[0]["memory_percent"])

    def test_empty_and_no_devices(self) -> None:
        self.assertEqual(ssh_monitor.parse_nvidia_smi_gpus(""), [])
        self.assertEqual(ssh_monitor.parse_nvidia_smi_gpus("No devices were found\n"), [])

    def test_non_csv_diagnostic_lines_tolerated(self) -> None:
        csv_text = "Warning: persistence mode disabled\n0, GPU-1, RTX 3090, 500, 24576, 1, 35, 20, 350\n"
        gpus = ssh_monitor.parse_nvidia_smi_gpus(csv_text)
        self.assertEqual(len(gpus), 1)
        self.assertEqual(gpus[0]["index"], 0)

    def test_quoted_gpu_name_with_commas_and_initial_space(self) -> None:
        csv_text = '0, GPU-111, "NVIDIA A100, SXM4-80GB", 1024, 81920, 50, 45, 100.5, 400.0\n'
        gpus = ssh_monitor.parse_nvidia_smi_gpus(csv_text)
        self.assertEqual(len(gpus), 1)
        self.assertEqual(gpus[0]["uuid"], "GPU-111")
        self.assertEqual(gpus[0]["name"], "NVIDIA A100, SXM4-80GB")
        self.assertEqual(gpus[0]["memory_used_mb"], 1024)
        self.assertEqual(gpus[0]["memory_total_mb"], 81920)
        self.assertEqual(gpus[0]["utilization_gpu"], 50)
        self.assertEqual(gpus[0]["temperature_gpu"], 45)
        self.assertEqual(gpus[0]["power_draw_w"], 100.5)
        self.assertEqual(gpus[0]["power_limit_w"], 400)

    def test_parse_nvidia_smi_nan_inf_sanitized_to_none_and_strict_json_safe(self) -> None:
        csv_text = "0, GPU-nan, RTX 4090, 1024, 24564, nan, inf, -inf, 450.0\n"
        gpus = ssh_monitor.parse_nvidia_smi_gpus(csv_text)
        self.assertEqual(len(gpus), 1)
        self.assertIsNone(gpus[0]["utilization_gpu"])
        self.assertIsNone(gpus[0]["temperature_gpu"])
        self.assertIsNone(gpus[0]["power_draw_w"])
        self.assertIsNone(ssh_monitor._normalize_number(float("nan")))
        self.assertIsNone(ssh_monitor._normalize_number(float("inf")))
        dumped = json.dumps({"gpus": gpus}, allow_nan=False)
        self.assertNotIn("NaN", dumped)
        self.assertNotIn("Infinity", dumped)


class TestParseProcessesAndPs(unittest.TestCase):
    def test_ps_long_usernames_and_commas_in_args(self) -> None:
        ps_text = (
            "  101 very_long_username_12345 python train.py --lr 1e-4 --gpus 0,1\n"
            "  202 root /usr/bin/python3 -m torch.distributed.run\n"
            "badline ignored\n"
        )
        ps_map = ssh_monitor.parse_ps_output(ps_text)
        self.assertEqual(ps_map[101]["user"], "very_long_username_12345")
        self.assertEqual(ps_map[101]["command"], "python train.py --lr 1e-4 --gpus 0,1")
        self.assertEqual(ps_map[202]["user"], "root")

    def test_join_processes_by_uuid_and_pid(self) -> None:
        ps_map = ssh_monitor.parse_ps_output("101 alice python train.py --batch 64\n")
        proc_csv = "GPU-aaa, 101, python, 12345\nGPU-aaa, 999, /usr/bin/vllm, 4096\n"
        grouped = ssh_monitor.parse_nvidia_smi_processes(proc_csv, ps_map)
        self.assertEqual(len(grouped["GPU-aaa"]), 2)
        self.assertEqual(grouped["GPU-aaa"][0]["user"], "alice")
        self.assertEqual(grouped["GPU-aaa"][0]["command"], "python train.py --batch 64")
        self.assertEqual(grouped["GPU-aaa"][0]["used_memory_mb"], 12345)
        self.assertEqual(grouped["GPU-aaa"][1]["user"], "unknown")
        self.assertEqual(grouped["GPU-aaa"][1]["command"], "/usr/bin/vllm")

    def test_empty_and_malformed_process_lines(self) -> None:
        self.assertEqual(ssh_monitor.parse_nvidia_smi_processes("", {}), {})
        self.assertEqual(
            ssh_monitor.parse_nvidia_smi_processes("[No running processes found]\nGPU-a, [N/A], python, 100\n", {}),
            {},
        )

    def test_quoted_process_name_with_commas_and_initial_space(self) -> None:
        proc_csv = 'GPU-111, 456, "my, gpu, worker", 2048\n'
        grouped = ssh_monitor.parse_nvidia_smi_processes(proc_csv, {})
        self.assertEqual(len(grouped["GPU-111"]), 1)
        self.assertEqual(grouped["GPU-111"][0]["pid"], 456)
        self.assertEqual(grouped["GPU-111"][0]["command"], "my, gpu, worker")
        self.assertEqual(grouped["GPU-111"][0]["used_memory_mb"], 2048)

    def test_parse_processes_three_col_and_exited_fallback(self) -> None:
        grouped = ssh_monitor.parse_nvidia_smi_processes("GPU-1, 999, 512\n", {})
        self.assertEqual(
            grouped["GPU-1"],
            [{"pid": 999, "user": "unknown", "used_memory_mb": 512, "command": "(process exited)"}],
        )


class TestParseHostMetrics(unittest.TestCase):
    def test_sectioned_host_metrics(self) -> None:
        metrics = ssh_monitor.parse_host_metrics(SAMPLE_PROBE_OUTPUT)
        # total1=10000, idle1=8800; total2=11000, idle2=9400 -> diff total=1000, idle=600 -> 40.0%
        self.assertEqual(metrics["cpu_percent"], 40.0)
        self.assertEqual(metrics["memory_total_mb"], 64000)
        self.assertEqual(metrics["memory_used_mb"], 32000)
        self.assertEqual(metrics["memory_percent"], 50.0)
        self.assertEqual(len(metrics["disks"]), 2)
        self.assertEqual(metrics["disks"][0]["mount"], "/")
        self.assertEqual(metrics["disks"][0]["free_gb"], 60.0)
        self.assertEqual(metrics["disks"][1]["mount"], "/root/autodl-tmp")
        self.assertEqual(metrics["disks"][1]["free_gb"], 150.0)

    def test_duplicate_root_mount_deduplicated(self) -> None:
        raw = "\n".join(
            [
                "===DISK===",
                "Filesystem     1-blocks      Used Available Capacity Mounted on",
                "/dev/sda1   107374182400 53687091200 53687091200      50% /",
                "Filesystem     1-blocks      Used Available Capacity Mounted on",
                "/dev/sda1   107374182400 53687091200 53687091200      50% /root/autodl-tmp",
                "===END===",
            ]
        )
        metrics = ssh_monitor.parse_host_metrics(raw)
        self.assertEqual(len(metrics["disks"]), 1)

    def test_free_b_fallback_memory(self) -> None:
        raw = "\n".join(
            [
                "===MEM===",
                "               total        used        free      shared  buff/cache   available",
                "Mem:     17179869184  4294967296  8589934592   134217728  4294967296 12884901888",
                "===END===",
            ]
        )
        metrics = ssh_monitor.parse_host_metrics(raw)
        self.assertEqual(metrics["memory_total_mb"], 16384)
        self.assertEqual(metrics["memory_used_mb"], 4096)
        self.assertEqual(metrics["memory_percent"], 25.0)

    def test_zero_cpu_delta_returns_zero(self) -> None:
        raw = "===STAT1===\ncpu 100 0 50 850 0 0 0 0\n===STAT2===\ncpu 100 0 50 850 0 0 0 0\n"
        metrics = ssh_monitor.parse_host_metrics(raw)
        self.assertEqual(metrics["cpu_percent"], 0.0)

    def test_empty_returns_none_fields(self) -> None:
        metrics = ssh_monitor.parse_host_metrics("")
        self.assertIsNone(metrics["cpu_percent"])
        self.assertIsNone(metrics["memory_total_mb"])
        self.assertEqual(metrics["disks"], [])

    def test_parse_host_metrics_memfree_and_free_b_without_available(self) -> None:
        mem_raw = "===MEM===\nMemTotal: 8192000 kB\nMemFree: 1024000 kB\nBuffers: 512000 kB\nCached: 1536000 kB\n===END===\n"
        m1 = ssh_monitor.parse_host_metrics(mem_raw)
        self.assertEqual((m1["memory_total_mb"], m1["memory_used_mb"], m1["memory_percent"]), (8000, 5000, 62.5))

        free_raw = "===MEM===\nMem: 8589934592 2147483648 4294967296 0 2147483648\n===END===\n"
        m2 = ssh_monitor.parse_host_metrics(free_raw)
        self.assertEqual((m2["memory_total_mb"], m2["memory_used_mb"], m2["memory_percent"]), (8192, 2048, 25.0))


class TestClassifyGpuStatus(unittest.TestCase):
    def test_idle_light_busy_hot(self) -> None:
        self.assertEqual(
            ssh_monitor.classify_gpu_status({"memory_percent": 5.0, "utilization_gpu": 0, "temperature_gpu": 38}, {}),
            ("idle", "💤 空闲可抢"),
        )
        # Boundary: 10% is not < 10%, so light
        self.assertEqual(
            ssh_monitor.classify_gpu_status({"memory_percent": 10.0, "utilization_gpu": 0, "temperature_gpu": 45}, {}),
            ("light", "⚡ 轻度使用"),
        )
        self.assertEqual(
            ssh_monitor.classify_gpu_status({"memory_percent": 80.0, "utilization_gpu": 20, "temperature_gpu": 60}, {}),
            ("busy", "🔥 火力全开"),
        )
        # High temp overrides idle/busy
        self.assertEqual(
            ssh_monitor.classify_gpu_status({"memory_percent": 1.0, "utilization_gpu": 0, "temperature_gpu": 80}, {}),
            ("hot", "🌡️ 温度偏高"),
        )

    def test_custom_thresholds_and_none_fields(self) -> None:
        custom = {"idle_vram_percent": 20, "idle_util_percent": 25, "high_temp_c": 90, "busy_threshold_percent": 70}
        self.assertEqual(
            ssh_monitor.classify_gpu_status({"memory_percent": 15.0, "utilization_gpu": 20, "temperature_gpu": 82}, custom),
            ("idle", "💤 空闲可抢"),
        )
        self.assertEqual(
            ssh_monitor.classify_gpu_status({"memory_percent": None, "utilization_gpu": None, "temperature_gpu": None}, custom),
            ("light", "⚡ 轻度使用"),
        )


class TestMonitorServiceMockSSH(unittest.TestCase):
    _paramiko_patchers: list[Any] = []

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls._paramiko_patchers = []
        if not HAS_REAL_PARAMIKO and paramiko_stub is not None and ssh_exc_stub is not None:
            p1 = patch.object(ssh_monitor, "paramiko", paramiko_stub)
            p2 = patch.dict(
                sys.modules,
                {"paramiko": paramiko_stub, "paramiko.ssh_exception": ssh_exc_stub},
            )
            p1.start()
            try:
                p2.start()
            except Exception:
                p1.stop()
                raise
            cls._paramiko_patchers.extend([p1, p2])

    @classmethod
    def tearDownClass(cls) -> None:
        for p in reversed(cls._paramiko_patchers):
            p.stop()
        cls._paramiko_patchers = []
        super().tearDownClass()

    def _password_server(self, srv_id: str = "s1", host: str = "10.0.0.1") -> dict[str, Any]:
        return {
            "id": srv_id,
            "name": f"Node-{srv_id}",
            "group": "测试分组",
            "host": host,
            "port": 38123,
            "username": "root",
            "auth_type": "password",
            "password": "pw123",
            "key_path": "",
            "key_passphrase": "",
        }

    def test_password_auth_and_pool_reuse(self) -> None:
        clients: list[MagicMock] = []

        def make_client() -> MagicMock:
            c = MagicMock()
            t = MagicMock()
            t.is_active.return_value = True
            c.get_transport.return_value = t
            c.exec_command.side_effect = lambda *_a, **_kw: _make_exec_result(SAMPLE_PROBE_OUTPUT)
            clients.append(c)
            return c

        svc = ssh_monitor.MonitorService()
        with patch.object(paramiko, "SSHClient", side_effect=make_client):
            res1 = svc.poll_server(self._password_server(), {})
            res2 = svc.poll_server(self._password_server(), {})

        self.assertEqual(len(clients), 1)
        clients[0].connect.assert_called_once()
        kwargs = clients[0].connect.call_args.kwargs
        self.assertEqual(kwargs["password"], "pw123")
        self.assertFalse(kwargs["look_for_keys"])
        self.assertFalse(kwargs["allow_agent"])
        self.assertTrue(res1["online"])
        self.assertTrue(res2["online"])
        self.assertEqual(res1["idle_gpus"], 1)
        self.assertEqual(res1["total_gpus"], 2)
        self.assertEqual(res1["gpus"][1]["status"], "hot")
        self.assertEqual(len(res1["gpus"][1]["processes"]), 2)
        svc.close_all()

    def test_key_auth_expansion_and_missing_file(self) -> None:
        svc = ssh_monitor.MonitorService()
        missing_srv = {
            "id": "key-missing",
            "name": "MissingKey",
            "group": "Lab",
            "host": "10.0.0.2",
            "port": 22,
            "username": "alice",
            "auth_type": "key",
            "password": "",
            "key_path": "~/nonexistent_gpu_viewer_key_12345",
            "key_passphrase": "",
        }
        res = svc.poll_server(missing_srv, {})
        self.assertFalse(res["online"])
        self.assertIn("私钥文件不存在", res["error"])

    @unittest.skipUnless(HAS_REAL_PARAMIKO, "Requires real paramiko 5.1.0 to generate encrypted RSA key")
    def test_real_paramiko_key_load_and_passphrase(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            key_path = Path(tmpdir) / "id_test_rsa"
            key = paramiko.RSAKey.generate(2048)
            key.write_private_key_file(str(key_path), password="secret-passphrase")

            with self.assertRaises(paramiko.PasswordRequiredException):
                ssh_monitor._load_private_key(str(key_path), None)

            loaded = ssh_monitor._load_private_key(str(key_path), "secret-passphrase")
            self.assertIsNotNone(loaded)

            mock_client = MagicMock()
            mock_transport = MagicMock()
            mock_transport.is_active.return_value = True
            mock_client.get_transport.return_value = mock_transport
            mock_client.exec_command.return_value = _make_exec_result(SAMPLE_PROBE_OUTPUT)

            svc = ssh_monitor.MonitorService()
            srv = {
                "id": "key-real",
                "name": "RealKey",
                "group": "Lab",
                "host": "10.0.0.3",
                "port": 22,
                "username": "alice",
                "auth_type": "key",
                "password": "",
                "key_path": str(key_path),
                "key_passphrase": "secret-passphrase",
            }
            with patch.object(paramiko, "SSHClient", return_value=mock_client):
                res = svc.poll_server(srv, {})
            self.assertTrue(res["online"])
            self.assertIn("pkey", mock_client.connect.call_args.kwargs)
            self.assertFalse(mock_client.connect.call_args.kwargs["look_for_keys"])
            self.assertFalse(mock_client.connect.call_args.kwargs["allow_agent"])
            svc.close_all()

    def test_missing_paramiko_runtime_error_when_unpatched(self) -> None:
        svc = ssh_monitor.MonitorService()
        with patch.object(ssh_monitor, "paramiko", None), patch.dict(sys.modules, {"paramiko": None}):
            res = svc.test_connection(self._password_server())
            self.assertFalse(res["online"])
            self.assertIn("paramiko", res["error"])

    def test_stale_transport_reconnects_once(self) -> None:
        c1 = MagicMock()
        t1 = MagicMock()
        t1.is_active.return_value = True
        c1.get_transport.return_value = t1
        c1.exec_command.side_effect = [
            _make_exec_result(SAMPLE_PROBE_OUTPUT),
            paramiko.SSHException("channel closed unexpectedly"),
        ]

        c2 = MagicMock()
        t2 = MagicMock()
        t2.is_active.return_value = True
        c2.get_transport.return_value = t2
        c2.exec_command.return_value = _make_exec_result(SAMPLE_PROBE_OUTPUT)

        svc = ssh_monitor.MonitorService()
        with patch.object(paramiko, "SSHClient", side_effect=[c1, c2]):
            r1 = svc.poll_server(self._password_server(), {})
            r2 = svc.poll_server(self._password_server(), {})

        self.assertTrue(r1["online"])
        self.assertTrue(r2["online"])
        c1.close.assert_called()
        c2.connect.assert_called_once()
        svc.close_all()

    def test_invalidate_and_close_all(self) -> None:
        c1 = MagicMock()
        t1 = MagicMock()
        t1.is_active.return_value = True
        c1.get_transport.return_value = t1
        c1.exec_command.return_value = _make_exec_result(SAMPLE_PROBE_OUTPUT)

        c2 = MagicMock()
        t2 = MagicMock()
        t2.is_active.return_value = True
        c2.get_transport.return_value = t2
        c2.exec_command.return_value = _make_exec_result(SAMPLE_PROBE_OUTPUT)

        svc = ssh_monitor.MonitorService()
        with patch.object(paramiko, "SSHClient", side_effect=[c1, c2]):
            svc.poll_server(self._password_server("s1"), {})
            svc.invalidate_server("s1")
            c1.close.assert_called()
            svc.poll_server(self._password_server("s1"), {})
            svc.close_all()
            c2.close.assert_called()

    def test_poll_all_concurrent_fault_isolation_and_mood(self) -> None:
        def make_client() -> MagicMock:
            c = MagicMock()

            def _connect(**kwargs: Any) -> None:
                host = kwargs["hostname"]
                if host == "timeout.host":
                    raise socket.timeout("timed out")
                if host == "authfail.host":
                    raise paramiko.AuthenticationException("bad creds")

            c.connect.side_effect = _connect
            t = MagicMock()
            t.is_active.return_value = True
            c.get_transport.return_value = t
            c.exec_command.return_value = _make_exec_result(SAMPLE_PROBE_OUTPUT)
            return c

        servers = [
            self._password_server("ok", "ok.host"),
            self._password_server("to", "timeout.host"),
            self._password_server("af", "authfail.host"),
        ]
        svc = ssh_monitor.MonitorService()
        with patch.object(paramiko, "SSHClient", side_effect=make_client):
            report = svc.poll_all(servers, {})

        self.assertEqual([s["id"] for s in report["servers"]], ["ok", "to", "af"])
        self.assertTrue(report["servers"][0]["online"])
        self.assertFalse(report["servers"][1]["online"])
        self.assertIn("超时", report["servers"][1]["error"])
        self.assertFalse(report["servers"][2]["online"])
        self.assertIn("认证失败", report["servers"][2]["error"])
        self.assertEqual(report["summary"]["total_servers"], 3)
        self.assertEqual(report["summary"]["online_servers"], 1)
        self.assertEqual(report["summary"]["offline_servers"], 2)
        self.assertEqual(report["summary"]["idle_gpus"], 1)
        self.assertEqual(report["summary"]["busy_gpus"], 1)
        self.assertEqual(report["summary"]["high_temp_gpus"], 1)
        self.assertEqual(report["summary"]["cluster_mood"], "high_temp")
        svc.close_all()

    def test_nvidia_smi_failure_keeps_host_online(self) -> None:
        out = "\n".join(
            [
                "===GPU===",
                "bash: nvidia-smi: command not found",
                "===GPU_RC:127===",
                "===PROC===",
                "===PS===",
                "===STAT1===",
                "cpu 100 0 0 900 0 0 0 0",
                "===STAT2===",
                "cpu 110 0 0 990 0 0 0 0",
                "===MEM===",
                "MemTotal: 1024000 kB",
                "MemAvailable: 512000 kB",
                "===DISK===",
                "===END===",
            ]
        )
        c = MagicMock()
        t = MagicMock()
        t.is_active.return_value = True
        c.get_transport.return_value = t
        c.exec_command.return_value = _make_exec_result(out)

        svc = ssh_monitor.MonitorService()
        with patch.object(paramiko, "SSHClient", return_value=c):
            res = svc.poll_server(self._password_server(), {})
        self.assertTrue(res["online"])
        self.assertEqual(res["gpus"], [])
        self.assertIn("nvidia-smi", res["error"])
        self.assertIsNotNone(res["host_metrics"])
        self.assertEqual(res["host_metrics"]["memory_total_mb"], 1000)
        svc.close_all()

    def test_test_connection_does_not_pollute_pool(self) -> None:
        c_ok = MagicMock()
        c_ok.exec_command.return_value = _make_exec_result("0\n1\n")
        c_fail = MagicMock()
        c_fail.connect.side_effect = paramiko.AuthenticationException("bad")

        svc = ssh_monitor.MonitorService()
        with patch.object(paramiko, "SSHClient", side_effect=[c_ok, c_fail]):
            ok_res = svc.test_connection(self._password_server())
            fail_res = svc.test_connection(self._password_server())

        self.assertTrue(ok_res["online"])
        self.assertEqual(ok_res["gpu_count"], 2)
        self.assertIsNone(ok_res["error"])
        self.assertFalse(fail_res["online"])
        self.assertEqual(fail_res["gpu_count"], 0)
        self.assertEqual(len(svc._clients), 0)
        c_ok.close.assert_called_once()

    def test_concurrent_invalidate_during_connect_does_not_leak_client(self) -> None:
        svc = ssh_monitor.MonitorService()
        c1 = MagicMock()

        def _connect_and_invalidate(**_kwargs: Any) -> None:
            svc.invalidate_server("s1")

        c1.connect.side_effect = _connect_and_invalidate

        with patch.object(paramiko, "SSHClient", return_value=c1):
            res = svc.poll_server(self._password_server("s1"), {})

        self.assertFalse(res["online"])
        self.assertNotIn("s1", svc._clients)
        c1.close.assert_called()
        svc.close_all()

    def test_retry_probe_failure_evicts_replacement_client(self) -> None:
        c1 = MagicMock()
        t1 = MagicMock()
        t1.is_active.return_value = True
        c1.get_transport.return_value = t1
        c1.exec_command.side_effect = [
            _make_exec_result(SAMPLE_PROBE_OUTPUT),
            paramiko.SSHException("stale channel"),
        ]

        c2 = MagicMock()
        t2 = MagicMock()
        t2.is_active.return_value = True
        c2.get_transport.return_value = t2
        c2.exec_command.side_effect = paramiko.SSHException("retry probe failed")

        svc = ssh_monitor.MonitorService()
        with patch.object(paramiko, "SSHClient", side_effect=[c1, c2]):
            r1 = svc.poll_server(self._password_server("s1"), {})
            r2 = svc.poll_server(self._password_server("s1"), {})

        self.assertTrue(r1["online"])
        self.assertFalse(r2["online"])
        self.assertNotIn("s1", svc._clients)
        c2.close.assert_called()
        svc.close_all()

    def test_retry_after_mid_probe_invalidate_skips_reconnect_and_leaves_pool_empty(self) -> None:
        svc = ssh_monitor.MonitorService()
        c1 = MagicMock()
        t1 = MagicMock()
        t1.is_active.return_value = True
        c1.get_transport.return_value = t1

        probe_calls = 0

        def _exec_side_effect(*_args: Any, **_kwargs: Any) -> Any:
            nonlocal probe_calls
            probe_calls += 1
            if probe_calls == 1:
                return _make_exec_result(SAMPLE_PROBE_OUTPUT)
            svc.invalidate_server("s1")
            raise paramiko.SSHException("channel closed during invalidate")

        c1.exec_command.side_effect = _exec_side_effect

        build_calls: list[str] = []
        orig_build_client = svc._build_client

        def _spy_build(server: dict[str, Any]) -> Any:
            build_calls.append(str(server.get("id", "")))
            return orig_build_client(server)

        with patch.object(paramiko, "SSHClient", return_value=c1) as ctor_mock, patch.object(
            svc, "_build_client", side_effect=_spy_build
        ):
            r1 = svc.poll_server(self._password_server("s1"), {})
            r2 = svc.poll_server(self._password_server("s1"), {})

        self.assertTrue(r1["online"])
        self.assertFalse(r2["online"])
        self.assertEqual(svc._clients, {})
        self.assertEqual(build_calls, ["s1"])
        self.assertEqual(ctor_mock.call_count, 1)
        c1.close.assert_called()
        svc.close_all()

    def test_non_reused_exec_failure_evicts_and_empty_gpu_rc_fallback(self) -> None:
        svc = ssh_monitor.MonitorService()
        c_fail = MagicMock()
        c_fail.exec_command.side_effect = paramiko.SSHException("immediate fail")
        with patch.object(paramiko, "SSHClient", return_value=c_fail):
            res = svc.poll_server({"id": "s1", "host": "h", "port": 22, "username": "u"}, {})
        self.assertFalse(res["online"])
        self.assertEqual(c_fail.connect.call_count, 1)
        self.assertNotIn("s1", svc._clients)

        c_rc = MagicMock()
        t_rc = MagicMock()
        t_rc.is_active.return_value = True
        c_rc.get_transport.return_value = t_rc
        c_rc.exec_command.return_value = _make_exec_result("===GPU===\n===GPU_RC:2===\n===END===\n", "")
        with patch.object(paramiko, "SSHClient", return_value=c_rc):
            res2 = svc.poll_server({"id": "s2", "host": "h", "port": 22, "username": "u"}, {})
        self.assertTrue(res2["online"])
        self.assertEqual(res2["error"], "nvidia-smi 执行失败 (exit 2)")
        svc.close_all()


class FakeMonitorService:
    def __init__(self) -> None:
        self.invalidated_ids: list[str] = []
        self.test_calls: list[dict[str, Any]] = []
        self.poll_calls: list[tuple[list[dict[str, Any]], dict[str, Any]]] = []
        self.test_result: dict[str, Any] = {
            "online": True,
            "latency_ms": 42,
            "error": None,
            "gpu_count": 2,
        }
        self.poll_responder: Any = None
        self.closed = False

    def invalidate_server(self, server_id: str) -> None:
        self.invalidated_ids.append(server_id)

    def test_connection(self, server: dict[str, Any]) -> dict[str, Any]:
        self.test_calls.append(dict(server))
        return dict(self.test_result)

    def poll_all(self, servers: list[dict[str, Any]], settings: dict[str, Any]) -> dict[str, Any]:
        self.poll_calls.append((list(servers), dict(settings)))
        if self.poll_responder is not None:
            return self.poll_responder(servers, settings)
        return {"servers": []}

    def close_all(self) -> None:
        self.closed = True


class TestAppHTTPIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmpdir.name)
        self.config_path = self.tmp_path / "servers.json"
        self.web_dir = self.tmp_path / "web"
        self.fake_monitor = FakeMonitorService()
        self.server = app.create_server(
            host="127.0.0.1",
            port=0,
            config_path=self.config_path,
            monitor_service=self.fake_monitor,  # type: ignore[arg-type]
            root_dir=PROJECT_ROOT,
            web_dir=self.web_dir,
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.tmpdir.cleanup()

    def request_raw(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        url = f"http://127.0.0.1:{self.port}{path}"
        req = Request(url, data=body, method=method)
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urlopen(req, timeout=5) as resp:
                return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
        except HTTPError as err:
            try:
                return err.code, {k.lower(): v for k, v in err.headers.items()}, err.read()
            finally:
                err.close()

    def request_json(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        body = None
        headers: dict[str, str] = {}
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        status, resp_headers, raw = self.request_raw(method, path, body=body, headers=headers)
        self.assertIn("application/json", resp_headers.get("content-type", ""))
        return status, json.loads(raw.decode("utf-8"))

    def test_health_and_auto_init_servers_json(self) -> None:
        self.assertTrue(self.config_path.exists())
        disk_data = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(disk_data["servers"], [])
        self.assertEqual(disk_data["settings"], app.DEFAULT_SETTINGS)

        status, data = self.request_json("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(data, {"ok": True, "status": "healthy", "version": "1.0.0", "server_count": 0})

    def test_config_store_empty_bom_and_corrupted_json_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "servers.json"

            # Empty file
            cfg.write_text("", encoding="utf-8")
            store1 = app.ConfigStore(cfg)
            self.assertEqual(store1.list_servers_public(), [])
            self.assertEqual(store1.get_settings(), app.DEFAULT_SETTINGS)

            # Corrupted JSON
            cfg.write_text("{broken json", encoding="utf-8")
            store2 = app.ConfigStore(cfg)
            self.assertEqual(store2.list_servers_public(), [])
            self.assertEqual(store2.get_settings(), app.DEFAULT_SETTINGS)

            # UTF-8 BOM with manual entry missing id
            bom_payload = {
                "settings": {"idle_vram_percent": 15},
                "servers": [{"name": "Manual", "host": "10.0.0.8", "port": 22, "username": "root", "password": "abc"}],
            }
            cfg.write_bytes(b"\xef\xbb\xbf" + json.dumps(bom_payload).encode("utf-8"))
            store3 = app.ConfigStore(cfg)
            srvs = store3.list_servers_public()
            self.assertEqual(len(srvs), 1)
            self.assertTrue(srvs[0]["id"])
            self.assertTrue(srvs[0]["has_password"])
            self.assertEqual(store3.get_settings()["idle_vram_percent"], 15)

    def test_server_crud_plaintext_password_and_pool_invalidation(self) -> None:
        status, created = self.request_json(
            "POST",
            "/api/servers",
            {
                "name": "AutoDL 4090",
                "group": "☁️ AutoDL",
                "host": "connect.bjb1.seetacloud.com",
                "port": 38123,
                "username": "root",
                "auth_type": "password",
                "password": "plain_secret_123",
            },
        )
        self.assertEqual(status, 201)
        self.assertTrue(created["ok"])
        srv = created["server"]
        srv_id = srv["id"]
        self.assertTrue(srv["has_password"])
        self.assertNotIn("password", srv)
        self.assertNotIn("key_passphrase", srv)
        self.assertEqual(srv["ssh_command"], "ssh -p 38123 root@connect.bjb1.seetacloud.com")

        # Verify plaintext password persisted on disk
        disk_data = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(disk_data["servers"][0]["password"], "plain_secret_123")

        # GET /api/servers
        status, listed = self.request_json("GET", "/api/servers")
        self.assertEqual(status, 200)
        self.assertEqual(len(listed["servers"]), 1)

        # PUT omitting password preserves existing plaintext password & invalidates pool
        status, updated = self.request_json("PUT", f"/api/servers/{srv_id}", {"name": "AutoDL 4090 Renamed"})
        self.assertEqual(status, 200)
        self.assertEqual(updated["server"]["name"], "AutoDL 4090 Renamed")
        disk_data = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(disk_data["servers"][0]["password"], "plain_secret_123")
        self.assertEqual(self.fake_monitor.invalidated_ids, [srv_id])

        # PUT with null or empty password still preserves existing password
        self.request_json("PUT", f"/api/servers/{srv_id}", {"password": None})
        self.request_json("PUT", f"/api/servers/{srv_id}", {"password": ""})
        disk_data = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(disk_data["servers"][0]["password"], "plain_secret_123")

        # PUT with non-empty password replaces plaintext password
        self.request_json("PUT", f"/api/servers/{srv_id}", {"password": "new_secret_456"})
        disk_data = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(disk_data["servers"][0]["password"], "new_secret_456")

        # DELETE removes server and invalidates pool
        status, deleted = self.request_json("DELETE", f"/api/servers/{srv_id}")
        self.assertEqual(status, 200)
        self.assertEqual(deleted, {"ok": True, "deleted_id": srv_id})
        disk_data = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(disk_data["servers"], [])
        self.assertEqual(self.fake_monitor.invalidated_ids[-1], srv_id)

        # Unknown ID -> 404
        s_put, d_put = self.request_json("PUT", "/api/servers/missing_id", {"name": "X"})
        self.assertEqual(s_put, 404)
        self.assertEqual(d_put["error"]["code"], "NOT_FOUND")
        s_del, d_del = self.request_json("DELETE", "/api/servers/missing_id")
        self.assertEqual(s_del, 404)
        self.assertEqual(d_del["error"]["code"], "NOT_FOUND")

    def test_server_validation_rejects_invalid_inputs(self) -> None:
        invalid_payloads = [
            {"name": "A", "host": "h", "port": 0, "username": "u"},
            {"name": "A", "host": "h", "port": 65536, "username": "u"},
            {"name": "A", "host": "h", "port": "22", "username": "u"},
            {"name": "A", "host": "h", "port": True, "username": "u"},
            {"name": "A", "host": "h", "port": 22, "username": "u", "auth_type": "kerberos"},
            {"name": "A", "host": "h", "port": 22, "username": "u", "auth_type": "key", "key_path": ""},
            {"name": "", "host": "h", "port": 22, "username": "u"},
            {"name": "A", "host": "bad host", "port": 22, "username": "u"},
            {"name": "A", "host": "h", "port": 22, "username": ""},
        ]
        for payload in invalid_payloads:
            with self.subTest(payload=payload):
                status, err = self.request_json("POST", "/api/servers", payload)
                self.assertEqual(status, 400)
                self.assertFalse(err["ok"])
                self.assertEqual(err["error"]["code"], "VALIDATION_ERROR")

        # Malformed JSON body
        status, _, raw = self.request_raw(
            "POST",
            "/api/servers",
            body=b"{not json",
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw.decode("utf-8"))["error"]["code"], "INVALID_JSON")

    def test_parse_ssh_endpoint(self) -> None:
        status, res = self.request_json(
            "POST",
            "/api/parse-ssh",
            {"command": "ssh -p 38123 root@connect.bjb1.seetacloud.com"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            res["parsed"],
            {
                "host": "connect.bjb1.seetacloud.com",
                "port": 38123,
                "username": "root",
                "ssh_command": "ssh -p 38123 root@connect.bjb1.seetacloud.com",
            },
        )

        status, err = self.request_json("POST", "/api/parse-ssh", {"command": "ssh -p bad root@host"})
        self.assertEqual(status, 400)
        self.assertEqual(err["error"]["code"], "INVALID_SSH_COMMAND")

    def test_server_test_connection_endpoint(self) -> None:
        # Inline test
        status, res = self.request_json(
            "POST",
            "/api/servers/test",
            {"host": "10.0.0.1", "port": 22, "username": "root", "auth_type": "password", "password": "pw"},
        )
        self.assertEqual(status, 200)
        self.assertTrue(res["result"]["online"])
        self.assertEqual(res["result"]["gpu_count"], 2)

        # Saved server test (keeping stored password when omitted/empty)
        _, created = self.request_json(
            "POST",
            "/api/servers",
            {"name": "S1", "host": "10.0.0.9", "port": 22, "username": "root", "password": "saved_pw"},
        )
        srv_id = created["server"]["id"]
        self.fake_monitor.test_result = {"online": False, "latency_ms": None, "error": "timeout", "gpu_count": 0}
        status, res2 = self.request_json("POST", "/api/servers/test", {"id": srv_id, "password": ""})
        self.assertEqual(status, 200)
        self.assertFalse(res2["result"]["online"])
        self.assertEqual(self.fake_monitor.test_calls[-1]["password"], "saved_pw")

        # Unknown id -> 404
        status, err = self.request_json("POST", "/api/servers/test", {"id": "nonexistent"})
        self.assertEqual(status, 404)
        self.assertEqual(err["error"]["code"], "NOT_FOUND")

    def test_settings_get_put_and_validation(self) -> None:
        status, res = self.request_json("GET", "/api/settings")
        self.assertEqual(status, 200)
        self.assertEqual(res["settings"], app.DEFAULT_SETTINGS)

        status, updated = self.request_json(
            "PUT",
            "/api/settings",
            {"idle_vram_percent": 15, "notify_on_idle": True, "refresh_interval_sec": 30},
        )
        self.assertEqual(status, 200)
        self.assertEqual(updated["settings"]["idle_vram_percent"], 15)
        self.assertTrue(updated["settings"]["notify_on_idle"])
        self.assertEqual(updated["settings"]["refresh_interval_sec"], 30)

        bad_settings = [
            {"idle_vram_percent": -1},
            {"idle_vram_percent": 101},
            {"idle_vram_percent": True},
            {"idle_util_percent": 150},
            {"busy_threshold_percent": -5},
            {"high_temp_c": 200},
            {"refresh_interval_sec": -1},
            {"refresh_interval_sec": 3601},
            {"refresh_interval_sec": 10.5},
            {"notify_on_idle": "yes"},
            {"sound_on_idle": 1},
        ]
        for bad in bad_settings:
            with self.subTest(bad=bad):
                status, err = self.request_json("PUT", "/api/settings", bad)
                self.assertEqual(status, 400)
                self.assertEqual(err["error"]["code"], "VALIDATION_ERROR")

        # Verify valid settings were not corrupted
        _, after = self.request_json("GET", "/api/settings")
        self.assertEqual(after["settings"]["idle_vram_percent"], 15)

    def test_status_endpoint_and_cluster_mood_states(self) -> None:
        # 0 servers -> all_offline
        status, res0 = self.request_json("GET", "/api/status")
        self.assertEqual(status, 200)
        self.assertEqual(res0["summary"]["cluster_mood"], "all_offline")

        _, s1 = self.request_json("POST", "/api/servers", {"name": "N1", "host": "10.0.0.1", "port": 22, "username": "root"})
        id1 = s1["server"]["id"]

        # All offline
        self.fake_monitor.poll_responder = lambda srvs, _st: {
            "servers": [{"id": srvs[0]["id"], "host": "10.0.0.1", "port": 22, "username": "root", "online": False, "gpus": []}]
        }
        _, res1 = self.request_json("GET", "/api/status")
        self.assertEqual(res1["summary"]["cluster_mood"], "all_offline")

        # Idle available
        self.fake_monitor.poll_responder = lambda srvs, _st: {
            "servers": [
                {
                    "id": srvs[0]["id"],
                    "host": "10.0.0.1",
                    "port": 22,
                    "username": "root",
                    "online": True,
                    "gpus": [
                        {"index": 0, "status": "idle"},
                        {"index": 1, "status": "light"},
                    ],
                }
            ]
        }
        _, res2 = self.request_json("GET", "/api/status")
        self.assertEqual(res2["summary"]["cluster_mood"], "idle_available")
        self.assertEqual(res2["summary"]["idle_gpus"], 1)
        self.assertEqual(res2["summary"]["busy_gpus"], 1)

        # Training (online, no idle, no high_temp)
        self.fake_monitor.poll_responder = lambda srvs, _st: {
            "servers": [
                {
                    "id": srvs[0]["id"],
                    "host": "10.0.0.1",
                    "port": 22,
                    "username": "root",
                    "online": True,
                    "gpus": [
                        {"index": 0, "status": "busy"},
                        {"index": 1, "status": "light"},
                    ],
                }
            ]
        }
        _, res3 = self.request_json("GET", "/api/status")
        self.assertEqual(res3["summary"]["cluster_mood"], "training")
        self.assertEqual(res3["summary"]["idle_gpus"], 0)
        self.assertEqual(res3["summary"]["busy_gpus"], 2)

        # High temp overrides idle_available
        self.fake_monitor.poll_responder = lambda srvs, _st: {
            "servers": [
                {
                    "id": srvs[0]["id"],
                    "host": "10.0.0.1",
                    "port": 22,
                    "username": "root",
                    "online": True,
                    "gpus": [
                        {"index": 0, "status": "idle"},
                        {"index": 1, "status": "hot"},
                    ],
                }
            ]
        }
        _, res4 = self.request_json("GET", f"/api/status?server_id={id1}")
        self.assertEqual(res4["summary"]["cluster_mood"], "high_temp")
        self.assertEqual(res4["summary"]["high_temp_gpus"], 1)

        # Unknown ?server_id -> 404
        s_miss, d_miss = self.request_json("GET", "/api/status?server_id=does_not_exist")
        self.assertEqual(s_miss, 404)
        self.assertEqual(d_miss["error"]["code"], "NOT_FOUND")

    def test_static_serving_and_missing_web_dir(self) -> None:
        # Missing web_dir returns clean JSON 404, never 500
        for p in ("/", "/style.css", "/fonts/six-caps-latin.woff2"):
            status, headers, raw = self.request_raw("GET", p)
            self.assertEqual(status, 404)
            self.assertIn("application/json", headers.get("content-type", ""))
            self.assertFalse(json.loads(raw.decode("utf-8"))["ok"])

        # Populate temp web_dir
        (self.web_dir / "fonts").mkdir(parents=True, exist_ok=True)
        (self.web_dir / "index.html").write_text("<html><body>GPU Viewer</body></html>", encoding="utf-8")
        (self.web_dir / "style.css").write_text("body { background: #FAF7F2; }", encoding="utf-8")
        (self.web_dir / "app.js").write_text("console.log('ok');", encoding="utf-8")
        (self.web_dir / "fonts" / "six-caps-latin.woff2").write_bytes(b"wOF2_TEST_FONT_BYTES")

        checks = [
            ("/", "text/html", b"GPU Viewer"),
            ("/style.css", "text/css", b"#FAF7F2"),
            ("/web/style.css", "text/css", b"#FAF7F2"),
            ("/app.js", "application/javascript", b"console.log"),
            ("/web/app.js", "application/javascript", b"console.log"),
            ("/fonts/six-caps-latin.woff2", "font/woff2", b"wOF2_TEST_FONT_BYTES"),
            ("/web/fonts/six-caps-latin.woff2", "font/woff2", b"wOF2_TEST_FONT_BYTES"),
        ]
        for path, mime_prefix, expected_sub in checks:
            with self.subTest(path=path):
                status, headers, raw = self.request_raw("GET", path)
                self.assertEqual(status, 200)
                self.assertIn(mime_prefix, headers.get("content-type", ""))
                self.assertIn(expected_sub, raw)

        # /%E5%A4%B4%E5%83%8F.jpg -> exact bytes of 头像.jpg
        avatar_bytes = (PROJECT_ROOT / "头像.jpg").read_bytes()
        status, headers, raw = self.request_raw("GET", "/%E5%A4%B4%E5%83%8F.jpg")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("content-type"), "image/jpeg")
        self.assertEqual(raw, avatar_bytes)

    def test_path_traversal_and_sensitive_file_blocking(self) -> None:
        blocked_403 = [
            "/../servers.json",
            "/fonts/../../servers.json",
            "/web/%2e%2e/app.py",
            "/fonts/..%5c..%5capp.py",
            "/servers.json",
            "/servers.example.json",
            "/app.py",
            "/ssh_monitor.py",
            "/requirements.txt",
            "/.gitignore",
            "/.git/config",
            "/%E5%90%AF%E5%8A%A8_Windows.bat",
            "/%E5%90%AF%E5%8A%A8_macOS.command",
        ]
        for p in blocked_403:
            with self.subTest(path=p):
                status, headers, raw = self.request_raw("GET", p)
                self.assertEqual(status, 403)
                self.assertIn("application/json", headers.get("content-type", ""))
                self.assertFalse(json.loads(raw.decode("utf-8"))["ok"])

        status, _, raw = self.request_raw("GET", "/fonts/bad%00.woff2")
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw.decode("utf-8"))["error"]["code"], "INVALID_PATH")

    def test_method_not_allowed_and_unknown_api(self) -> None:
        status, err = self.request_json("POST", "/api/health", {})
        self.assertEqual(status, 405)
        self.assertEqual(err["error"]["code"], "METHOD_NOT_ALLOWED")

        status, _, raw = self.request_raw("POST", "/style.css", body=b"x")
        self.assertEqual(status, 405)
        self.assertEqual(json.loads(raw.decode("utf-8"))["error"]["code"], "METHOD_NOT_ALLOWED")

        status, err2 = self.request_json("GET", "/api/unknown")
        self.assertEqual(status, 404)
        self.assertEqual(err2["error"]["code"], "NOT_FOUND")

    def test_oversized_and_malformed_body_closes_keepalive_connection(self) -> None:
        # Oversized Content-Length must set Connection: close and close socket cleanly
        raw_req = (
            f"POST /api/parse-ssh HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.port}\r\n"
            f"Connection: keep-alive\r\n"
            f"Content-Type: application/json\r\n"
            f"Content-Length: {app.MAX_BODY_BYTES + 100}\r\n"
            f"\r\n"
        ).encode("ascii")
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            sock.sendall(raw_req)
            chunks: list[bytes] = []
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                chunks.append(chunk)
        resp_text = b"".join(chunks).decode("utf-8", errors="replace")
        header_block, _, body_text = resp_text.partition("\r\n\r\n")
        self.assertIn("400 Bad Request", header_block)
        self.assertIn("connection: close", header_block.lower())
        self.assertEqual(json.loads(body_text)["error"]["code"], "VALIDATION_ERROR")

        # Malformed Content-Length must also set Connection: close
        bad_len_req = (
            f"POST /api/parse-ssh HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.port}\r\n"
            f"Connection: keep-alive\r\n"
            f"Content-Length: not-a-number\r\n"
            f"\r\n"
        ).encode("ascii")
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            sock.sendall(bad_len_req)
            chunks = []
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                chunks.append(chunk)
        resp_text2 = b"".join(chunks).decode("utf-8", errors="replace")
        header_block2, _, body_text2 = resp_text2.partition("\r\n\r\n")
        self.assertIn("400 Bad Request", header_block2)
        self.assertIn("connection: close", header_block2.lower())
        self.assertEqual(json.loads(body_text2)["error"]["code"], "INVALID_JSON")

    def test_pre_body_rejections_close_keepalive_connection(self) -> None:
        body = b'{"bad_req_body": 1}'
        self.assertEqual(len(body), 19)

        cases = [
            ("POST", "/api/health", "405 Method Not Allowed", "METHOD_NOT_ALLOWED"),
            ("POST", "/style.css", "405 Method Not Allowed", "METHOD_NOT_ALLOWED"),
            ("POST", "/api/unknown", "404 Not Found", "NOT_FOUND"),
            ("POST", "/..%2fservers.json", "403 Forbidden", "FORBIDDEN"),
        ]
        for method, path, expected_status_line, expected_code in cases:
            with self.subTest(method=method, path=path):
                raw_req = (
                    f"{method} {path} HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{self.port}\r\n"
                    f"Connection: keep-alive\r\n"
                    f"Content-Type: application/json\r\n"
                    f"Content-Length: {len(body)}\r\n"
                    f"\r\n"
                ).encode("ascii") + body
                with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
                    sock.sendall(raw_req)
                    chunks: list[bytes] = []
                    while True:
                        chunk = sock.recv(4096)
                        if not chunk:
                            break
                        chunks.append(chunk)
                resp_text = b"".join(chunks).decode("utf-8", errors="replace")
                header_block, _, body_text = resp_text.partition("\r\n\r\n")
                self.assertIn(expected_status_line, header_block)
                self.assertIn("connection: close", header_block.lower())
                self.assertEqual(json.loads(body_text)["error"]["code"], expected_code)

        # Also verify _body_consumed resets on each keep-alive request:
        # 1) Valid POST /api/parse-ssh (consumes body, keeps connection alive)
        # 2) Subsequent POST /api/unknown with body on same socket (must NOT reuse stale _body_consumed=True)
        valid_body = json.dumps({"command": "ssh root@10.0.0.1"}).encode("utf-8")
        req1 = (
            f"POST /api/parse-ssh HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.port}\r\n"
            f"Connection: keep-alive\r\n"
            f"Content-Type: application/json\r\n"
            f"Content-Length: {len(valid_body)}\r\n"
            f"\r\n"
        ).encode("ascii") + valid_body
        req2 = (
            f"POST /api/unknown HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.port}\r\n"
            f"Connection: keep-alive\r\n"
            f"Content-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\n"
            f"\r\n"
        ).encode("ascii") + body
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            sock.sendall(req1)
            buf = b""
            while b"\r\n\r\n" not in buf:
                buf += sock.recv(4096)
            hdr1, _, rest = buf.partition(b"\r\n\r\n")
            cl1 = 0
            for line in hdr1.decode("ascii").split("\r\n")[1:]:
                if line.lower().startswith("content-length:"):
                    cl1 = int(line.split(":", 1)[1].strip())
            while len(rest) < cl1:
                rest += sock.recv(4096)
            self.assertIn(b"200 OK", hdr1)
            self.assertNotIn(b"connection: close", hdr1.lower())
            self.assertTrue(json.loads(rest[:cl1].decode("utf-8"))["ok"])

            sock.sendall(req2)
            chunks = []
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                chunks.append(chunk)
        resp2_text = b"".join(chunks).decode("utf-8", errors="replace")
        hdr2, _, body2 = resp2_text.partition("\r\n\r\n")
        self.assertIn("404 Not Found", hdr2)
        self.assertIn("connection: close", hdr2.lower())
        self.assertEqual(json.loads(body2)["error"]["code"], "NOT_FOUND")

    def test_head_emits_zero_body_bytes_and_keeps_keepalive_clean(self) -> None:
        head_req = (
            f"HEAD /api/health HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.port}\r\n"
            f"Connection: keep-alive\r\n"
            f"\r\n"
        ).encode("ascii")
        get_req = (
            f"GET /api/health HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.port}\r\n"
            f"Connection: close\r\n"
            f"\r\n"
        ).encode("ascii")

        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            sock.sendall(head_req)
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = sock.recv(4096)
                self.assertTrue(chunk, "Connection closed unexpectedly after HEAD")
                buf += chunk
            head_hdr_bytes, _, leftover = buf.partition(b"\r\n\r\n")
            head_hdr = head_hdr_bytes.decode("ascii")
            self.assertIn("405 Method Not Allowed", head_hdr)
            self.assertIn("content-length:", head_hdr.lower())
            self.assertNotIn("connection: close", head_hdr.lower())
            self.assertEqual(leftover, b"")

            sock.sendall(get_req)
            chunks: list[bytes] = []
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                chunks.append(chunk)
        get_resp = b"".join(chunks).decode("utf-8", errors="replace")
        get_hdr, _, get_body = get_resp.partition("\r\n\r\n")
        self.assertIn("200 OK", get_hdr)
        parsed = json.loads(get_body)
        self.assertTrue(parsed["ok"])
        self.assertEqual(parsed["status"], "healthy")

    def test_unsupported_http_methods_return_405_json_and_close_keepalive_on_body(self) -> None:
        status, headers, raw = self.request_raw("OPTIONS", "/api/servers")
        self.assertEqual(status, 405)
        self.assertIn("application/json", headers.get("content-type", ""))
        self.assertEqual(json.loads(raw.decode("utf-8"))["error"]["code"], "METHOD_NOT_ALLOWED")

        body = b'{"name": "patched"}'
        for method in ("PATCH", "MKCOL"):
            with self.subTest(method=method):
                raw_req = (
                    f"{method} /api/servers HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{self.port}\r\n"
                    f"Connection: keep-alive\r\n"
                    f"Content-Type: application/json\r\n"
                    f"Content-Length: {len(body)}\r\n"
                    f"\r\n"
                ).encode("ascii") + body
                with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
                    sock.sendall(raw_req)
                    chunks: list[bytes] = []
                    while True:
                        chunk = sock.recv(4096)
                        if not chunk:
                            break
                        chunks.append(chunk)
                resp_text = b"".join(chunks).decode("utf-8", errors="replace")
                hdr, _, resp_body = resp_text.partition("\r\n\r\n")
                self.assertIn("405 Method Not Allowed", hdr)
                self.assertIn("connection: close", hdr.lower())
                self.assertIn("application/json", hdr.lower())
                parsed = json.loads(resp_body)
                self.assertFalse(parsed["ok"])
                self.assertEqual(parsed["error"]["code"], "METHOD_NOT_ALLOWED")

    def test_duplicate_bind_same_port_raises_oserror(self) -> None:
        with self.assertRaises(OSError):
            dup = app.create_server(
                host="127.0.0.1",
                port=self.port,
                config_path=self.tmp_path / "dup_servers.json",
                monitor_service=self.fake_monitor,  # type: ignore[arg-type]
                root_dir=PROJECT_ROOT,
                web_dir=self.web_dir,
            )
            dup.server_close()

    def test_build_status_response_handles_none_port(self) -> None:
        resp = app.build_status_response(
            {"servers": [{"id": "s1", "host": "10.0.0.1", "port": None, "username": "root", "online": False}]},
            app.DEFAULT_SETTINGS,
        )
        self.assertEqual(resp["servers"][0]["port"], 22)
        self.assertEqual(resp["servers"][0]["ssh_command"], "ssh root@10.0.0.1")

    def test_paramiko_sys_modules_clean_outside_mock_ssh(self) -> None:
        if not HAS_REAL_PARAMIKO:
            self.assertNotIn("paramiko", sys.modules)
            self.assertNotIn("paramiko.ssh_exception", sys.modules)
            self.assertIsNone(ssh_monitor.paramiko)
            self.assertIsNone(importlib.util.find_spec("paramiko"))

    def test_config_store_malformed_list_partial_and_unreadable_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "servers.json"

            # List root [] recovers to empty servers + default settings
            cfg.write_text("[]", encoding="utf-8")
            store_list = app.ConfigStore(cfg)
            self.assertEqual(store_list.list_servers_public(), [])
            self.assertEqual(store_list.get_settings(), app.DEFAULT_SETTINGS)

            # Partial / malformed server entries & settings
            partial = {
                "settings": {
                    "idle_vram_percent": -5,
                    "idle_util_percent": True,
                    "high_temp_c": "hot",
                    "busy_threshold_percent": 95,
                    "refresh_interval_sec": 10.5,
                    "notify_on_idle": "yes",
                    "sound_on_idle": True,
                },
                "servers": [
                    123,
                    {"host": "10.0.0.1"},  # missing username -> dropped
                    {"username": "root"},  # missing host -> dropped
                    {
                        "name": "",
                        "host": "10.0.0.2",
                        "port": "bad",
                        "username": "alice",
                        "auth_type": "kerberos",
                    },
                    {
                        "name": "PortZero",
                        "host": "10.0.0.3",
                        "port": 0,
                        "username": "bob",
                    },
                    {
                        "name": "PortBool",
                        "host": "10.0.0.4",
                        "port": True,
                        "username": "carol",
                    },
                    {
                        "name": "PortHigh",
                        "host": "10.0.0.5",
                        "port": 70000,
                        "username": "dave",
                    },
                ],
            }
            cfg.write_text(json.dumps(partial), encoding="utf-8")
            store_partial = app.ConfigStore(cfg)
            st = store_partial.get_settings()
            self.assertEqual(st["idle_vram_percent"], app.DEFAULT_SETTINGS["idle_vram_percent"])
            self.assertEqual(st["idle_util_percent"], app.DEFAULT_SETTINGS["idle_util_percent"])
            self.assertEqual(st["high_temp_c"], app.DEFAULT_SETTINGS["high_temp_c"])
            self.assertEqual(st["busy_threshold_percent"], 95)
            self.assertEqual(st["refresh_interval_sec"], app.DEFAULT_SETTINGS["refresh_interval_sec"])
            self.assertFalse(st["notify_on_idle"])
            self.assertTrue(st["sound_on_idle"])

            srvs = store_partial.list_servers_public()
            self.assertEqual(len(srvs), 4)
            self.assertEqual(srvs[0]["name"], "10.0.0.2")
            self.assertEqual(srvs[0]["port"], 22)
            self.assertEqual(srvs[0]["auth_type"], "password")
            self.assertEqual([s["port"] for s in srvs], [22, 22, 22, 22])

            # OSError on unreadable config_path -> safe in-memory fallback
            unreadable_dir = Path(d) / "dir_as_cfg"
            unreadable_dir.mkdir()
            store_err = app.ConfigStore(unreadable_dir)
            self.assertEqual(store_err.list_servers_public(), [])
            self.assertEqual(store_err.get_settings(), app.DEFAULT_SETTINGS)

    def test_put_auth_switch_key_validation_and_port_null_semantics(self) -> None:
        # POST with port: null defaults to 22
        st_create, created = self.request_json(
            "POST",
            "/api/servers",
            {
                "name": "PortNullNode",
                "host": "10.0.0.10",
                "port": None,
                "username": "root",
                "auth_type": "password",
                "password": "secret",
            },
        )
        self.assertEqual(st_create, 201)
        self.assertEqual(created["server"]["port"], 22)
        srv_id = created["server"]["id"]

        # PUT with port: null -> 400 VALIDATION_ERROR
        st_put_null, err_put_null = self.request_json("PUT", f"/api/servers/{srv_id}", {"port": None})
        self.assertEqual(st_put_null, 400)
        self.assertEqual(err_put_null["error"]["code"], "VALIDATION_ERROR")

        # PUT switching auth_type="key" without key_path -> 400 + disk unchanged
        st_put_key, err_put_key = self.request_json("PUT", f"/api/servers/{srv_id}", {"auth_type": "key"})
        self.assertEqual(st_put_key, 400)
        self.assertEqual(err_put_key["error"]["code"], "VALIDATION_ERROR")
        disk = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(disk["servers"][0]["auth_type"], "password")

        # POST /api/servers/test with saved id + valid overrides & invalid key override
        st_test_ok, res_test_ok = self.request_json(
            "POST",
            "/api/servers/test",
            {"id": srv_id, "port": 2222},
        )
        self.assertEqual(st_test_ok, 200)
        self.assertTrue(res_test_ok["result"]["online"])
        self.assertEqual(self.fake_monitor.test_calls[-1]["port"], 2222)
        self.assertEqual(self.fake_monitor.test_calls[-1]["password"], "secret")

        st_test_bad, err_test_bad = self.request_json(
            "POST",
            "/api/servers/test",
            {"id": srv_id, "auth_type": "key"},
        )
        self.assertEqual(st_test_bad, 400)
        self.assertEqual(err_test_bad["error"]["code"], "VALIDATION_ERROR")

    def _raw_socket_http(self, raw_request: bytes) -> tuple[str, str]:
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            sock.sendall(raw_request)
            chunks: list[bytes] = []
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                chunks.append(chunk)
        resp = b"".join(chunks).decode("utf-8", errors="replace")
        hdr, _, body = resp.partition("\r\n\r\n")
        return hdr, body

    def test_http_body_edge_cases_nan_settings_and_static_security(self) -> None:
        # 1. Transfer-Encoding: chunked without Content-Length -> 400 INVALID_JSON + Connection: close
        chunked_req = (
            f"POST /api/parse-ssh HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.port}\r\n"
            f"Connection: keep-alive\r\n"
            f"Transfer-Encoding: chunked\r\n"
            f"\r\n"
            f"1c\r\n{{\"command\": \"ssh root@h\"}}\r\n0\r\n\r\n"
        ).encode("ascii")
        hdr, body = self._raw_socket_http(chunked_req)
        self.assertIn("400 Bad Request", hdr)
        self.assertIn("connection: close", hdr.lower())
        self.assertEqual(json.loads(body)["error"]["code"], "INVALID_JSON")

        # 2. Content-Length: 0, -1, truncated body, invalid UTF-8 -> 400 INVALID_JSON
        for raw_req in (
            f"POST /api/parse-ssh HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\nConnection: close\r\nContent-Length: 0\r\n\r\n".encode("ascii"),
            f"POST /api/parse-ssh HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\nConnection: close\r\nContent-Length: -1\r\n\r\n".encode("ascii"),
            f"POST /api/parse-ssh HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\nConnection: close\r\nContent-Length: 2\r\n\r\n".encode("ascii") + b"\xff\xfe",
        ):
            hdr, body = self._raw_socket_http(raw_req)
            self.assertIn("400 Bad Request", hdr)
            self.assertEqual(json.loads(body)["error"]["code"], "INVALID_JSON")

        # Truncated body (closes client write side after sending fewer bytes than Content-Length)
        trunc_hdr = (
            f"POST /api/parse-ssh HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.port}\r\n"
            f"Connection: keep-alive\r\n"
            f"Content-Length: 50\r\n\r\n{{\"a\":1}}"
        ).encode("ascii")
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            sock.sendall(trunc_hdr)
            sock.shutdown(socket.SHUT_WR)
            chunks: list[bytes] = []
            while True:
                c = sock.recv(4096)
                if not c:
                    break
                chunks.append(c)
        t_resp = b"".join(chunks).decode("utf-8", errors="replace")
        t_hdr, _, t_body = t_resp.partition("\r\n\r\n")
        self.assertIn("400 Bad Request", t_hdr)
        self.assertIn("connection: close", t_hdr.lower())
        self.assertEqual(json.loads(t_body)["error"]["code"], "INVALID_JSON")

        # 3. PUT /api/settings with NaN -> 400 VALIDATION_ERROR
        st_nan, _, raw_nan = self.request_raw(
            "PUT",
            "/api/settings",
            body=b'{"idle_vram_percent": NaN}',
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_nan, 400)
        self.assertEqual(json.loads(raw_nan.decode("utf-8"))["error"]["code"], "VALIDATION_ERROR")

        # 4. _send_json allow_nan=False prevents emitting invalid NaN JSON
        self.fake_monitor.poll_responder = lambda _srvs, _st: {
            "servers": [{"id": "s1", "host": "h", "port": 22, "username": "u", "online": True, "latency_ms": float("nan"), "gpus": []}]
        }
        st_500, _, raw_500 = self.request_raw("GET", "/api/status")
        self.assertEqual(st_500, 500)
        self.assertEqual(json.loads(raw_500.decode("utf-8"))["error"]["code"], "INTERNAL_ERROR")
        self.fake_monitor.poll_responder = None

        # 5. Static path security & query string handling
        (self.web_dir / "fonts").mkdir(parents=True, exist_ok=True)
        (self.web_dir / "style.css").write_text("body { color: #2C2621; }", encoding="utf-8")

        for forbidden_path in (
            "/.%2e/servers.json",
            "/%2e./app.py",
            "/API_CONTRACT.md",
            "/%E9%A1%B9%E7%9B%AE%E8%AF%B4%E6%98%8E%E6%96%87%E6%A1%A3.md",
        ):
            with self.subTest(forbidden_path=forbidden_path):
                hdr, body = self._raw_socket_http(
                    f"GET {forbidden_path} HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\nConnection: close\r\n\r\n".encode("ascii")
                )
                self.assertIn("403 Forbidden", hdr)
                self.assertEqual(json.loads(body)["error"]["code"], "FORBIDDEN")

        for missing_path in ("/fonts/", "/web/fonts/"):
            with self.subTest(missing_path=missing_path):
                st_nf, _, raw_nf = self.request_raw("GET", missing_path)
                self.assertEqual(st_nf, 404)
                self.assertEqual(json.loads(raw_nf.decode("utf-8"))["error"]["code"], "NOT_FOUND")

        st_css, _, raw_css = self.request_raw("GET", "/style.css?v=123")
        self.assertEqual(st_css, 200)
        self.assertIn(b"#2C2621", raw_css)

    def test_multi_server_status_filter_and_cli_parse_args(self) -> None:
        _, c1 = self.request_json("POST", "/api/servers", {"name": "N1", "host": "10.0.0.1", "port": 22, "username": "root"})
        _, c2 = self.request_json("POST", "/api/servers", {"name": "N2", "host": "10.0.0.2", "port": 22, "username": "root"})
        id1 = c1["server"]["id"]
        id2 = c2["server"]["id"]

        self.fake_monitor.poll_responder = lambda srvs, _st: {
            "servers": [
                {"id": s["id"], "name": s["name"], "host": s["host"], "port": 22, "username": "root", "online": True, "gpus": []}
                for s in srvs
            ]
        }
        st, resp = self.request_json("GET", f"/api/status?server_id={id2}")
        self.assertEqual(st, 200)
        self.assertEqual(resp["summary"]["total_servers"], 1)
        self.assertEqual([s["id"] for s in resp["servers"]], [id2])
        self.assertNotEqual(id1, id2)

        # CLI _parse_args validation (GAP-6)
        with patch.dict(os.environ, {"PORT": "notint"}, clear=False):
            with self.assertRaises(SystemExit) as cm_env:
                app._parse_args([])
            self.assertEqual(cm_env.exception.code, 2)

        for bad_port in ("0", "70000"):
            with self.subTest(bad_port=bad_port):
                with self.assertRaises(SystemExit) as cm_port:
                    app._parse_args(["--port", bad_port])
                self.assertEqual(cm_port.exception.code, 2)


class TestAppStatusDeleteToctou(unittest.TestCase):
    def test_delete_during_status_poll_does_not_leak_client(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            monitor = ssh_monitor.MonitorService()
            server = app.create_server(
                host="127.0.0.1",
                port=0,
                config_path=tmp_path / "servers.json",
                monitor_service=monitor,
                root_dir=PROJECT_ROOT,
                web_dir=tmp_path / "web",
            )
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                patchers: list[Any] = []
                if not HAS_REAL_PARAMIKO and paramiko_stub is not None and ssh_exc_stub is not None:
                    patchers.append(patch.object(ssh_monitor, "paramiko", paramiko_stub))
                    patchers.append(
                        patch.dict(
                            sys.modules,
                            {"paramiko": paramiko_stub, "paramiko.ssh_exception": ssh_exc_stub},
                        )
                    )
                for p in patchers:
                    p.start()
                try:
                    # Create server via POST
                    req = Request(
                        f"http://127.0.0.1:{port}/api/servers",
                        data=json.dumps(
                            {
                                "name": "RaceNode",
                                "host": "10.0.0.50",
                                "port": 22,
                                "username": "root",
                                "password": "pw",
                            }
                        ).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urlopen(req, timeout=5) as resp:
                        srv_id = json.loads(resp.read().decode("utf-8"))["server"]["id"]

                    entered_poll = threading.Event()
                    release_poll = threading.Event()
                    orig_poll_server = monitor.poll_server

                    def _paused_poll(srv: dict[str, Any], settings: dict[str, Any] | None = None) -> dict[str, Any]:
                        entered_poll.set()
                        release_poll.wait(timeout=5)
                        return orig_poll_server(srv, settings)

                    mock_client = MagicMock()
                    mock_transport = MagicMock()
                    mock_transport.is_active.return_value = True
                    mock_client.get_transport.return_value = mock_transport
                    mock_client.exec_command.return_value = _make_exec_result(SAMPLE_PROBE_OUTPUT)

                    status_result: dict[str, Any] = {}

                    def _run_status() -> None:
                        with urlopen(f"http://127.0.0.1:{port}/api/status", timeout=5) as r:
                            status_result["body"] = json.loads(r.read().decode("utf-8"))

                    with patch.object(paramiko, "SSHClient", return_value=mock_client), patch.object(
                        monitor, "poll_server", side_effect=_paused_poll
                    ):
                        t_status = threading.Thread(target=_run_status, daemon=True)
                        t_status.start()
                        self.assertTrue(entered_poll.wait(timeout=5))

                        del_req = Request(f"http://127.0.0.1:{port}/api/servers/{srv_id}", method="DELETE")
                        with urlopen(del_req, timeout=5) as del_resp:
                            self.assertEqual(del_resp.status, 200)

                        release_poll.set()
                        t_status.join(timeout=5)

                    self.assertTrue(status_result["body"]["ok"])
                    self.assertEqual(len(monitor._clients), 0)
                finally:
                    for p in reversed(patchers):
                        p.stop()
            finally:
                server.shutdown()
                server.server_close()
                monitor.close_all()
                thread.join(timeout=3)

    def test_put_during_status_poll_invalidates_stale_client(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            monitor = ssh_monitor.MonitorService()
            server = app.create_server(
                host="127.0.0.1",
                port=0,
                config_path=tmp_path / "servers.json",
                monitor_service=monitor,
                root_dir=PROJECT_ROOT,
                web_dir=tmp_path / "web",
            )
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                patchers: list[Any] = []
                if not HAS_REAL_PARAMIKO and paramiko_stub is not None and ssh_exc_stub is not None:
                    patchers.append(patch.object(ssh_monitor, "paramiko", paramiko_stub))
                    patchers.append(
                        patch.dict(
                            sys.modules,
                            {"paramiko": paramiko_stub, "paramiko.ssh_exception": ssh_exc_stub},
                        )
                    )
                for p in patchers:
                    p.start()
                try:
                    req = Request(
                        f"http://127.0.0.1:{port}/api/servers",
                        data=json.dumps(
                            {
                                "name": "PutRaceNode",
                                "host": "10.0.0.60",
                                "port": 22,
                                "username": "root",
                                "password": "pw1",
                            }
                        ).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urlopen(req, timeout=5) as resp:
                        srv_id = json.loads(resp.read().decode("utf-8"))["server"]["id"]

                    entered_poll = threading.Event()
                    release_poll = threading.Event()
                    orig_poll_server = monitor.poll_server

                    def _paused_poll(srv: dict[str, Any], settings: dict[str, Any] | None = None) -> dict[str, Any]:
                        entered_poll.set()
                        release_poll.wait(timeout=5)
                        return orig_poll_server(srv, settings)

                    mock_client = MagicMock()
                    mock_transport = MagicMock()
                    mock_transport.is_active.return_value = True
                    mock_client.get_transport.return_value = mock_transport
                    mock_client.exec_command.return_value = _make_exec_result(SAMPLE_PROBE_OUTPUT)

                    status_result: dict[str, Any] = {}

                    def _run_status() -> None:
                        with urlopen(f"http://127.0.0.1:{port}/api/status", timeout=5) as r:
                            status_result["body"] = json.loads(r.read().decode("utf-8"))

                    with patch.object(paramiko, "SSHClient", return_value=mock_client), patch.object(
                        monitor, "poll_server", side_effect=_paused_poll
                    ):
                        t_status = threading.Thread(target=_run_status, daemon=True)
                        t_status.start()
                        self.assertTrue(entered_poll.wait(timeout=5))

                        put_req = Request(
                            f"http://127.0.0.1:{port}/api/servers/{srv_id}",
                            data=json.dumps({"password": "pw2"}).encode("utf-8"),
                            headers={"Content-Type": "application/json"},
                            method="PUT",
                        )
                        with urlopen(put_req, timeout=5) as put_resp:
                            self.assertEqual(put_resp.status, 200)

                        release_poll.set()
                        t_status.join(timeout=5)

                    self.assertTrue(status_result["body"]["ok"])
                    self.assertEqual(len(monitor._clients), 0)
                    mock_client.close.assert_called()
                finally:
                    for p in reversed(patchers):
                        p.stop()
            finally:
                server.shutdown()
                server.server_close()
                monitor.close_all()
                thread.join(timeout=3)


if __name__ == "__main__":
    unittest.main()

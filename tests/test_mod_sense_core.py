"""Automated core unit tests for Mod Sense (runs cleanly headless without hardware/sudo)."""

from __future__ import annotations

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mod_sense import config as mod_config  # noqa: E402
from mod_sense.config import (  # noqa: E402
    DEFAULT_CONFIG,
    DEFAULT_CURVES,
    clamp_fan_curve,
    export_profile_bundle,
    import_profile_bundle,
)
from mod_sense.core.cpu_power import (  # noqa: E402
    CpuPowerProfile,
    apply_cpu_power_settings,
    clamp_cpu_power_cfg,
    detect_cpu_power_profile,
)
from mod_sense.core.gamer_extras import (  # noqa: E402
    MANGOHUD_PRESETS,
    InhibitController,
    prioritize_game_pid,
    prune_benchmark_logs,
    read_live_fps_metrics,
    render_mangohud_config,
)
from mod_sense.core.power_fan import (  # noqa: E402
    FanCurveController,
    compute_target_fan_pct,
)
from mod_sense.core.preflight import run_preflight_checks  # noqa: E402
from mod_sense.core.system_tools import (  # noqa: E402
    PROTECTED_PROCESS_NAMES,
    CleanTarget,
    clean_selected_targets,
    scan_clean_targets,
)
from mod_sense.core.telemetry import ActiveGameUsage, HardwareInfo, TelemetrySample  # noqa: E402
from mod_sense.core import widget_bridge  # noqa: E402


class TestConfigAndProfiles(unittest.TestCase):
    def test_defaults_present(self) -> None:
        self.assertIn("fan_sensor_mode", DEFAULT_CONFIG)
        self.assertIn(DEFAULT_CONFIG["fan_sensor_mode"], ("smoothed", "max", "gpu_priority"))
        self.assertTrue(DEFAULT_CONFIG["inhibit_suspend_in_game"])
        self.assertTrue(DEFAULT_CONFIG["prioritize_game_process"])
        self.assertTrue(DEFAULT_CONFIG["osd_always_on_top"])
        self.assertIn("osd_pos_x", DEFAULT_CONFIG)
        self.assertIn("cpu_power", DEFAULT_CONFIG)

    def test_clamp_fan_curve_safety_floors(self) -> None:
        unsafe = {
            "steps": {"idle": 0, "warm": 10, "load": 15, "hot": 20},
            "failsafe_cpu_c": 110,
            "failsafe_gpu_c": 60,
        }
        clamped = clamp_fan_curve("balanced", unsafe)
        self.assertGreaterEqual(clamped["steps"]["warm"], 38)
        self.assertGreaterEqual(clamped["steps"]["load"], 46)
        self.assertGreaterEqual(clamped["steps"]["hot"], 52)
        self.assertLessEqual(clamped["failsafe_cpu_c"], 98)
        self.assertGreaterEqual(clamped["failsafe_gpu_c"], 76)

    def test_export_import_profile_bundle_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bundle_path = Path(td) / "backup.json"
            src_cfg = copy.deepcopy(DEFAULT_CONFIG)
            src_cfg["power_mode"] = "performance"
            src_cfg["fan_sensor_mode"] = "gpu_priority"
            src_cfg["games"] = {
                "1377580": {
                    "power_mode": "performance",
                    "cpu_tdp_watts": 34,
                    "ntsync": True,
                }
            }
            # Simulate sensitive fields that must NOT be exported
            src_cfg["api_key"] = "SHOULD_NOT_LEAK"

            ok, _msg = export_profile_bundle(src_cfg, bundle_path)
            self.assertTrue(ok)
            raw = json.loads(bundle_path.read_text(encoding="utf-8"))
            self.assertEqual(raw.get("schema"), "mod-sense-profile-v1")
            exported_cfg = raw.get("config", {})
            self.assertNotIn("api_key", exported_cfg)
            self.assertEqual(exported_cfg.get("fan_sensor_mode"), "gpu_priority")

            cur = copy.deepcopy(DEFAULT_CONFIG)
            cur["terms_accepted"] = True
            with patch.object(mod_config, "CONFIG_FILE", Path(td) / "should_not_exist.json"):
                ok_imp, _msg_imp, merged = import_profile_bundle(bundle_path, cur)
            self.assertTrue(ok_imp)
            self.assertFalse((Path(td) / "should_not_exist.json").exists())
            self.assertEqual(merged["power_mode"], "performance")
            self.assertEqual(merged["fan_sensor_mode"], "gpu_priority")
            self.assertEqual(merged["games"]["1377580"]["cpu_tdp_watts"], 34)
            self.assertTrue(merged["terms_accepted"])

    def test_import_invalid_json_fails_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "bad.json"
            bad.write_text("{not valid json", encoding="utf-8")
            cur = copy.deepcopy(DEFAULT_CONFIG)
            ok, _msg, res = import_profile_bundle(bad, cur)
            self.assertFalse(ok)
            self.assertEqual(res, cur)


class TestFanCurveAndSensors(unittest.TestCase):
    def test_compute_target_fan_pct_and_failsafe(self) -> None:
        curve = clamp_fan_curve("balanced", DEFAULT_CURVES["balanced"])
        pct_idle, _ = compute_target_fan_pct(48.0, 42.0, curve, "balanced")
        self.assertEqual(pct_idle, 0)

        pct_load, _ = compute_target_fan_pct(74.0, 62.0, curve, "balanced")
        self.assertGreaterEqual(pct_load, 46)

        pct_fs, reason_fs = compute_target_fan_pct(float(curve["failsafe_cpu_c"]), 55.0, curve, "balanced")
        self.assertEqual(pct_fs, 0)
        self.assertIn("FAIL-SAFE", reason_fs)

    def test_sensor_modes_and_instant_raw_failsafe(self) -> None:
        curve = clamp_fan_curve("balanced", DEFAULT_CURVES["balanced"])
        ctrl = FanCurveController(lambda: None, lambda _pct, _reason: None)

        # Smoothed ignores a single spike but triggers fail-safe on raw threshold
        ctrl.update_curve("balanced", curve, True, sensor_mode="smoothed")
        ctrl._effective_temps(50.0, 45.0, curve, "smoothed")
        ctrl._effective_temps(50.0, 45.0, curve, "smoothed")
        eff_c, _eff_g = ctrl._effective_temps(80.0, 45.0, curve, "smoothed")
        self.assertAlmostEqual(eff_c or 0.0, 60.0, places=1)

        ec_fs, eg_fs = ctrl._effective_temps(float(curve["failsafe_cpu_c"]), 45.0, curve, "smoothed")
        pct_fs, _ = compute_target_fan_pct(ec_fs, eg_fs, curve, "balanced")
        self.assertEqual(pct_fs, 0)

        # Max reacts instantaneously
        ctrl.update_curve("balanced", curve, True, sensor_mode="max")
        eff_c_max, _ = ctrl._effective_temps(81.0, 52.0, curve, "max")
        self.assertAlmostEqual(eff_c_max or 0.0, 81.0, places=1)

        # GPU priority keeps quiet when CPU < 84C and GPU is cool
        ctrl.update_curve("balanced", curve, True, sensor_mode="gpu_priority")
        eff_c_gp, eff_g_gp = ctrl._effective_temps(75.0, 58.0, curve, "gpu_priority")
        self.assertIsNone(eff_c_gp)
        self.assertEqual(eff_g_gp, 58.0)

        # Once CPU hits 84C+, GPU priority escalates CPU temp
        eff_c_gp_hot, _ = ctrl._effective_temps(85.0, 58.0, curve, "gpu_priority")
        self.assertEqual(eff_c_gp_hot, 85.0)


class TestCpuPowerAndPreflight(unittest.TestCase):
    def test_clamp_cpu_power_cfg(self) -> None:
        prof = CpuPowerProfile(
            model_name="Ryzen Test",
            vendor="amd",
            cpu_class="Notebook H",
            watt_backend="ryzenadj",
            min_w=15,
            default_w=35,
            max_w=54,
            min_mhz=800,
            max_mhz=4500,
        )
        clamped = clamp_cpu_power_cfg(
            {"enabled": True, "tdp_watts": 120, "tctl_temp_c": 40, "max_clock_mhz": 3700, "epp": "invalid"},
            prof,
        )
        self.assertEqual(clamped["tdp_watts"], 54)
        self.assertGreaterEqual(clamped["tctl_temp_c"], 65)
        self.assertEqual(clamped["epp"], "default")

    def test_detect_cpu_power_profile(self) -> None:
        prof = detect_cpu_power_profile()
        self.assertGreaterEqual(prof.default_w, prof.min_w)
        self.assertLessEqual(prof.default_w, prof.max_w)

    def test_apply_cpu_power_settings_skips_matching_cpufreq_when_not_forced(self) -> None:
        prof = CpuPowerProfile(
            model_name="Ryzen Test",
            vendor="amd",
            cpu_class="Notebook H",
            watt_backend="ryzenadj",
            min_w=15,
            default_w=35,
            max_w=54,
            min_mhz=800,
            max_mhz=4800,
            available_epps=["balance_performance", "performance"],
        )
        ok_res = MagicMock(returncode=0, stderr="")
        with patch("shutil.which", side_effect=lambda b: f"/usr/bin/{b}"), patch(
            "subprocess.run", return_value=ok_res
        ) as mock_run, patch(
            "mod_sense.core.cpu_power._any_core_freq_mismatch", return_value=False
        ), patch(
            "mod_sense.core.cpu_power._mismatched_epp_files", return_value=[]
        ), patch(
            "mod_sense.core.cpu_power._read_txt",
            side_effect=lambda p: {
                "boost": "1",
                "scaling_governor": "powersave",
                "scaling_available_governors": "powersave performance",
            }.get(p.name, ""),
        ):
            ok, _msg = apply_cpu_power_settings(
                {"enabled": True, "tdp_watts": 32, "tctl_temp_c": 82, "max_clock_mhz": 3700, "boost_enabled": True, "epp": "balance_performance"},
                prof=prof,
                allow_pkexec=False,
                force_all=False,
                apply_watts=False,
            )
        self.assertTrue(ok)
        # Should return True cleanly when mocked sysfs shows frequency exceeded cap, False when safely below cap
        from mod_sense.core.cpu_power import _any_core_freq_mismatch
        with patch("pathlib.Path.glob", return_value=[Path("/tmp/cpu0")]), patch(
            "mod_sense.core.cpu_power._read_int", return_value=3_559_000
        ):
            self.assertFalse(_any_core_freq_mismatch(3700, 4830))
        with patch("pathlib.Path.glob", return_value=[Path("/tmp/cpu0")]), patch(
            "mod_sense.core.cpu_power._read_int", return_value=4_500_000
        ):
            self.assertTrue(_any_core_freq_mismatch(3700, 4830))

        # On steady-state ticks with no drift and apply_watts=False, ZERO sudo subprocesses are spawned!
        self.assertEqual(mock_run.call_count, 0)

    def test_preflight_warns_without_ai_or_ryzenadj(self) -> None:
        prof = CpuPowerProfile(
            model_name="AMD Ryzen 7",
            vendor="amd",
            watt_backend="ryzenadj_missing",
        )
        hw = HardwareInfo(cpu_model="AMD Ryzen 7", gpu_name="NVIDIA RTX 4050", ram_total_gb=16.0)
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        cfg["ai"]["backend"] = "openrouter"
        with patch("shutil.which", return_value=None):
            rep = run_preflight_checks(cfg, {}, prof, hw)
        self.assertFalse(rep.ai_configured)
        self.assertGreaterEqual(rep.warn_count, 1)

    def test_preflight_validates_kde_cosmic_gnome_desktops(self) -> None:
        prof = CpuPowerProfile(model_name="AMD Ryzen 7", vendor="amd", watt_backend="ryzenadj")
        hw = HardwareInfo(cpu_model="AMD Ryzen 7", gpu_name="NVIDIA RTX 4050", ram_total_gb=16.0)
        cfg = copy.deepcopy(DEFAULT_CONFIG)

        def fake_which(cmd: str) -> str | None:
            return f"/usr/bin/{cmd}" if cmd in {"ryzenadj", "mangohud", "gamemoderun", "sensors"} else None

        # KDE Wayland without gtk4-layer-shell -> warns with KDE item
        with patch.dict(
            "os.environ",
            {"XDG_CURRENT_DESKTOP": "KDE", "XDG_SESSION_TYPE": "wayland", "WAYLAND_DISPLAY": "wayland-1"},
            clear=False,
        ), patch("mod_sense.core.preflight.has_gtk4_layer_shell", return_value=False), patch(
            "shutil.which", side_effect=fake_which
        ):
            rep_kde = run_preflight_checks(cfg, {}, prof, hw)
        kde_item = next(it for it in rep_kde.items if it.key == "desktop_overlay")
        self.assertEqual(kde_item.status, "warn")
        self.assertIn("KDE Plasma", kde_item.title)

        # COSMIC Wayland with gtk4-layer-shell -> OK
        with patch.dict(
            "os.environ",
            {"XDG_CURRENT_DESKTOP": "COSMIC", "XDG_SESSION_TYPE": "wayland", "WAYLAND_DISPLAY": "wayland-1"},
            clear=False,
        ), patch("mod_sense.core.preflight.has_gtk4_layer_shell", return_value=True), patch(
            "shutil.which", side_effect=fake_which
        ):
            rep_cos = run_preflight_checks(cfg, {}, prof, hw)
        cos_item = next(it for it in rep_cos.items if it.key == "desktop_overlay")
        self.assertEqual(cos_item.status, "ok")
        self.assertIn("COSMIC", cos_item.title)

        # GNOME Wayland with mangohud + extension installed -> OK
        with patch.dict(
            "os.environ",
            {"XDG_CURRENT_DESKTOP": "GNOME", "XDG_SESSION_TYPE": "wayland", "WAYLAND_DISPLAY": "wayland-1"},
            clear=False,
        ), patch("mod_sense.core.preflight.is_gnome_extension_installed", return_value=True), patch(
            "shutil.which", side_effect=fake_which
        ):
            rep_gnome = run_preflight_checks(cfg, {}, prof, hw)
        gn_item = next(it for it in rep_gnome.items if it.key == "desktop_overlay")
        self.assertEqual(gn_item.status, "ok")
        self.assertIn("GNOME", gn_item.title)

        # GNOME X11 without extension -> optional info with install_gnome_widget action
        with patch.dict(
            "os.environ",
            {"XDG_CURRENT_DESKTOP": "GNOME", "XDG_SESSION_TYPE": "x11", "WAYLAND_DISPLAY": ""},
            clear=False,
        ), patch("mod_sense.core.preflight.is_gnome_extension_installed", return_value=False), patch(
            "shutil.which", side_effect=fake_which
        ):
            rep_gx = run_preflight_checks(cfg, {}, prof, hw)
        gx_item = next(it for it in rep_gx.items if it.key == "desktop_overlay")
        self.assertEqual(gx_item.status, "info")
        self.assertEqual(gx_item.action_kind, "install_gnome_widget")


class TestGamerExtrasAndSystemTools(unittest.TestCase):
    def test_inhibit_controller_handles_missing_binary_and_release(self) -> None:
        ctrl = InhibitController()
        self.assertFalse(ctrl.is_active)
        with patch("shutil.which", return_value=None):
            self.assertFalse(ctrl.acquire("test"))

        fake_proc = MagicMock()
        fake_proc.poll.return_value = None
        with patch("shutil.which", return_value="/usr/bin/systemd-inhibit"), patch(
            "subprocess.Popen", return_value=fake_proc
        ):
            self.assertTrue(ctrl.acquire("Game Test"))
            self.assertTrue(ctrl.is_active)
            ctrl.release()
            fake_proc.terminate.assert_called_once()
            self.assertFalse(ctrl.is_active)

    def test_prioritize_game_pid_invalid(self) -> None:
        ok, _msg = prioritize_game_pid(-1)
        self.assertFalse(ok)

    def test_active_game_igpu_flag(self) -> None:
        ag = ActiveGameUsage(
            appid="123",
            name="MockGame",
            main_pid=9999,
            process_count=1,
            cpu_pct=15.0,
            ram_mb=1200.0,
            ram_pct=5.0,
            likely_using_igpu=True,
        )
        self.assertTrue(ag.likely_using_igpu)

    def test_clean_selected_targets_temp_dir(self) -> None:
        self.assertIn("systemd", PROTECTED_PROCESS_NAMES)
        with tempfile.TemporaryDirectory() as td:
            cache_dir = Path(td) / "shader_cache"
            cache_dir.mkdir()
            f = cache_dir / "test.bin"
            f.write_bytes(b"x" * 2048)

            target = CleanTarget(
                key="test_cache",
                title="Test Cache",
                description="Temp test files",
                paths=[cache_dir],
                default_checked=True,
            )
            scan_clean_targets([target])
            self.assertTrue(target.available)
            self.assertEqual(target.file_count, 1)
            self.assertEqual(target.size_bytes, 2048)

            freed, removed, notes = clean_selected_targets([target])
            self.assertEqual(freed, 2048)
            self.assertEqual(removed, 1)
            self.assertEqual(notes, [])
            self.assertFalse(f.exists())


class TestWidgetBridge(unittest.TestCase):
    def test_build_publish_and_command_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state_f = Path(td) / "widget_state.json"
            cmd_f = Path(td) / "widget_cmd.json"
            hw = HardwareInfo(cpu_model="AMD Ryzen 7 7735HS", gpu_name="NVIDIA GeForce RTX 4050", gpu_power_max_w=75.0)
            ag = ActiveGameUsage(
                appid="1766060",
                name="HumanitZ",
                main_pid=5555,
                process_count=4,
                cpu_pct=22.5,
                ram_mb=4096.0,
                ram_pct=18.0,
                gpu_pct=84.0,
                likely_using_igpu=False,
            )
            sample = TelemetrySample(
                cpu_pct=24.0,
                cpu_temp_c=68.0,
                cpu_power_w=28.4,
                cpu_clock_mhz=3450.0,
                ram_pct=52.0,
                ram_used_gb=12.0,
                ram_total_gb=23.0,
                gpu_pct=84.0,
                gpu_temp_c=63.0,
                gpu_power_w=64.0,
                gpu_power_limit_w=75.0,
                vram_used_mb=5100.0,
                vram_total_mb=6141.0,
                vram_pct=83.0,
                fans_rpm=[("Fan CPU", 3400), ("Fan GPU", 3200)],
                active_fan_target="46% (>=70°C)",
                active_game=ag,
            )
            cfg = copy.deepcopy(DEFAULT_CONFIG)
            cfg["power_mode"] = "performance"
            cpu_cfg = {"enabled": True, "tdp_watts": 40, "max_clock_mhz": 4200}

            with patch.object(widget_bridge, "WIDGET_STATE_FILE", state_f), patch.object(
                widget_bridge, "WIDGET_CMD_FILE", cmd_f
            ):
                payload = widget_bridge.publish_widget_state(
                    sample,
                    hw,
                    cfg,
                    cpu_cfg=cpu_cfg,
                )
                self.assertEqual(payload["power_mode"], "performance")
                self.assertEqual(payload["cpu"]["tdp_limit_w"], 40)
                self.assertEqual(payload["active_game"]["name"], "HumanitZ")
                cached = widget_bridge.read_widget_state(max_age_s=5.0)
                self.assertIsNotNone(cached)
                self.assertEqual(cached["gpu"]["power_w"], 64.0)

                payload_with_fps = widget_bridge.build_widget_payload(
                    sample,
                    hw,
                    cfg,
                    cpu_cfg=cpu_cfg,
                    fps_metrics={"cur": 88.0, "avg": 82.4, "low1": 54.0, "samples": 120},
                )
                self.assertEqual(payload_with_fps["fps"]["cur"], 88.0)
                self.assertEqual(payload_with_fps["fps"]["low1"], 54.0)

                widget_bridge.write_widget_command("set_mode", "balanced")
                popped = widget_bridge.pop_widget_command()
                self.assertIsNotNone(popped)
                self.assertEqual(popped["action"], "set_mode")
                self.assertEqual(popped["value"], "balanced")
                self.assertIsNone(widget_bridge.pop_widget_command())

    def test_afterburner_mangohud_preset_rendering(self) -> None:
        self.assertIn("afterburner", MANGOHUD_PRESETS)
        rendered = render_mangohud_config("afterburner", font_size=24, glass_opacity_pct=65)
        self.assertIn("font_size=24", rendered)
        self.assertIn("background_alpha=0.65", rendered)
        self.assertIn("gpu_color=57e389", rendered)
        self.assertIn("cpu_color=4ea8ff", rendered)
        self.assertIn("text_color=ff8c24", rendered)
        self.assertIn("autostart_log=1", rendered)
        self.assertIn("benchmark_percentiles=97,AVG,1,0.1", rendered)

    def test_read_live_fps_metrics_and_prune(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bdir = Path(td)
            # Summary files must be ignored
            (bdir / "game_2026-12-10_summary.csv").write_text("0.1% Min FPS,1% Min FPS\n10,20\n", encoding="utf-8")

            # Build 100 FPS samples (lowest sample = 40.0 -> 1% low = 40.0)
            rows = [
                "os,cpu,gpu,ram,kernel,driver,cpuscheduler",
                "Linux,Ryzen,RTX,24GB,6.12,nvidia,eevdf",
                "fps,frametime,cpu_load",
                "40.0,25.0,20",
            ]
            for i in range(98):
                rows.append("100.0,10.0,30")
            rows.append("88.0,11.3,31")
            csv_file = bdir / "game_2026-12-10_18-00-00.csv"
            csv_file.write_text("\n".join(rows) + "\n", encoding="utf-8")

            fps = read_live_fps_metrics(benchmarks_dir=bdir, max_age_s=10.0)
            self.assertIsNotNone(fps)
            self.assertEqual(fps["cur"], 88.0)
            self.assertAlmostEqual(fps["avg"], (40.0 + 98 * 100.0 + 88.0) / 100.0, places=1)
            self.assertEqual(fps["low1"], 40.0)
            self.assertEqual(fps["samples"], 100)

            # Prune keeps only newest N files
            for idx in range(5):
                (bdir / f"old_{idx}.csv").write_text("fps,frametime\n60,16.6\n", encoding="utf-8")
            removed = prune_benchmark_logs(benchmarks_dir=bdir, keep=3)
            self.assertEqual(removed, 4)
            self.assertEqual(len(list(bdir.glob("*.csv"))), 3)

    def test_apply_kwin_keep_above_mocked(self) -> None:
        from mod_sense.ui.desktop_osd import apply_kwin_keep_above  # noqa: PLC0415

        ok_res = MagicMock(returncode=0, stdout="0\n", stderr="")
        with patch("shutil.which", return_value="/usr/bin/qdbus6"), patch(
            "subprocess.run", return_value=ok_res
        ) as mock_run:
            self.assertTrue(apply_kwin_keep_above("Mod Sense Benchmark OSD", True))
            self.assertGreaterEqual(mock_run.call_count, 3)

        with patch("shutil.which", return_value=None):
            self.assertFalse(apply_kwin_keep_above("Mod Sense Benchmark OSD", True))


if __name__ == "__main__":
    unittest.main()

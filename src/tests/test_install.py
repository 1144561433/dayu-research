"""Offline installer and optional runtime checks. Never install into the checkout."""

from contextlib import redirect_stderr, redirect_stdout
import hashlib
import os
from io import StringIO
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from src import check_environment as env
from src import install


class InstallationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.parent = Path(tmp.name)
        self.target = self.parent / "dayu-research"

    def test_platform_selection_and_check_use_target_python(self):
        for platform, suffix, exe in (("darwin", "macos", "bin/python"),
                                      ("linux", "linux", "bin/python"),
                                      ("win32", "windows", "Scripts/python.exe")):
            with self.subTest(platform=platform):
                parent = self.parent / platform
                parent.mkdir()
                target = parent / "dayu-research"
                requirements = f"requirements-{suffix}.txt"
                archive = parent / "main.zip"
                with ZipFile(archive, "w") as z:
                    for name in ("AGENTS.md", "src/check_environment.py", requirements):
                        z.writestr("dayu-research-main/" + name, "")
                with patch.object(sys, "platform", platform), patch.object(install, "run") as run, \
                        redirect_stdout(StringIO()):
                    install.install(parent, archive)
                self.assertEqual(run.call_count, 3)
                python = target / ".venv" / exe
                self.assertEqual(run.call_args_list[1].args, (python, "-m", "pip", "install", "-r", requirements))
                run.assert_called_with(python, "-m", "src.check_environment", "--install-missing", cwd=target)

    def test_existing_directory_stops_before_download(self):
        self.target.mkdir()
        marker = self.target / "settings"
        marker.write_bytes(b"private")
        with patch.object(install, "run") as run, self.assertRaises(FileExistsError):
            install.install(self.parent)
        run.assert_not_called()
        self.assertEqual(marker.read_bytes(), b"private")

    def test_incomplete_download_is_not_installed(self):
        def fake_download(*command):
            self.assertIn(install.ARCHIVE_URL, command)
            with ZipFile(command[command.index("--output") + 1], "w") as z:
                z.writestr("project/README.md", "sample")

        with patch.object(install, "run", side_effect=fake_download), self.assertRaises(ValueError):
            install.install(self.parent)
        self.assertFalse(self.target.exists())


class EnvironmentTests(unittest.TestCase):
    def test_jsonschema_without_required_formats_is_not_ready(self):
        from jsonschema import FormatChecker
        with patch.dict(FormatChecker.checkers):
            del FormatChecker.checkers['date-time']
            self.assertTrue(any("date-time" in gap for gap in env.dependency_gaps(
                env.ROOT / "schemas/research-data/v0.2.0/requirements.txt")))

    def test_ocr_distinguishes_missing_languages(self):
        with redirect_stdout(StringIO()) as report, patch.object(env, "probe", return_value="eng\nchi_tra\n"):
            env.check_ocr()
        self.assertIn("[OK] OCR / Tesseract / eng", report.getvalue())
        self.assertIn("[optional] OCR / Tesseract / chi_sim", report.getvalue())
        self.assertIn("[OK] OCR / Tesseract / chi_tra", report.getvalue())

    def test_empty_models_and_other_platforms_are_not_claimed_ready(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(sys, "platform", "linux"), \
                patch.object(env, "probe") as probe, redirect_stdout(StringIO()) as report:
            env.check_asr(None, directory)
        probe.assert_not_called()
        self.assertIn("ASRRuntime", report.getvalue())
        self.assertIn("[not checked] ASR / whisper", report.getvalue())
        self.assertIn("[optional] ASR / qwen", report.getvalue())

    def test_mlx_checks_metal_separately_from_imports(self):
        with patch.object(sys, "platform", "darwin"), patch.object(env.platform, "machine", return_value="arm64"), \
                patch.object(env, "dependency_gaps", return_value=[]), redirect_stdout(StringIO()) as report, \
                patch.object(env, "probe", side_effect=[None, "", None]):
            env.check_asr(None, None)
        self.assertIn("[optional] ASR / Metal", report.getvalue())
        self.assertIn("[OK] ASR / Whisper import", report.getvalue())
        self.assertIn("[optional] ASR / Qwen import", report.getvalue())

    def test_optional_gaps_do_not_block_core(self):
        with patch.object(sys, "argv", ["check"]), patch.object(env, "dependency_gaps", return_value=[]), \
                patch.object(env.subprocess, "run") as run, patch.object(sys, "platform", "linux"), \
                patch.object(env, "probe", side_effect=lambda *cmd, **kwargs: "" if "--help" in cmd else None), \
                redirect_stdout(StringIO()) as report:
            run.return_value.returncode = 0
            self.assertEqual(env.main(), 0)
        self.assertIn("[optional] OCR / Tesseract", report.getvalue())
        self.assertIn("[optional] Media / ffprobe", report.getvalue())

    def test_missing_core_requirement_stops_check(self):
        with patch.object(sys, "argv", ["check"]), patch.object(env, "dependency_gaps", return_value=["missing"]), \
                redirect_stdout(StringIO()), redirect_stderr(StringIO()), self.assertRaises(SystemExit) as error:
            env.main()
        self.assertEqual(error.exception.code, 1)


class AutomaticSetupTests(unittest.TestCase):
    def test_managers_only_install_missing_tools(self):
        cases = (("darwin", "brew", ("brew", "install", "tesseract")),
                 ("linux", "apt-get", ("sudo", "apt-get", "install", "-y", "tesseract-ocr")),
                 ("linux", "dnf", ("sudo", "dnf", "install", "-y", "tesseract")),
                 ("win32", "winget", ("winget", "install", "--exact", "--id",
                                      "UB-Mannheim.TesseractOCR", "--source", "winget")))
        for platform, manager, command in cases:
            with self.subTest(platform=platform, manager=manager), patch.object(sys, "platform", platform), \
                    patch.object(env.shutil, "which", side_effect=lambda name: name == manager), \
                    patch.object(os, "geteuid", return_value=1000, create=True), \
                    patch.object(env, "probe", side_effect=["", "", None]), \
                    patch.object(env, "attempt") as call, redirect_stdout(StringIO()):
                env.install_tools()
                call.assert_called_once_with(*command)

    def test_ffprobe_missing_and_package_failure_is_reported(self):
        with patch.object(sys, "platform", "darwin"), patch.object(env.shutil, "which", return_value="brew"), \
                patch.object(env, "probe", side_effect=["", None, ""]), \
                patch.object(env.subprocess, "run", side_effect=OSError("denied")) as run, \
                redirect_stdout(StringIO()) as report:
            env.install_tools()
        run.assert_called_once_with(("brew", "install", "ffmpeg"), check=True)
        self.assertIn("denied", report.getvalue())

    def test_complete_environment_is_unchanged(self):
        with patch.object(env, "probe", return_value="\n".join(env.ocr.LANGUAGES)), \
                patch.object(env, "chromium_installed", return_value=True), \
                patch.object(env, "dependency_gaps", return_value=[]), patch.object(env, "attempt") as call:
            env.install_missing()
        call.assert_not_called()

    def test_chromium_and_mlx_only_on_applicable_machines(self):
        for system, cpu in (("linux", "arm64"), ("darwin", "x86_64"), ("darwin", "arm64")):
            with patch.object(sys, "platform", system), patch.object(env.platform, "machine", return_value=cpu), \
                    patch.object(env, "probe", return_value="eng\n"), patch.object(env, "install_languages") as data, \
                    patch.object(env, "chromium_installed", return_value=False), patch.object(env, "attempt") as call, \
                    patch.object(env, "dependency_gaps", return_value=["mlx-audio"]):
                env.install_missing()
                data.assert_called_once()
                call.assert_any_call(sys.executable, "-m", "playwright", "install", "chromium")
                if system == "darwin" and cpu == "arm64":
                    call.assert_called_with(sys.executable, "-m", "pip", "install", "-r",
                                            str(env.ROOT / "requirements-asr-mlx.txt"))
                else:
                    self.assertEqual(call.call_count, 1)

    def test_language_bundle_published_only_after_all_digests_match(self):
        def download(*cmd):
            dest = Path(cmd[cmd.index("--output") + 1])
            dest.write_bytes(dest.stem.encode())
            return True

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"TESSDATA_PREFIX": ""}), \
                patch.object(env.ocr, "TESSDATA", Path(tmp) / "data"), \
                patch.object(env, "attempt", side_effect=download) as call, redirect_stdout(StringIO()):
            env.install_languages()
            self.assertFalse(env.ocr.TESSDATA.exists())
            digests = {k: hashlib.sha256(k.encode()).hexdigest() for k in env.ocr.LANGUAGES}
            with patch.object(env, "DIGESTS", digests):
                env.install_languages()
            self.assertIn(str(env.ocr.TESSDATA), env.ocr.tessdata_options("chi_tra+eng"))
            self.assertEqual(env.ocr.tessdata_options("fra"), [])
            call.reset_mock()
            env.install_languages()
            call.assert_not_called()

    def test_opt_out_preserves_check_only(self):
        with patch.object(sys, "argv", ["install", "--skip-optional"]), patch.object(install, "install") as setup:
            install.main()
        setup.assert_called_once_with(Path.cwd(), None, skip_optional=True)

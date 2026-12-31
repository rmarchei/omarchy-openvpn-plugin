"""Exercise package setup without changing the machine or the running shell."""

from contextlib import contextmanager
import os
from pathlib import Path
import select
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).parents[1]
HELPER = ROOT / "scripts/openvpn-dependencies"


class DependencyTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.log = self.home / "log"
        self.log.touch()
        self.env = {"PATH": f"{self.home}:/usr/bin", "HOME": str(self.home), "XDG_RUNTIME_DIR": str(self.home / "runtime")}
        self.stub(
            "pacman",
            """
            [ "$1" = -T ] || exit 2
            [ -s "$HOME/missing" ] || exit 0
            cat "$HOME/missing"
            exit 127
            """,
        )
        self.stub(
            "omarchy",
            """
            case "$*" in
              "pkg present "*) exit 1 ;;
              "pkg add "*) echo "$*" >> "$HOME/log"; : > "$HOME/missing" ;;
              "restart shell") echo "$*" >> "$HOME/log" ;;
              "plugin "*) exit 0 ;;
              *) exit 2 ;;
            esac
            """,
        )
        self.stub("gum", 'echo "$*" >> "$HOME/log"; exit 1')
        self.stub("busctl", "exit 1")
        self.stub("omarchy-shell", 'echo "$*" >> "$HOME/log"')

    def stub(self, name, body):
        script = self.home / name
        script.write_text("#!/bin/sh\n" + body + "\n")
        script.chmod(0o755)

    def missing(self, *packages):
        (self.home / "missing").write_text("\n".join(packages) + "\n")

    def run_script(self, *args):
        return subprocess.run(args, cwd=self.home, env=self.env, text=True, capture_output=True, check=False, timeout=10)

    def test_check_is_read_only_and_only_lists_known_packages(self):
        self.assertEqual(self.run_script(HELPER, "check").stdout.strip(), "")
        self.missing("networkmanager-vpn-plugin-openvpn", "unrelated", "openvpn")
        result = self.run_script(HELPER, "check")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), "openvpn networkmanager-vpn-plugin-openvpn")
        self.assertEqual(self.log.read_text(), "")
        self.assertFalse((self.home / "runtime").exists())

    def test_alternate_secret_service_and_bundled_plugin_are_accepted(self):
        self.missing("gnome-keyring", "networkmanager-vpn-plugin-openvpn")
        self.stub("busctl", "echo 'org.freedesktop.secrets 42 Keyring'")
        self.stub("omarchy", '[ "$*" = "pkg present networkmanager-openvpn" ]')
        result = self.run_script(HELPER, "check")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), "")

    def test_cancel_stops_before_package_install(self):
        self.missing("openvpn")
        result = self.run_script(HELPER, "setup")
        self.assertEqual(result.returncode, 130)
        self.assertIn("openvpn", result.stdout)
        self.assertIn("confirm --default=false", self.log.read_text())
        self.assertNotIn("pkg add", self.log.read_text())
        self.assertEqual(self.run_script(HELPER, "check").returncode, 0)

    @contextmanager
    def open_setup_prompt(self):
        self.missing("networkmanager-vpn-plugin-openvpn")
        self.stub("gum", 'echo ready >&2; read -r answer; test "$answer" = yes')
        with subprocess.Popen(
            [HELPER, "setup"], cwd=self.home, env=self.env, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as first:
            try:
                self.assertTrue(select.select([first.stderr], [], [], 5)[0])
                self.assertEqual(first.stderr.readline().strip(), "ready")
                yield
            finally:
                first.communicate("yes\n", timeout=5)
        self.assertEqual(first.returncode, 0)

    def test_second_setup_is_blocked_while_first_prompt_is_open(self):
        with self.open_setup_prompt():
            self.assertEqual(self.run_script(HELPER, "check").returncode, 75)
            self.assertEqual(self.run_script(HELPER, "setup").returncode, 130)
            self.assertEqual(self.log.read_text(), "")
        self.assertEqual(self.log.read_text().splitlines(), ["pkg add networkmanager-vpn-plugin-openvpn", "rmarchei.openvpn refresh"])
        self.assertEqual(self.run_script(HELPER, "check").returncode, 0)

    def test_busy_setup_stops_install_and_replace_before_changing_files(self):
        destination = self.home / ".config/omarchy/plugins/rmarchei.openvpn"
        with self.open_setup_prompt():
            fresh = self.run_script(ROOT / "install.sh")
            self.assertEqual(fresh.returncode, 75)
            self.assertIn("Package setup is already in progress.", fresh.stderr)
            self.assertFalse(destination.exists())

            destination.mkdir(parents=True)
            manifest = destination / "manifest.json"
            manifest.write_text("{}")
            replace = self.run_script(ROOT / "install.sh", "--replace")
            self.assertEqual(replace.returncode, 75)
            self.assertEqual(replace.stderr, fresh.stderr)
            self.assertEqual(manifest.read_text(), "{}")
            self.assertEqual(self.log.read_text(), "")

    def test_busy_setup_warns_but_allows_update_and_restart(self):
        self.assertEqual(self.run_script(ROOT / "install.sh").returncode, 0)
        self.log.write_text("")
        with self.open_setup_prompt():
            update = self.run_script(ROOT / "install.sh", "--update", "--restart")
            self.assertEqual(update.returncode, 0)
            self.assertIn("Package setup is already in progress.", update.stderr)
            self.assertEqual(self.log.read_text().splitlines(), ["shell rescanPlugins", "restart shell"])

    def test_setup_prompt_uses_language_and_english_fallback(self):
        self.missing("openvpn")
        installed = self.home / "scripts/openvpn-dependencies"
        installed.parent.mkdir()
        installed.write_bytes(HELPER.read_bytes())
        installed.chmod(0o755)
        catalogs = self.home / "i18n"
        catalogs.mkdir()
        (catalogs / "en.json").write_bytes((ROOT / "i18n/en.json").read_bytes())
        (catalogs / "pt.json").write_text('{"setup.install":"Instalar"}')
        (catalogs / "pt-BR.json").write_text(
            '{"setup.prompt":"Instalar com o Omarchy?", "setup.install":"", "action.cancel":null, "setup.packages":false}'
        )
        self.env["OMARCHY_LANGUAGE_FILE"] = str(self.home / "language")
        (self.home / "language").write_text("pt-BR\n")
        self.assertEqual(self.run_script(installed, "setup").returncode, 130)
        self.assertIn("--affirmative Instalar --negative Cancel Instalar com o Omarchy?", self.log.read_text())

    def test_setup_installs_only_missing_packages_and_refreshes(self):
        self.missing("openvpn")
        self.stub("gum", "exit 0")
        result = self.run_script(HELPER, "setup")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.log.read_text().splitlines(), ["pkg add openvpn", "rmarchei.openvpn refresh"])
        self.assertEqual(self.run_script(HELPER, "check").stdout.strip(), "")

    def test_failed_check_install_or_verification_never_reports_success(self):
        self.missing("openvpn")
        self.stub("gum", "exit 0")
        for install_code in (1, 0):
            self.stub("omarchy", f"exit {install_code}")
            self.assertNotEqual(self.run_script(HELPER, "setup").returncode, 0)
        self.stub("pacman", "exit 1")
        self.assertNotEqual(self.run_script(HELPER, "setup").returncode, 0)
        self.assertEqual(self.log.read_text(), "")

    def test_clone_installs_helper_and_update_only_warns(self):
        self.missing("openvpn")
        result = self.run_script(ROOT / "install.sh")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("pkg add openvpn", self.log.read_text())
        installed = self.home / ".config/omarchy/plugins/rmarchei.openvpn/scripts/openvpn-dependencies"
        self.assertTrue(os.access(installed, os.X_OK))
        english = installed.parents[1] / "i18n/en.json"
        self.assertEqual(english.read_bytes(), (ROOT / "i18n/en.json").read_bytes())
        english.write_text("{}")
        self.missing("openvpn")
        self.log.write_text("")
        result = self.run_script(ROOT / "install.sh", "--update")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("openvpn", result.stdout)
        self.assertNotIn("pkg add", self.log.read_text())
        self.assertEqual(english.read_bytes(), (ROOT / "i18n/en.json").read_bytes())

    def test_update_still_restarts_after_a_failed_package_check(self):
        self.assertEqual(self.run_script(ROOT / "install.sh").returncode, 0)
        self.log.write_text("")
        self.stub("pacman", "exit 1")
        result = self.run_script(ROOT / "install.sh", "--update", "--restart")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Could not check installed packages", result.stderr)
        self.assertEqual(self.log.read_text().splitlines(), ["shell rescanPlugins", "restart shell"])

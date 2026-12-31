"""Unit tests for backend functions; NetworkManager and Secret Service are mocked."""

from importlib.machinery import SourceFileLoader
from importlib.util import find_spec, module_from_spec, spec_from_loader
import io
import json
import os
from pathlib import Path
from subprocess import CompletedProcess
import sys
import tempfile
from threading import Event
import unittest
from unittest.mock import Mock, call, patch

BACKEND = Path(__file__).parents[1] / "scripts" / "openvpn-plugin"
loader = SourceFileLoader("openvpn_plugin", str(BACKEND))
module = module_from_spec(spec_from_loader(loader.name, loader))
# dataclasses resolves annotations through sys.modules.
sys.modules[loader.name] = module
loader.exec_module(module)


def setUpModule():
    # Assertions against English messages must also pass on localized desktops.
    unittest.enterModuleContext(patch.dict(os.environ, {"OMARCHY_LANGUAGE_FILE": os.devnull}))


CLIENT = "client\nremote vpn.example.com 1194\n"
ENCRYPTED_PEM = "-----BEGIN ENCRYPTED PRIVATE KEY-----\nMIIF\n-----END ENCRYPTED PRIVATE KEY-----\n"
PLAIN_PEM = "-----BEGIN PRIVATE KEY-----\nMIIE\n-----END PRIVATE KEY-----\n"


def connection(uuid, name, state="", connection_type="vpn"):
    return {uuid: {"uuid": uuid, "name": name, "type": connection_type, "state": state}}


class TempDirTestCase(unittest.TestCase):
    def setUp(self):
        self._directory = tempfile.TemporaryDirectory()
        self.root = Path(self._directory.name).resolve()

    def tearDown(self):
        self._directory.cleanup()

    def write(self, relative, text=""):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path


class TranslationTests(TempDirTestCase):
    def setUp(self):
        super().setUp()
        self.language = self.write("language", "pt-BR\n")
        self.enterContext(patch.dict(os.environ, {"OMARCHY_LANGUAGE_FILE": str(self.language)}))
        self.enterContext(patch.object(module, "CATALOG_DIR", self.root))
        module.translations.cache_clear()
        self.addCleanup(module.translations.cache_clear)

    def test_regional_translation_and_fallback_per_message(self):
        self.write("en.json", json.dumps({"greeting": "Hello", "fallback": "English", "action": "Open"}))
        self.write("pt.json", json.dumps({"greeting": "Olá", "action": "Abrir"}))
        self.write("pt-BR.json", json.dumps({"greeting": "Oi"}))
        self.assertEqual(module.tr("greeting"), "Oi")
        self.assertEqual(module.tr("action"), "Abrir")
        self.assertEqual(module.tr("fallback"), "English")
        self.assertEqual(module.tr("unknown"), "unknown")

    def test_translated_validation_uses_reordered_placeholders_once(self):
        self.write("pt.json", json.dumps({"error.invalidClient": "Inválido", "error.invalidProfile": "%2 (%1)"}))
        profile = self.write("test%2.ovpn", "remote vpn.example.com\n")
        with self.assertRaises(module.WidgetError) as error:
            module.add_profile_file(profile, self.root / "profiles")
        self.assertEqual(str(error.exception), "Inválido (test%2.ovpn)")


class ParsingTests(unittest.TestCase):
    def test_parse_terse_line_unescapes_colons_and_backslashes(self):
        self.assertEqual(
            module.parse_terse_line(r"uuid:Name\: office:vpn\\type:activated"),
            ["uuid", "Name: office", "vpn\\type", "activated"],
        )

    def test_escape_secret_survives_nmcli_unescaping(self):
        self.assertEqual(module.escape_secret("plain"), "plain")
        self.assertEqual(module.escape_secret(" a\\b "), "\\040a\\134b\\040")
        self.assertEqual(module.escape_secret("tab\there"), "tab\\011here")
        # Octal escapes produce single bytes, so non-ASCII text must pass through untouched (the no-break spaces are deliberate).
        self.assertEqual(module.escape_secret("pässwörd "), "pässwörd ")  # noqa: RUF001

    def test_vpn_data_parsing_unescapes_values(self):
        output = (
            "ca = /home/u/.local/share/networkmanagement/certificates/nm-openvpn/.office-12345678-ca.pem, "
            "connection-type = tls, remote = a\\:1194\n"
        )
        with patch.object(module, "run") as run:
            run.return_value.stdout = output
            self.assertEqual(
                module.nm_vpn_data("uuid"),
                {
                    "ca": "/home/u/.local/share/networkmanagement/certificates/nm-openvpn/.office-12345678-ca.pem",
                    "connection-type": "tls",
                    "remote": "a:1194",
                },
            )


class InspectConfigTests(TempDirTestCase):
    def test_password_profile(self):
        info = module.inspect_config(self.write("p.ovpn", CLIENT + "auth-user-pass\n<ca>\nX\n</ca>\n"))
        self.assertEqual(info.auth, "password")
        self.assertEqual(info.required_secrets, ["username", "password"])
        self.assertTrue(info.inline)
        self.assertEqual(info.problems, [])

    def test_certificate_with_plain_key_needs_no_secrets(self):
        self.write("certs/client.crt", "CERT")
        self.write("certs/client.key", PLAIN_PEM)
        info = module.inspect_config(self.write("c.ovpn", CLIENT + "cert certs/client.crt\nkey certs/client.key\n"))
        self.assertEqual(info.auth, "certificate")
        self.assertEqual(info.required_secrets, [])
        self.assertFalse(info.inline)

    def test_encrypted_key_file_needs_passphrase(self):
        self.write("client.key", ENCRYPTED_PEM)
        info = module.inspect_config(self.write("c.ovpn", CLIENT + "cert [inline]\nkey 'client.key'\n<cert>\nC\n</cert>\n"))
        self.assertTrue(info.key_encrypted)
        self.assertEqual(info.required_secrets, ["cert-pass"])

    def test_legacy_encrypted_inline_key(self):
        key = "-----BEGIN RSA PRIVATE KEY-----\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES\n-----END RSA PRIVATE KEY-----"
        info = module.inspect_config(self.write("c.ovpn", f"{CLIENT}<cert>\nC\n</cert>\n<key>\n{key}\n</key>\n"))
        self.assertTrue(info.key_encrypted)

    def test_certificate_and_password_with_pkcs12(self):
        self.write("bundle.p12", "P12")
        info = module.inspect_config(self.write("both.ovpn", CLIENT + "--auth-user-pass\npkcs12 bundle.p12\n"))
        self.assertEqual(info.auth, "password-certificate")
        self.assertTrue(info.pkcs12)
        self.assertEqual(info.required_secrets, ["username", "password", "cert-pass"])

    def test_reports_missing_files_and_non_client_configs(self):
        info = module.inspect_config(self.write("bad.conf", "# server\n;remote ignored\nca missing-ca.crt\n"))
        self.assertEqual(
            info.problems,
            ["Missing ca file: missing-ca.crt", "Not an OpenVPN client configuration", "No remote server defined"],
        )

    def test_remote_inside_connection_block(self):
        info = module.inspect_config(self.write("c.ovpn", "client\n<connection>\nremote a 1194 udp\n</connection>\n"))
        self.assertTrue(info.remote)


class DiscoveryTests(TempDirTestCase):
    def test_discover_scans_one_folder_deep_and_skips_hidden(self):
        self.write("Zurich.ovpn")
        self.write("amsterdam.conf")
        self.write("ignore.txt")
        self.write(".hidden.ovpn")
        self.write("office/client.ovpn")
        self.write("office/nested/too-deep.ovpn")
        self.write(".secret/hidden.ovpn")
        self.assertEqual(
            [str(item.relative_to(self.root)) for item in module.discover(self.root)],
            ["amsterdam.conf", "office/client.ovpn", "Zurich.ovpn"],
        )

    def test_generic_file_names_use_their_folder_name(self):
        self.assertEqual(module.default_name(self.root / "office" / "client.ovpn", self.root), "office")
        self.assertEqual(module.default_name(self.root / "client.ovpn", self.root), "client")
        self.assertEqual(module.default_name(self.root / "office" / "berlin.ovpn", self.root), "berlin")

    def run_list(self, directory):
        with (
            patch.object(module, "load_state", return_value={}),
            patch.object(module, "nm_connections", return_value={}),
            patch.object(module, "stored_secret_index", return_value={}),
            patch("sys.stdout", io.StringIO()) as output,
            self.assertRaises(SystemExit),
        ):
            module.command_list(type("Args", (), {"config_dir": str(directory)})())
        return json.loads(output.getvalue())

    def test_list_creates_a_missing_directory_privately(self):
        target = self.root / "config" / "openvpn"
        for _attempt in range(2):
            self.assertEqual(self.run_list(target)["profiles"], [])
        self.assertEqual(target.stat().st_mode & 0o777, 0o700)

    def test_list_refuses_a_file_where_the_directory_should_be(self):
        target = self.write("openvpn")
        with self.assertRaisesRegex(module.WidgetError, "is not a directory"):
            module.command_list(type("Args", (), {"config_dir": str(target)})())

    def test_list_makes_profiles_and_their_files_owner_only(self):
        profiles = self.root / "profiles"
        key = self.write("profiles/office/certs/client.key", PLAIN_PEM)
        notes = self.write("profiles/office/notes.txt", "keep my mode")
        outside = self.write("shared-ca.crt", "CA")
        profile = self.write("profiles/office/client.ovpn", CLIENT + f"key certs/client.key\nca {outside}\n")
        flat = self.write("profiles/home.ovpn", CLIENT)
        (profiles / "link.ovpn").symlink_to(outside)
        for path, mode in (
            (profiles, 0o755),
            (profiles / "office", 0o755),
            (key.parent, 0o755),
            (key, 0o644),
            (notes, 0o644),
            (outside, 0o644),
            (profile, 0o755),
            (flat, 0o664),
        ):
            path.chmod(mode)

        self.run_list(profiles)

        def mode(path):
            return path.stat().st_mode & 0o777

        self.assertEqual(
            [mode(path) for path in (profiles, profiles / "office", key.parent, key, profile, flat)],
            [0o700, 0o700, 0o700, 0o600, 0o700, 0o600],
        )
        # Unreferenced files, files outside the directory and symlink targets keep their modes.
        self.assertEqual([mode(notes), mode(outside)], [0o644, 0o644])

    def test_config_key_is_stable(self):
        path = self.write("vpn.ovpn")
        self.assertEqual(module.config_key(path), module.config_key(path.resolve()))
        self.assertEqual(len(module.config_key(path)), 64)

    def test_list_reports_auth_and_secret_state(self):
        self.write("home.ovpn", CLIENT + "auth-user-pass\n")
        office = self.write("office/client.ovpn", CLIENT + "<cert>\nC\n</cert>\n<key>\n" + ENCRYPTED_PEM + "</key>\n")
        state = {str(office): {"uuid": "office-uuid", "blobs": ["/x"]}}
        secrets = {"username": set(), "password": set(), "cert-pass": {module.config_key(office)}}
        output = io.StringIO()

        with (
            patch.object(module, "load_state", return_value=state),
            patch.object(module, "nm_connections", return_value=connection("office-uuid", "OpenVPN · office", "activated")),
            patch.object(module, "stored_secret_index", return_value=secrets),
            patch.object(module, "interface_addresses", return_value={"10.8.0.2": "tun0"}) as addresses,
            patch.object(module, "connection_details", return_value={"device": "tun0"}) as details,
            patch.object(module, "save_state") as save_state,
            patch("sys.stdout", output),
            self.assertRaises(SystemExit),
        ):
            module.command_list(type("Args", (), {"config_dir": str(self.root)})())

        profiles = json.loads(output.getvalue())["profiles"]
        self.assertEqual([profile["name"] for profile in profiles], ["home", "office"])
        home, office_profile = profiles
        self.assertEqual((home["auth"], home["hasSecrets"], home["active"]), ("password", False, False))
        self.assertEqual(office_profile["relativePath"], "office/client.ovpn")
        self.assertEqual(office_profile["requiredSecrets"], ["cert-pass"])
        self.assertTrue(office_profile["hasSecrets"])
        self.assertTrue(office_profile["active"])
        # Live details are gathered for connected profiles only, with one address lookup.
        self.assertEqual((home["details"], office_profile["details"]), (None, {"device": "tun0"}))
        details.assert_called_once_with("office-uuid", {"10.8.0.2": "tun0"})
        addresses.assert_called_once_with()
        save_state.assert_not_called()


class ProfileOptionTests(TempDirTestCase):
    def setUp(self):
        super().setUp()
        self.path = self.write("profiles/work.ovpn", CLIENT)
        self.enterContext(patch.object(module, "STATE_DIR", self.root / "state"))
        self.enterContext(patch.object(module, "STATE_FILE", self.root / "state/profiles.json"))
        self.run_command = self.enterContext(patch.object(module, "run"))

    def save(self, changes):
        args = module.parser().parse_args(["save-options", "--config", str(self.path)])
        with (
            patch("sys.stdin", io.StringIO(json.dumps(changes))),
            patch("sys.stdout", io.StringIO()) as output,
            self.assertRaises(SystemExit),
        ):
            args.handler(args)
        return json.loads(output.getvalue())["options"]

    def test_save_and_clear_independent_choices_before_import(self):
        self.assertEqual(self.save({"splitTunnel": True}), {"splitTunnel": True})
        self.assertEqual(self.save({"autoReconnect": False}), {"splitTunnel": True, "autoReconnect": False})
        self.assertEqual(self.save({"splitTunnel": None}), {"autoReconnect": False})
        self.assertEqual(module.load_state(), {str(self.path): {"options": {"autoReconnect": False}}})
        self.assertEqual(self.save({"autoReconnect": None}), {})
        self.assertEqual(module.load_state(), {})
        self.run_command.assert_not_called()

    def test_changing_options_preserves_connection_and_other_profiles(self):
        record = {"uuid": "u1", "name": "Office", "blobs": ["ca.pem"], "splitTunnel": True}
        other = {"uuid": "u2", "options": {"autoReconnect": True}}
        module.save_state({str(self.path): record, "other": other})
        self.save({"splitTunnel": False})
        self.assertEqual(module.load_state(), {str(self.path): {**record, "options": {"splitTunnel": False}}, "other": other})
        self.save({"splitTunnel": None})
        self.assertEqual(module.load_state(), {str(self.path): record, "other": other})
        self.run_command.assert_not_called()

    def test_invalid_changes_are_rejected_as_a_whole(self):
        for changes in ({}, {"autoReconnect": 0}, {"splitTunnel": "false"}, {"splitTunnel": True, "uuid": None}):
            with self.subTest(changes=changes), self.assertRaises(module.WidgetError):
                self.save(changes)
        self.assertFalse(module.STATE_FILE.exists())

    def test_list_retains_choices_when_networkmanager_connection_disappears(self):
        options = {"autoReconnect": False}
        module.save_state({str(self.path): {"uuid": "gone", "splitTunnel": True, "options": options}})
        args = module.parser().parse_args(["list", "--config-dir", str(self.path.parent)])
        with (
            patch.object(module, "nm_connections", return_value={}),
            patch.object(module, "stored_secret_index", return_value={}),
            patch("sys.stdout", io.StringIO()) as output,
            self.assertRaises(SystemExit),
        ):
            args.handler(args)
        profile = json.loads(output.getvalue())["profiles"][0]
        self.assertFalse(profile["imported"])
        self.assertEqual(profile["options"], options)
        self.assertEqual(module.load_state(), {str(self.path): {"options": options}})


class ImportTests(TempDirTestCase):
    def test_hash_tracks_profile_bytes_and_binary_references_without_using_timestamps(self):
        key = self.write("office/client key.p12")
        key.write_bytes(b"\x00\xff\x01")
        ca = self.write("shared.crt", "old")
        path = self.write("office/client.conf", CLIENT + f'pkcs12 "client key.p12"\nca "{ca}"\n')
        original = module.source_hash(path)
        path.touch()
        key.touch()
        self.assertEqual(module.source_hash(path), original)
        for item, new in ((path, b"remote vpn.example.com 443\n"), (key, b"\x00\xfe\x01"), (ca, b"new")):
            with self.subTest(file=item.name):
                old = item.read_bytes()
                before = item.stat()
                item.write_bytes(new)
                os.utime(item, ns=(before.st_atime_ns, before.st_mtime_ns))
                self.assertNotEqual(module.source_hash(path), original)
                item.write_bytes(old)
        key.unlink()
        with self.assertRaises(module.WidgetError):
            module.source_hash(path)

    def test_existing_import_is_refreshed_once_per_change_and_keeps_settings(self):
        ca = self.write("ca.crt", "v1")
        path = self.write("office.ovpn", CLIENT + "ca ca.crt\n")
        record = {"uuid": "u1", "name": "Office", "options": {"autoReconnect": False}, "splitTunnel": True}
        state = {str(path): record}  # Legacy import with no hash.

        def verify_refresh(count):
            expected = {**record, "sourceHash": module.source_hash(path), "blobs": []}
            for _attempt in range(2):
                result = module.ensure_imported(path, state, module.inspect_config(path), "office")
                self.assertEqual(result, expected)
            self.assertEqual(update.call_count, count)
            self.assertEqual(save.call_count, count)

        with (
            patch.object(module, "nm_connections", return_value=connection("u1", "Office")),
            patch.object(module, "reimport_profile", return_value=[]) as update,
            patch.object(module, "save_state") as save,
            patch.object(module, "run") as run,
        ):
            verify_refresh(1)
            ca.write_text("v2")
            verify_refresh(2)
            path.write_text(CLIENT + "ca ca.crt\ncipher AES-256-GCM\n")
            verify_refresh(3)
        run.assert_not_called()

    @unittest.skipUnless(find_spec("gi"), "python-gobject not installed")
    def test_libnm_reimports_openvpn_settings_offline(self):
        import gi

        try:
            gi.require_version("NM", "1.0")
            from gi.repository import NM, GLib
        except (ImportError, ValueError):
            self.skipTest("libnm not installed")
        plugin = NM.VpnPluginInfo.list_find_by_service(NM.VpnPluginInfo.list_load(), module.OPENVPN_SERVICE)
        if not plugin:
            self.skipTest("NetworkManager OpenVPN importer unavailable")

        self.write("ca.crt", "test")
        path = self.write("work.ovpn", CLIENT + "ca ca.crt\nauth-user-pass\n")
        original = plugin.load_editor_plugin().import_(str(path))
        original.normalize()
        original.get_setting_connection().props.id = "Work VPN"
        original.get_setting_vpn().props.persistent = True
        original.get_setting_ip4_config().props.never_default = True
        old = {"uuid": original.get_uuid()}
        updates = []

        # Capture the Update2 request without contacting a running system bus.
        def update(settings, flags, args, _cancel, done):
            updates.append((settings.unpack(), flags, args.unpack()))
            GLib.idle_add(done, original, "accepted")

        original.get_version_id = lambda: 7
        original.update2 = update
        original.update2_finish = lambda result: self.assertEqual(result, "accepted")
        path.write_text(path.read_text().replace("1194", "443") + "route 10.1.0.0 255.255.0.0\n")
        with patch.object(NM.Client, "new") as client:
            client.return_value.get_connection_by_uuid.return_value = original
            module.reimport_profile(path, module.inspect_config(path), old, module.source_hash(path))
            client.return_value.get_connection_by_uuid.assert_called_once_with(old["uuid"])
        settings, flags, args = updates[0]
        self.assertEqual(flags, NM.SettingsUpdate2Flags.TO_DISK)
        self.assertEqual(args, {"version-id": 7})
        self.assertEqual(settings["connection"]["uuid"], old["uuid"])
        self.assertEqual(settings["connection"]["id"], "Work VPN")
        self.assertEqual(settings["vpn"]["data"]["remote"], "vpn.example.com:443")
        self.assertNotIn("secrets", settings["vpn"])
        self.assertTrue(settings["vpn"]["persistent"])
        self.assertTrue(settings["ipv4"]["never-default"])
        self.assertEqual(settings["ipv4"]["route-data"][0]["dest"], "10.1.0.0")

    def test_removed_routes_are_cleared_even_if_the_importer_omits_a_family(self):
        imported, updated = Mock(), Mock()
        imported.get_setting_ip4_config.return_value = None
        imported.get_setting_ip6_config.return_value = None
        for previous in (True, ["ipv4", "ipv6"]):
            with self.subTest(previous=previous):
                updated.reset_mock()
                module.update_routes(imported, updated, module.ConfigInfo(), {"sourceRoutes": previous})
                updated.get_setting_ip4_config().clear_routes.assert_called_once_with()
                updated.get_setting_ip6_config().clear_routes.assert_called_once_with()

    def test_removing_ipv6_routes_preserves_the_new_ipv4_routes(self):
        path = self.write("office.ovpn", CLIENT + "route 10.1.0.0 255.255.0.0\n")
        imported, updated = Mock(), Mock()
        imported.get_setting_ip4_config().props.routes = ["10.1.0.0/16"]
        imported.get_setting_ip6_config.return_value = None
        module.update_routes(imported, updated, module.inspect_config(path), {"sourceRoutes": ["ipv4", "ipv6"]})
        self.assertEqual(updated.get_setting_ip4_config().props.routes, ["10.1.0.0/16"])
        updated.get_setting_ip6_config().clear_routes.assert_called_once_with()
        updated.reset_mock()
        module.update_routes(imported, updated, module.inspect_config(path), {"sourceRoutes": ["ipv4"]})
        updated.get_setting_ip6_config().clear_routes.assert_not_called()

    def test_route_families_saved_and_removed_only_after_reimport(self):
        path = self.write("office.ovpn", CLIENT + "--route-ipv6 fd00::/64\n")
        state = {str(path): {"uuid": "u1"}}
        with (
            patch.object(module, "nm_connections", return_value=connection("u1", "Office")),
            patch.object(module, "reimport_profile", return_value=[]) as update,
            patch.object(module, "save_state"),
        ):
            module.ensure_imported(path, state, module.inspect_config(path), "office")
            self.assertEqual(state[str(path)]["sourceRoutes"], ["ipv6"])
            path.write_text(CLIENT)
            module.ensure_imported(path, state, module.inspect_config(path), "office")
            self.assertEqual(update.call_args.args[2]["sourceRoutes"], ["ipv6"])
            self.assertNotIn("sourceRoutes", state[str(path)])

    def test_new_ip_settings_always_have_a_method(self):
        imported, updated = Mock(), Mock()
        updated.get_setting_ip6_config.return_value = None
        setting = imported.get_setting_ip6_config().duplicate()
        setting.get_method.return_value = None
        module.update_routes(imported, updated, module.ConfigInfo(route_families={"ipv6"}), {})
        self.assertEqual(setting.props.method, "auto")
        updated.add_setting.assert_called_once_with(setting)

    @unittest.skipUnless(find_spec("gi"), "python-gobject not installed")
    def test_reimport_reports_libnm_initialization_errors_with_the_filename(self):
        import gi

        try:
            gi.require_version("NM", "1.0")
            from gi.repository import NM, GLib
        except (ImportError, ValueError):
            self.skipTest("libnm not installed")
        path = self.write("office.ovpn", CLIENT)
        for failing in ("plugins", "client"):
            with (
                self.subTest(failing=failing),
                patch.object(NM.VpnPluginInfo, "list_load") as plugins,
                patch.object(NM.VpnPluginInfo, "list_find_by_service"),
                patch.object(NM.Client, "new") as client,
            ):
                method = plugins if failing == "plugins" else client
                method.side_effect = GLib.Error("offline")
                with self.assertRaisesRegex(module.WidgetError, r"Could not update office\.ovpn\. offline"):
                    module.reimport_profile(path, module.inspect_config(path), {"uuid": "u1"}, module.source_hash(path))

    def test_failed_update_keeps_old_files_and_retries_before_connecting(self):
        path = self.write("office.ovpn", CLIENT)
        prefix = module.import_alias(path).stem
        old = self.write(f"certs/{prefix}-ca.pem", "old")
        new = self.write(f"certs/{prefix}-new-ca.pem", "new")
        record = {"uuid": "u1", "sourceHash": "stale", "blobs": [str(old)]}
        state = {str(path): record.copy()}
        args = module.parser().parse_args(["connect", "--config", str(path)])
        with (
            patch.object(module, "load_state", return_value=state),
            patch.object(module, "nm_connections", return_value=connection("u1", "Office")),
            patch.object(module, "reimport_profile", side_effect=[module.WidgetError("rejected"), [str(new)]]),
            patch.object(module, "save_state") as save,
            patch.object(module, "run") as run,
        ):
            with self.assertRaisesRegex(module.WidgetError, "rejected"):
                module.command_connect(args)
            self.assertEqual(state[str(path)], record)
            self.assertTrue(old.exists())
            save.assert_not_called()
            run.assert_not_called()
            with patch("sys.stdout", io.StringIO()), self.assertRaises(SystemExit):
                module.command_connect(args)
            save.assert_called_once_with(state)
            run.assert_called_once_with(["nmcli", "connection", "up", "uuid", "u1"])
        self.assertFalse(old.exists())
        self.assertTrue(new.exists())
        self.assertEqual(state[str(path)]["sourceHash"], module.source_hash(path))

    def test_active_import_is_never_replaced(self):
        path = self.write("office.ovpn", CLIENT)
        with (
            patch.object(module, "nm_connections", return_value=connection("u1", "Office", "activated")),
            patch.object(module, "reimport_profile") as update,
            self.assertRaisesRegex(module.WidgetError, "Disconnect"),
        ):
            module.ensure_imported(path, {str(path): {"uuid": "u1"}}, module.inspect_config(path), "office")
        update.assert_not_called()

    def test_staged_inline_files_have_a_separate_basename_even_on_failure(self):
        path = self.write("office/client.ovpn", CLIENT + "<ca>\nexample\n</ca>\n")
        info = module.inspect_config(path)
        first = module.import_alias(path)
        with self.assertRaisesRegex(module.WidgetError, "failed"), module.import_source(path, info) as staged:
            self.assertNotEqual(staged, first)
            self.assertEqual(staged.resolve(), path)
            raise module.WidgetError("failed")
        self.assertFalse(staged.is_symlink())
        first.write_text("unrelated file")
        with module.import_source(path, info) as fresh:
            self.assertNotEqual(fresh, staged)
            self.assertEqual(fresh.resolve(), path)
        self.assertEqual(first.read_text(), "unrelated file")

    def test_import_keeps_name_and_options_assigned_before_first_connection(self):
        path = self.write("office.ovpn", CLIENT)
        settings = {"name": "Main office", "options": {"splitTunnel": True, "autoReconnect": False}}
        state = {str(path): settings}
        imported = connection("vpn-uuid", "office")

        with (
            patch.object(module, "nm_connections", side_effect=[{}, {}, imported]),
            patch.object(module, "run") as run,
            patch.object(module, "save_state") as save_state,
        ):
            record = module.ensure_imported(path, state, module.inspect_config(path), "office")

        self.assertEqual(record, {**settings, "uuid": "vpn-uuid", "blobs": [], "sourceHash": module.source_hash(path)})
        self.assertEqual(
            run.call_args_list,
            [
                call(["nmcli", "connection", "import", "type", "openvpn", "file", str(path)]),
                call(["nmcli", "connection", "modify", "uuid", "vpn-uuid", "connection.id", "Main office"]),
            ],
        )
        save_state.assert_called_once_with(state)

    def test_inline_profiles_import_through_a_unique_link(self):
        path = self.write("office/client.ovpn", CLIENT + "<key>\n" + PLAIN_PEM + "</key>\n")
        stale = module.import_alias(path)
        stale.symlink_to(path.name)
        seen = {}

        def fake_run(command, **_kwargs):
            if command[:3] == ["nmcli", "connection", "import"]:
                source = Path(command[-1])
                seen["source"] = source
                seen["target"] = source.resolve()
                seen["blob"] = f"/home/u/.local/share/networkmanagement/certificates/nm-openvpn/{source.stem}-key.pem"
            return type("Result", (), {"stdout": "", "returncode": 0})()

        with (
            patch.object(module, "nm_connections", side_effect=[{}, connection("u1", "x")]),
            patch.object(module, "nm_vpn_data", side_effect=lambda _: {"key": seen["blob"], "ca": "/etc/ssl/shared-ca.pem"}),
            patch.object(module, "run", side_effect=fake_run),
        ):
            uuid, blobs = module.import_profile(path, module.inspect_config(path))

        self.assertEqual(uuid, "u1")
        self.assertNotEqual(seen["source"], stale)
        self.assertEqual(stale.readlink(), Path(path.name))
        self.assertEqual(seen["target"], path)
        self.assertEqual(blobs, [seen["blob"]])
        self.assertFalse(seen["source"].is_symlink())

    def test_blob_cleanup_only_removes_files_written_for_this_profile(self):
        path = self.write("office/client.ovpn", CLIENT)
        prefix = module.import_alias(path).stem
        own = self.write(f"certs/{prefix}-key.pem", "KEY")
        foreign = self.write("certs/client-key.pem", "KEY")
        module.remove_blobs({"blobs": [str(own), str(foreign)]}, path)
        self.assertFalse(own.exists())
        self.assertTrue(foreign.exists())


class ConnectTests(TempDirTestCase):
    def imported(self, path, uuid="u1", **fields):
        return {"uuid": uuid, "sourceHash": module.source_hash(path), **fields}

    def connect(self, path, state, secrets, *options, persistent="no"):
        written = {}

        def fake_run(command, **_kwargs):
            if "passwd-file" in command:
                written["lines"] = Path(command[command.index("passwd-file") + 1]).read_text()
            return CompletedProcess(command, 0, stdout=persistent + "\n" if "--get-values" in command else "")

        args = module.parser().parse_args(["connect", "--config", str(path), "--config-dir", str(self.root), *options])
        with (
            patch.object(module, "secret_lookup", side_effect=lambda _path, name: secrets.get(name, "")),
            patch.object(module, "load_state", return_value=state),
            patch.object(module, "save_state", side_effect=lambda saved: written.setdefault("states", []).append(json.dumps(saved))),
            patch.object(
                module, "nm_connections", return_value={**connection("u1", "OpenVPN · c"), **connection("u2", "Other", "activated")}
            ),
            patch.object(module, "run", side_effect=fake_run) as run,
            patch("sys.stdout", io.StringIO()) as output,
            self.assertRaises(SystemExit),
        ):
            module.command_connect(args)
        return run, written, json.loads(output.getvalue())

    def test_certificate_without_secrets_connects_without_passwd_file(self):
        path = self.write("c.ovpn", CLIENT + "<cert>\nC\n</cert>\n<key>\n" + PLAIN_PEM + "</key>\n")
        run, written, result = self.connect(path, {str(path): self.imported(path)}, {})
        self.assertTrue(result["ok"])
        self.assertEqual(run.call_args_list, [call(["nmcli", "connection", "up", "uuid", "u1"])])
        self.assertEqual(written, {})

    def test_password_and_passphrase_are_passed_through_passwd_file(self):
        path = self.write("c.ovpn", CLIENT + "auth-user-pass\n<cert>\nC\n</cert>\n<key>\n" + ENCRYPTED_PEM + "</key>\n")
        secrets = {"username": "alice", "password": "p w\\", "cert-pass": "key pass"}
        run, written, result = self.connect(path, {str(path): self.imported(path)}, secrets)
        self.assertTrue(result["ok"])
        self.assertEqual(written["lines"], "vpn.secrets.password:p\\040w\\134\nvpn.secrets.cert-pass:key\\040pass\n")
        commands = [entry.args[0] for entry in run.call_args_list]
        self.assertEqual(commands[0][:6], ["nmcli", "connection", "modify", "--temporary", "uuid", "u1"])
        self.assertEqual(commands[0][6:], ["vpn.user-name", "alice", "+vpn.data", "password-flags=2, cert-pass-flags=2"])
        self.assertEqual(commands[-1], ["nmcli", "connection", "modify", "uuid", "u1", "vpn.user-name", ""])

    def test_auto_reconnect_is_enabled_by_default_in_the_widget(self):
        widget = json.loads((BACKEND.parents[1] / "manifest.json").read_text())["barWidget"]
        setting = next(item for item in widget["schema"] if item["key"] == "autoReconnect")
        self.assertIs(widget["defaults"]["autoReconnect"], True)
        self.assertIs(setting["defaultValue"], True)

    def test_profile_choices_override_both_widget_defaults_independently(self):
        work = self.write("work.ovpn", CLIENT)
        travel = self.write("travel.ovpn", CLIENT)
        state = {
            str(work): self.imported(work, options={"splitTunnel": True, "autoReconnect": False}),
            str(travel): self.imported(travel, uuid="u2", options={"splitTunnel": False, "autoReconnect": True}),
        }
        run, _, _ = self.connect(work, state, {}, "--auto-reconnect")
        self.assertEqual(
            run.call_args_list,
            [
                call(["nmcli", "connection", "modify", "uuid", "u1", "ipv4.never-default", "yes", "ipv6.never-default", "yes"]),
                call(["nmcli", "connection", "up", "uuid", "u1"]),
            ],
        )
        run, _, _ = self.connect(travel, state, {}, "--split-tunnel")
        self.assertEqual(
            run.call_args_list,
            [
                call(["env", "LC_ALL=C", "nmcli", "--get-values", "vpn.persistent", "connection", "show", "uuid", "u2"]),
                call(["nmcli", "connection", "modify", "--temporary", "uuid", "u2", "vpn.persistent", "yes"]),
                call(["nmcli", "connection", "up", "uuid", "u2"]),
                call(["nmcli", "connection", "modify", "uuid", "u2", "vpn.persistent", "no"], check=True),
            ],
        )

    def test_inherited_option_tracks_the_widget_while_an_override_stays_fixed(self):
        path = self.write("office.ovpn", CLIENT)
        state = {str(path): self.imported(path, options={"autoReconnect": False})}
        run, _, _ = self.connect(path, state, {}, "--auto-reconnect", "--split-tunnel")
        self.assertEqual(run.call_args_list[0].args[0][-4:], ["ipv4.never-default", "yes", "ipv6.never-default", "yes"])
        run, _, _ = self.connect(path, state, {}, "--auto-reconnect")
        self.assertEqual(run.call_args_list[0].args[0][-4:], ["ipv4.never-default", "no", "ipv6.never-default", "no"])
        self.assertEqual(state[str(path)], self.imported(path, options={"autoReconnect": False}))

    def test_auto_reconnect_applies_only_to_the_active_session(self):
        path = self.write("c.ovpn", CLIENT)
        run, written, result = self.connect(path, {str(path): self.imported(path)}, {}, "--auto-reconnect")
        self.assertTrue(result["ok"])
        self.assertEqual(
            run.call_args_list,
            [
                call(["env", "LC_ALL=C", "nmcli", "--get-values", "vpn.persistent", "connection", "show", "uuid", "u1"]),
                call(["nmcli", "connection", "modify", "--temporary", "uuid", "u1", "vpn.persistent", "yes"]),
                call(["nmcli", "connection", "up", "uuid", "u1"]),
                call(["nmcli", "connection", "modify", "uuid", "u1", "vpn.persistent", "no"], check=True),
            ],
        )
        self.assertEqual(written, {})

    def test_auto_reconnect_preserves_a_manually_persistent_profile(self):
        path = self.write("c.ovpn", CLIENT)
        run, _written, _result = self.connect(path, {str(path): self.imported(path)}, {}, "--auto-reconnect", persistent="yes")
        self.assertEqual(len(run.call_args_list), 2)
        self.assertEqual(run.call_args_list[-1], call(["nmcli", "connection", "up", "uuid", "u1"]))

    def test_early_cancel_does_not_disconnect_other_profiles(self):
        path = self.write("c.ovpn", CLIENT)
        state = {str(path): self.imported(path), "other": {"uuid": "u2"}}
        with patch.object(module, "cancel_requested", return_value=True), patch.object(module, "ensure_imported") as ensure:
            run, _, result = self.connect(path, state, {}, "--cancellable", "--exclusive")
        self.assertTrue(result["cancelled"])
        ensure.assert_not_called()
        run.assert_not_called()

    def test_cancel_during_keyring_unlock_stops_before_import_or_more_prompts(self):
        path = self.write("office.ovpn", CLIENT + "auth-user-pass\n")
        args = module.parser().parse_args(["connect", "--config", str(path), "--cancellable"])
        with (
            patch.object(module, "secret_lookup", return_value="") as lookup,
            patch.object(module, "cancel_requested", side_effect=lambda: lookup.called),
            patch.object(module, "load_state", return_value={str(path): {"name": "Office"}}),
            patch.object(module, "ensure_imported") as ensure,
            patch("sys.stdout", io.StringIO()) as output,
            self.assertRaises(SystemExit),
        ):
            module.command_connect(args)
        lookup.assert_called_once_with(path, "username")
        ensure.assert_not_called()
        self.assertTrue(json.loads(output.getvalue())["cancelled"])

    def test_cancel_only_reports_a_failed_down_if_the_profile_is_still_up(self):
        def fake_run(command, *, check=True):
            if "up" in command:
                started.set()
                if not stopping.wait(3):
                    raise AssertionError("Cancellation was never sent")
                raise module.WidgetError("Activation timed out")
            self.assertEqual(command, ["nmcli", "connection", "down", "uuid", "u1"])
            stopping.set()
            self.assertFalse(check)
            return CompletedProcess(command, 1, stderr="Cannot disconnect")

        for still_up in (False, True):
            started, stopping = Event(), Event()
            active = connection("u1", "Office", "activating")
            with (
                self.subTest(still_up=still_up),
                patch.object(module, "run", side_effect=fake_run),
                patch.object(module, "cancel_requested", side_effect=started.is_set),
                patch.object(module, "nm_connections", side_effect=[active, active if still_up else {}]),
            ):
                if still_up:
                    with self.assertRaisesRegex(module.WidgetError, "Cannot disconnect"):
                        module.activate_cancellable(["up"], "u1")
                else:
                    self.assertFalse(module.activate_cancellable(["up"], "u1"))
                self.assertTrue(stopping.is_set())

    def test_cancel_during_activation_uses_same_uuid_and_cleans_up(self):
        path = self.write("c.ovpn", CLIENT + "auth-user-pass\n")
        args = module.parser().parse_args(["connect", "--config", str(path), "--cancellable", "--auto-reconnect"])
        started, stopped = Event(), Event()
        passwords = []

        def fake_run(command, **_kwargs):
            if "up" in command:
                passwords.append(Path(command[-1]))
                started.set()
                if not stopped.wait(4):
                    raise AssertionError("nmcli up did not receive a matching down")
                raise module.WidgetError("Activation failed because of cancellation")
            if "down" in command:
                self.assertEqual(command, ["nmcli", "connection", "down", "uuid", "u1"])
                self.assertTrue(passwords[0].exists())
                stopped.set()
            return CompletedProcess(command, 0, stdout="no\n")

        inactive = connection("u1", "Example")
        activating = connection("u1", "Example", "activating")
        with (
            patch.object(module, "secret_lookup", side_effect=["alice", "password"]),
            patch.object(module, "load_state", return_value={str(path): self.imported(path)}),
            patch.object(module, "nm_connections", side_effect=[inactive, inactive, activating]),
            patch.object(module, "run", side_effect=fake_run) as run,
            patch.object(module, "cancel_requested", side_effect=started.is_set),
            patch("sys.stdout", io.StringIO()) as output,
            self.assertRaises(SystemExit),
        ):
            module.command_connect(args)
        self.assertTrue(stopped.is_set())
        self.assertTrue(json.loads(output.getvalue())["cancelled"])
        self.assertFalse(passwords[0].exists())
        restore = ["nmcli", "connection", "modify", "uuid", "u1", "vpn.persistent", "no", "vpn.user-name", ""]
        self.assertEqual(run.call_args.args[0], restore)

    def test_cancellable_activation_preserves_success_and_failure(self):
        with patch.object(module, "cancel_requested", return_value=False), patch.object(module, "run") as run:
            self.assertTrue(module.activate_cancellable(["up"], "u1"))
            run.side_effect = module.WidgetError("bad credentials")
            with self.assertRaisesRegex(module.WidgetError, "bad credentials"):
                module.activate_cancellable(["up"], "u1")

    def test_failed_activation_restores_persistence_and_clears_credentials(self):
        path = self.write("c.ovpn", CLIENT + "auth-user-pass\n")
        args = module.parser().parse_args(["connect", "--config", str(path), "--auto-reconnect", "--split-tunnel"])
        with (
            patch.object(module, "secret_lookup", side_effect=["alice", "password"]),
            patch.object(module, "load_state", return_value={str(path): self.imported(path)}),
            patch.object(module, "save_state") as save_state,
            patch.object(module, "nm_connections", return_value=connection("u1", "OpenVPN · c")),
            patch.object(
                module, "run", side_effect=[CompletedProcess([], 0, stdout="no\n"), None, module.WidgetError("failed"), None]
            ) as run,
            self.assertRaisesRegex(module.WidgetError, "failed"),
        ):
            module.command_connect(args)
        commands = [entry.args[0] for entry in run.call_args_list]
        self.assertIn("ipv4.never-default", commands[1])
        save_state.assert_called_once_with({str(path): self.imported(path, splitTunnel=True)})
        self.assertFalse(Path(commands[2][commands[2].index("passwd-file") + 1]).exists())
        self.assertEqual(commands[-1], ["nmcli", "connection", "modify", "uuid", "u1", "vpn.persistent", "no", "vpn.user-name", ""])
        self.assertFalse(run.call_args.kwargs["check"])

    def test_exclusive_connect_stops_other_managed_profiles_first(self):
        path = self.write("c.ovpn", CLIENT + "<cert>\nC\n</cert>\n<key>\n" + PLAIN_PEM + "</key>\n")
        other = str(self.root / "other.ovpn")
        run, _written, result = self.connect(path, {str(path): self.imported(path), other: {"uuid": "u2"}}, {}, "--exclusive")
        commands = [entry.args[0] for entry in run.call_args_list]
        self.assertEqual(commands, [["nmcli", "connection", "down", "uuid", "u2"], ["nmcli", "connection", "up", "uuid", "u1"]])
        self.assertIn("disconnected Other", result["message"])

    def test_split_tunnel_keeps_the_vpn_off_the_default_route(self):
        path = self.write("c.ovpn", CLIENT + "<cert>\nC\n</cert>\n<key>\n" + PLAIN_PEM + "</key>\n")
        run, written, _result = self.connect(path, {str(path): self.imported(path)}, {}, "--split-tunnel")
        commands = [entry.args[0] for entry in run.call_args_list]
        self.assertEqual(
            commands[0],
            ["nmcli", "connection", "modify", "uuid", "u1", "ipv4.never-default", "yes", "ipv6.never-default", "yes"],
        )
        self.assertEqual([json.loads(state) for state in written["states"]], [{str(path): self.imported(path, splitTunnel=True)}])

    def test_split_tunnel_already_applied_does_not_rewrite_state(self):
        path = self.write("c.ovpn", CLIENT + "<cert>\nC\n</cert>\n<key>\n" + PLAIN_PEM + "</key>\n")
        run, written, _result = self.connect(path, {str(path): self.imported(path, splitTunnel=True)}, {}, "--split-tunnel")
        self.assertIn("ipv4.never-default", run.call_args_list[0].args[0])
        self.assertNotIn("states", written)

    def test_turning_split_tunnel_off_restores_only_profiles_it_changed(self):
        path = self.write("c.ovpn", CLIENT + "<cert>\nC\n</cert>\n<key>\n" + PLAIN_PEM + "</key>\n")
        run, written, _result = self.connect(path, {str(path): self.imported(path, splitTunnel=True)}, {})
        commands = [entry.args[0] for entry in run.call_args_list]
        self.assertEqual(
            commands[0],
            ["nmcli", "connection", "modify", "uuid", "u1", "ipv4.never-default", "no", "ipv6.never-default", "no"],
        )
        self.assertEqual([json.loads(state) for state in written["states"]], [{str(path): self.imported(path)}])

        # A profile the plugin never split is left to whatever the user chose.
        run, written, _result = self.connect(path, {str(path): self.imported(path)}, {})
        self.assertEqual(run.call_args_list, [call(["nmcli", "connection", "up", "uuid", "u1"])])
        self.assertNotIn("states", written)

    def test_problems_and_missing_secrets_stop_before_networkmanager(self):
        missing_file = self.write("a.ovpn", CLIENT + "pkcs12 missing.p12\n")
        self.write("bundle.p12", "P12")
        no_passphrase = self.write("b.ovpn", CLIENT + "pkcs12 bundle.p12\n")
        for path, error in (
            (missing_file, "Missing pkcs12 file: missing.p12"),
            (no_passphrase, "Save the private key passphrase before connecting"),
        ):
            args = module.parser().parse_args(["connect", "--config", str(path)])
            with (
                patch.object(module, "secret_lookup", return_value=""),
                patch.object(module, "run") as run,
                self.assertRaisesRegex(module.WidgetError, error),
            ):
                module.command_connect(args)
            run.assert_not_called()


class LiveDetailsTests(TempDirTestCase):
    def test_active_properties_keep_only_live_fields(self):
        output = (
            "connection.id:Office\nvpn.data:remote = a\nIP4.ADDRESS[1]:10.8.0.2/24\n"
            "VPN.GATEWAY:vpn.example:443:tcp\nGENERAL.STATE:activated\n"
        )
        with patch.object(module, "run") as run:
            run.return_value.stdout = output
            self.assertEqual(
                module.active_properties("u1"),
                {"IP4.ADDRESS[1]": "10.8.0.2/24", "VPN.GATEWAY": "vpn.example:443:tcp", "GENERAL.STATE": "activated"},
            )

    def test_interface_addresses_map_addresses_to_devices(self):
        payload = [
            {"ifname": "lo", "addr_info": [{"local": "127.0.0.1"}]},
            {"ifname": "tun0", "addr_info": [{"local": "10.8.0.2"}, {"local": "fd00::2"}]},
            {"ifname": "eth0", "addr_info": []},
        ]
        with patch.object(module, "run") as run:
            run.return_value.stdout = json.dumps(payload)
            self.assertEqual(module.interface_addresses(), {"127.0.0.1": "lo", "10.8.0.2": "tun0", "fd00::2": "tun0"})
            run.return_value.stdout = "not json"
            self.assertEqual(module.interface_addresses(), {})

    def test_format_server(self):
        self.assertEqual(module.format_server("vpn-eu.example.com:443:tcp"), "vpn-eu.example.com:443 TCP")
        self.assertEqual(module.format_server("[2001:db8::1]:1194:udp"), "[2001:db8::1]:1194 UDP")
        self.assertEqual(module.format_server("203.0.113.7"), "203.0.113.7")
        self.assertEqual(module.format_server(""), "")

    def test_openvpn_start_time_comes_from_its_process(self):
        proc = self.root / "proc"
        self.write("proc/stat", "cpu 1 2 3\nbtime 1700000000\n")
        ticks = os.sysconf("SC_CLK_TCK")
        stat_tail = " ".join(["S"] + ["0"] * 18 + [str(ticks * 90)] + ["0"] * 5)
        for pid, comm, cmdline in (
            ("10", "nm-openvpn-serv", "--management\0/run/NetworkManager/nm-openvpn-u1\0"),
            ("11", "openvpn", "/usr/sbin/openvpn\0--management\0/run/NetworkManager/nm-openvpn-u2\0"),
            ("12", "openvpn", "/usr/sbin/openvpn\0--management\0/run/NetworkManager/nm-openvpn-u1\0"),
        ):
            self.write(f"proc/{pid}/comm", comm + "\n")
            self.write(f"proc/{pid}/cmdline", cmdline)
            self.write(f"proc/{pid}/stat", f"{pid} (open vpn) {stat_tail}\n")
        self.write("proc/self/comm", "python")
        self.assertEqual(module.openvpn_started_at("u1", proc), 1700000090)
        self.assertIsNone(module.openvpn_started_at("u3", proc))


class DeleteTests(TempDirTestCase):
    def setUp(self):
        super().setUp()
        self.profiles = self.root / "profiles"
        self.profiles.mkdir()

    def delete(self, path, state=None, config_dir="default"):
        state = state if state is not None else {}
        config_dir = str(self.profiles) if config_dir == "default" else config_dir
        args = type("Args", (), {"config": str(path), "config_dir": config_dir})()
        with (
            patch.object(module, "load_state", return_value=state),
            patch.object(module, "save_state") as save_state,
            patch.object(module, "run") as run,
            patch.object(module, "secret_clear") as secret_clear,
            patch("sys.stdout", io.StringIO()) as output,
            self.assertRaises(SystemExit),
        ):
            module.command_delete(args)
        return json.loads(output.getvalue()), run, secret_clear, save_state

    def files(self):
        return sorted(str(p.relative_to(self.profiles)) for p in self.profiles.rglob("*"))

    def test_flat_profile_is_removed_with_its_connection_and_secrets(self):
        path = self.write("profiles/home.ovpn", CLIENT)
        self.write("profiles/other.ovpn", CLIENT)
        (self.profiles / "empty-unrelated").mkdir()
        state = {str(path): {"uuid": "u1", "name": "Home"}, "/elsewhere.ovpn": {"uuid": "u2"}}
        result, run, secret_clear, save_state = self.delete(path, state)
        self.assertEqual(result, {"ok": True, "message": "Deleted Home"})
        run.assert_called_once_with(["nmcli", "connection", "delete", "uuid", "u1"], check=False)
        secret_clear.assert_called_once_with(path)
        save_state.assert_called_once_with({"/elsewhere.ovpn": {"uuid": "u2"}})
        self.assertEqual(self.files(), ["empty-unrelated", "other.ovpn"])

    def test_bundle_folder_goes_away_but_unrelated_files_stay(self):
        self.write("profiles/office/certs/client.crt", "CERT")
        self.write("profiles/office/client.key", PLAIN_PEM)
        office = self.write("profiles/office/client.ovpn", CLIENT + "cert certs/client.crt\nkey client.key\n")
        self.write("profiles/lab/lab.key", PLAIN_PEM)
        self.write("profiles/lab/README.txt", "notes")
        lab = self.write("profiles/lab/lab.ovpn", CLIENT + "key lab.key\n")
        self.delete(office)
        self.delete(lab)
        self.assertEqual(self.files(), ["lab", "lab/README.txt"])

    def test_files_shared_with_another_profile_or_outside_the_folder_are_kept(self):
        self.write("profiles/ca.crt", "CA")
        self.write("profiles/site/shared.key", PLAIN_PEM)
        first = self.write("profiles/site/a.ovpn", CLIENT + "key shared.key\nca ../ca.crt\n")
        self.write("profiles/site/b.ovpn", CLIENT + "key shared.key\n")
        self.delete(first)
        self.assertEqual(self.files(), ["ca.crt", "site", "site/b.ovpn", "site/shared.key"])

    def test_files_used_by_profiles_in_other_folders_are_kept(self):
        self.write("profiles/ca.crt", "CA")
        self.write("profiles/ta.key", "TA")
        top = self.write("profiles/top.ovpn", CLIENT + "ca ca.crt\ntls-auth ta.key\n")
        self.write("profiles/site/a.ovpn", CLIENT + "ca ../ca.crt\n")
        self.write("profiles/lab/b.ovpn", CLIENT + f"tls-auth {self.profiles / 'ta.key'}\n")
        self.delete(top)
        self.assertEqual(self.files(), ["ca.crt", "lab", "lab/b.ovpn", "site", "site/a.ovpn", "ta.key"])

    def test_refuses_profiles_outside_the_profiles_directory(self):
        outside = self.write("Downloads/vpn.ovpn", CLIENT)
        deep = self.write("profiles/a/b/vpn.ovpn", CLIENT)
        for path, config_dir in ((outside, "default"), (deep, "default"), (self.write("profiles/x.ovpn", CLIENT), None)):
            args = type("Args", (), {"config": str(path), "config_dir": str(self.profiles) if config_dir else None})()
            with self.subTest(path=path.name), patch.object(module, "run") as run, self.assertRaises(module.WidgetError):
                module.command_delete(args)
            run.assert_not_called()
            self.assertTrue(path.exists())


class AddProfileTests(TempDirTestCase):
    def setUp(self):
        super().setUp()
        self.profiles = self.root / "profiles"

    def add(self, source):
        args = type("Args", (), {"source": str(source), "config_dir": str(self.profiles)})()
        with patch("sys.stdout", io.StringIO()) as output, self.assertRaises(SystemExit):
            module.command_add_profile(args)
        return json.loads(output.getvalue())

    def mode(self, path):
        return path.stat().st_mode & 0o777

    def test_self_contained_profile_is_copied_privately_and_creates_the_directory(self):
        source = self.write("Downloads/home.ovpn", CLIENT + "auth-user-pass\n<ca>\nX\n</ca>\n")
        result = self.add(source)
        target = self.profiles / "home.ovpn"
        self.assertEqual(result["message"], "Added home")
        self.assertEqual(target.read_text(), source.read_text())
        self.assertEqual((self.mode(self.profiles), self.mode(target)), (0o700, 0o600))

    def test_profile_with_certificate_files_gets_its_own_folder(self):
        self.write("Downloads/office/certs/client.crt", "CERT")
        self.write("Downloads/office/client.key", PLAIN_PEM)
        source = self.write("Downloads/office/client.ovpn", CLIENT + "cert certs/client.crt\nkey client.key\n")
        self.write("Downloads/office/unrelated.txt", "not copied")
        result = self.add(source)
        folder = self.profiles / "office"
        self.assertEqual(result["added"], [str(folder / "client.ovpn")])
        self.assertEqual(
            sorted(str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file()), ["certs/client.crt", "client.key", "client.ovpn"]
        )
        self.assertEqual(module.inspect_config(folder / "client.ovpn").problems, [])
        self.assertEqual(self.mode(folder / "client.key"), 0o600)
        self.assertEqual(list(self.profiles.glob(".import-*")), [])

    def test_duplicates_are_refused_and_name_clashes_get_a_suffix(self):
        source = self.write("Downloads/vpn.ovpn", CLIENT)
        self.add(source)
        with self.assertRaisesRegex(module.WidgetError, "already in your profiles"):
            self.add(source)
        other = self.write("Elsewhere/vpn.ovpn", CLIENT + "remote second.example 1194\n")
        self.assertEqual(self.add(other)["added"], [str(self.profiles / "vpn-2.ovpn")])

    def test_unsafe_or_incomplete_profiles_are_refused(self):
        self.write("Downloads/shared-ca.crt", "CA")
        cases = (
            (self.write("Downloads/sub/up.ovpn", CLIENT + "ca ../shared-ca.crt\n"), "outside its folder"),
            (self.write("Downloads/missing.ovpn", CLIENT + "cert nope.crt\n"), "not found next to it"),
            (self.write("Downloads/server.conf", "port 1194\ndev tun\n"), "Not an OpenVPN client configuration"),
            (self.write("Downloads/notes.txt", "hello"), "Choose an .ovpn"),
        )
        for source, error in cases:
            with self.subTest(source=source.name), self.assertRaisesRegex(module.WidgetError, error):
                self.add(source)
        self.assertEqual(list(self.profiles.iterdir()), [])

    def test_zip_bundle_is_unwrapped_into_its_own_folder(self):
        bundle = self.root / "pfsense-alice.zip"
        with module.zipfile.ZipFile(bundle, "w") as archive:
            archive.writestr("pfsense-alice/alice.ovpn", CLIENT + "pkcs12 alice.p12\n")
            archive.writestr("pfsense-alice/alice.p12", "P12")
            archive.writestr("__MACOSX/pfsense-alice/._alice.ovpn", "junk")
        result = self.add(bundle)
        folder = self.profiles / "pfsense-alice"
        self.assertEqual(result["added"], [str(folder / "alice.ovpn")])
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["alice.ovpn", "alice.p12"])
        self.assertEqual(module.inspect_config(folder / "alice.ovpn").required_secrets, ["cert-pass"])

    def test_zip_with_unsafe_paths_or_no_profiles_is_refused(self):
        cases = {"evil.zip": ("../../escape.ovpn", CLIENT), "empty.zip": ("deep/er/x.ovpn", CLIENT)}
        for name, (member, text) in cases.items():
            bundle = self.root / name
            with module.zipfile.ZipFile(bundle, "w") as archive:
                archive.writestr(member, text)
                archive.writestr("readme.txt", "x")
            with self.subTest(name=name), self.assertRaisesRegex(module.WidgetError, "unsafe path|no .ovpn"):
                self.add(bundle)
        self.assertFalse((self.root / "escape.ovpn").exists())
        self.assertEqual([p.name for p in self.profiles.iterdir()], [])

    def test_portal_uris_become_paths(self):
        self.assertEqual(module.uri_to_path("file:///home/u/My%20VPN.ovpn"), "/home/u/My VPN.ovpn")
        with self.assertRaises(module.WidgetError):
            module.uri_to_path("sftp://host/vpn.ovpn")

    @unittest.skipUnless(find_spec("gi"), "python-gobject not installed")
    def test_file_chooser_options_match_the_portal_signature(self):
        options = module.file_chooser_options("token_1", self.root)
        self.assertEqual(options.get_type_string(), "(ssa{sv})")
        parent, title, values = options.unpack()
        self.assertEqual((parent, title, values["handle_token"]), ("", "Add OpenVPN profile", "token_1"))
        self.assertEqual(bytes(values["current_folder"]), bytes(self.root) + b"\0")


if __name__ == "__main__":
    unittest.main()

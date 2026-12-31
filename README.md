# OpenVPN Profiles for Omarchy

An [Omarchy](https://omarchy.org/) bar widget that manages multiple OpenVPN profiles through NetworkManager. It supports username/password, client certificates (PEM or PKCS#12, including encrypted keys), and both together. All secrets stay in the system keyring.

![Checked shield in the Omarchy bar and Example VPN panel with live traffic, tunnel IP, session duration, and server](preview.png)

## Highlights

- **Multiple profiles.** Discovers `.ovpn` and `.conf` files in a directory and in its immediate subfolders (`~/.config/openvpn/office/client.ovpn`). A profile named generically, like `client.ovpn`, takes its folder's name.
- **Several connections at once, or one at a time.** By default, connecting a profile disconnects the others. Turn off **One connection at a time** to keep several connected. The panel header lists every active profile and offers **Disconnect all**.
- **Automatic reconnect.** By default, NetworkManager tries to keep your VPN connected when you switch Wi-Fi networks or briefly lose connectivity. A manual disconnect ends the session.
- **Per-profile options.** Use split tunneling for work and keep a full tunnel for travel. Each profile can also have its own reconnect setting.
- **Certificate authentication.** Each profile's auth type is detected from its file:

  | Profile contains | Asks for |
  | --- | --- |
  | `auth-user-pass` | username + password |
  | `cert`/`key` with an unencrypted key | nothing, connects directly |
  | `cert`/`key` with an encrypted key | private key passphrase |
  | `pkcs12` | private key passphrase |
  | `auth-user-pass` + certificate | username + password (+ passphrase if the key is encrypted) |

  Certificates may be referenced by path (relative to the profile file) or inlined as `<ca>`, `<cert>`, `<key>`, `<pkcs12>`, and similar blocks. Missing certificate files are reported on the profile before NetworkManager is involved.
- **Safe inline certificate imports.** NetworkManager writes inline certificates to `~/.local/share/networkmanagement/certificates/nm-openvpn/<file name>-<tag>.pem` and overwrites what is already there, so two profiles both named `client.ovpn` would end up sharing one key. This plugin imports such profiles under a unique name, and **Delete** removes the extracted key files.
- **Add profiles from the panel.** Pick an `.ovpn`/`.conf` file or a `.zip` bundle in the desktop file chooser and the plugin copies it into your profile directory, along with any certificate files the profile references.
- **Live details for connected profiles.** Download and upload rate, totals for the session, tunnel IP, server, and how long it has been connected, including for connections started outside the plugin. Traffic is sampled once a second, only while the panel is open.
- **Automatic reimport.** Edit a profile or rotate a certificate in the profile directory. The widget picks up the changes the next time you connect.
- Custom display names, keyring-backed credentials, and themed Omarchy UI.

## Security

Passwords and private key passphrases are never stored in `shell.json`, the plugin state file, NetworkManager profiles, or command-line arguments.

- Usernames, passwords, and private key passphrases are Secret Service items (`secret-tool`, attribute `service=omarchy-openvpn-plugin`).
- On connect, passwords and passphrases go to NetworkManager through a temporary `0600` `passwd-file`, which is deleted immediately afterwards. Values are escaped for nmcli, so passwords with spaces or backslashes work.
- Their flags are set to "not saved", so NetworkManager never writes them to `/etc/NetworkManager/system-connections`.
- The username is not a secret to NetworkManager, and nmcli can only set it from a command-line argument. On connect it is therefore briefly visible to other local processes, and it stays in the NetworkManager profile only for the duration of the activation.
- Refreshing only reads keyring item *attributes*, so a locked keyring does not prompt until you actually connect.
- The profile directory is created automatically (`0700`). On every refresh, the directory, each profile, the certificate and key files it references inside the directory, and the folders holding them lose group and other access. Owner permissions are kept, so helper scripts stay executable. Files you don't own, symlinks, and anything outside the directory are left alone.

The local state file is `~/.local/state/omarchy-openvpn-plugin/profiles.json`. It holds profile paths, NetworkManager UUIDs, custom display names, per-profile options, import hashes, routing flags, and the paths of certificate files NetworkManager extracted.

## What you need

- Omarchy 4.x (Quickshell plugin API)
- The system Python, `/usr/bin/python3` 3.14+, which is what Omarchy ships. The backend uses it explicitly, so mise, pyenv or Homebrew Pythons earlier on your `PATH` don't matter.
- NetworkManager, running (`systemctl is-active NetworkManager`)
- `openvpn` and `networkmanager-vpn-plugin-openvpn`. The widget works without the graphical connection editor. Existing `networkmanager-openvpn` installations are supported.
- `libsecret` (for `secret-tool`) and a running Secret Service provider such as GNOME Keyring for profiles that use a password or an encrypted key.
- `python-gobject` for profile updates and the **Add profile** file chooser, plus `xdg-desktop-portal-gtk` for the chooser. Both ship with Omarchy.

## Installation

### Omarchy plugin manager

```bash
omarchy plugin add https://github.com/rmarchei/omarchy-openvpn-plugin.git --enable
```

Open the panel from the bar or a keyboard shortcut. It checks for missing packages and lists them above **Install packages…**. Click the button or press `r` to open a floating terminal. Choose **Install** to let `omarchy pkg add` install only the missing packages. You may be asked for your password.

The widget checks again after installation and enables **Add profile** when setup is complete. If the check fails, click **Retry check** or press `r` to check again. You’ll see any missing packages in the panel before opening a terminal. If you cancel installation, reopen the panel to try again. Only one setup prompt can run at a time.

For a single terminal command that installs OpenVPN support on a standard Omarchy system before enabling the widget, use this instead.

```bash
omarchy pkg add openvpn networkmanager-vpn-plugin-openvpn && omarchy plugin add https://github.com/rmarchei/omarchy-openvpn-plugin.git --enable
```

### From a clone

```bash
git clone https://github.com/rmarchei/omarchy-openvpn-plugin.git
cd omarchy-openvpn-plugin
./install.sh
```

The installer validates the plugin, installs the packages above, copies the plugin to `~/.config/omarchy/plugins/rmarchei.openvpn`, and enables it in the right section of the bar. It refuses to touch an existing installation unless you pass a mode:

| Command | Packages | Existing install | Bar position |
| --- | --- | --- | --- |
| `./install.sh --update` | not touched (warns if missing) | files refreshed in place | kept |
| `./install.sh --replace` | installed if missing | moved to a hidden `.rmarchei.openvpn.backup.*` folder, then reinstalled | reset to the right section, after the tray |

After `git pull`, run `./install.sh --update --restart`. A copy installed with `omarchy plugin add` is a git checkout; update that one with `omarchy plugin update rmarchei.openvpn` instead.

The shell notices changed plugin files and rebuilds the widget, but it rebuilds it from Qt's cached copy of the old QML, so panel changes only appear after `omarchy restart shell`. `--restart` (accepted with any mode) runs that for you. Backend changes in `scripts/openvpn-plugin` apply immediately, because the panel starts the backend fresh on every call.

## Usage

1. Click the shield icon in the bar, then **Add profile…** (or **+** next to PROFILES, or press `a`). Choose an `.ovpn`/`.conf` file or a `.zip` bundle:

   - A self-contained profile (inline certificates, or none) is copied as is.
   - A profile that references certificate files next to it (`cert client.crt`) gets its own folder with those files. References outside the profile's folder (`../ca.crt`) are refused; copy such folders by hand.
   - A `.zip` bundle is extracted into its own folder, with a single wrapping folder removed. Profiles must sit at the top of the bundle. Unsafe paths and oversized archives are refused.

   Copied files are `0600` and folders `0700`.

   Alternatively, copy your provider's files into `~/.config/openvpn` yourself, either flat or one folder per profile:

   ```text
   ~/.config/openvpn/
   ├── provider-nl.ovpn          # inline <ca>, auth-user-pass
   ├── office/
   │   ├── client.ovpn           # cert client.crt / key client.key
   │   ├── ca.crt
   │   ├── client.crt
   │   └── client.key
   └── lab/
       ├── lab.ovpn              # pkcs12 lab.p12 + auth-user-pass
       └── lab.p12
   ```

   You can choose a different directory in the Omarchy bar settings; it is created if it does not exist.
2. Each profile in the panel shows its auth type and whether it is ready.
3. Click a profile, or its connect icon. If secrets are missing, the panel asks for exactly the fields that profile needs and saves them to the keyring before connecting.
4. To cancel a pending connection, click the profile again or click **×**. Other profiles stay available once NetworkManager finishes cancelling.

The shield in the bar and panel header shows a check mark when at least one VPN is connected. It stays outlined while the first connection is starting. The bar icon changes to the theme’s urgent color if an error occurs.

Middle-click the bar icon, or press `r` in the panel, to refresh.

### Updating profiles

Replace the `.ovpn`, `.conf`, or referenced certificate and key files **in the profile directory**. If you used **Add profile**, edit the copy there. Your original download is separate.

When you connect from the widget, it compares a SHA-256 hash of the profile and its referenced files with the last import. A change triggers an in-place NetworkManager update. Your connection UUID, name, keyring entries, and profile options stay the same. An active session keeps running until you disconnect.

Profiles imported before 0.4.0 refresh once on their next connection because they have no saved hash. Keep VPN settings and any profile-supplied static routes in the source file, since reimport replaces those values. If an update fails, the widget reports the error and retries the import the next time you connect.

### Profile actions

| Action | When |
| --- | --- |
| Add profile (`+`, `a`) | always |
| Connect | profile is disconnected and has no problems |
| Cancel connection | the widget is connecting that profile |
| Profile options (gear) | profile is connected or disconnected |
| Rename | profile is disconnected |
| Edit credentials / key passphrase | profile needs secrets |
| Delete (click twice) | profile is disconnected |
| Disconnect | profile is connected or connecting outside the widget |

**Delete** removes the NetworkManager connection, the profile's keyring secrets, its custom name and options, the certificate files NetworkManager extracted for it, and the profile file itself. It also removes the certificate and key files the profile references from its own folder, unless another profile in the profile directory still uses them, and then the folder if that leaves it empty. Unrelated files in the folder and anything outside the profile directory are never touched.

### Profile options

Click the gear beside a profile to set **Split tunnel** and **Auto-reconnect** independently. Each choice saves immediately and takes effect the next time you connect from the widget. You can change either setting during a session without interrupting it.

- **Default (on)** or **Default (off)** follows the current [widget setting](#widget-settings), including future changes. All profiles start here.
- **On** or **Off** overrides the widget setting for this profile. Choose **Default** again to remove just that override.

For example, set **Split tunnel** to **On** for work and **Off** for travel. With split tunneling off, NetworkManager follows the profile's own routing rules. **One connection at a time** still applies across all profiles.

### IPC

```bash
omarchy-shell rmarchei.openvpn toggle
omarchy-shell rmarchei.openvpn refresh
omarchy-shell rmarchei.openvpn disconnectAll
```

## Widget settings

| Setting | Default | Description |
| --- | --- | --- |
| `configDirectory` | `~/.config/openvpn` | Directory containing OpenVPN profiles (scanned one folder deep) |
| `refreshIntervalSec` | `10` | Connection-state refresh interval in seconds |
| `singleConnection` | `true` | Disconnect other profiles before connecting a new one |
| `autoReconnect` | `true` | Try to recover the current VPN session after a network change or outage |
| `splitTunnel` | `false` | Route only the networks the VPN pushes through it, instead of all traffic |

**Reconnect automatically** takes effect the next time you connect from the
widget. It enables NetworkManager's [`vpn.persistent`](https://networkmanager.pages.freedesktop.org/NetworkManager/NetworkManager/nm-settings-nmcli.html#vpn.persistent)
for that session and preserves the profile's own setting. Turning the option
off leaves recovery up to the profile. The widget never starts a VPN at login
or retries a failed sign-in. If the VPN session ends, connect again manually.

NetworkManager makes an OpenVPN connection the default route, and its DNS the
default resolver, unless the profile says otherwise, even when the server only
pushes specific routes. `splitTunnel` sets `ipv4.never-default` and
`ipv6.never-default` on each profile when it connects, so other traffic stays on
your normal connection and the VPN's DNS answers only for the domains it
pushes. Turning it off again restores profiles it changed on their next
connect, and leaves profiles you split by hand alone.

## Development

```bash
python -m unittest discover -s tests -v
ruff check .
ruff format --check .
omarchy plugin validate .
scripts/lint-qml
```

CI runs the backend tests on Python 3.14 and 3.15 and checks linting and formatting with Ruff. An Arch Linux job tests the NetworkManager OpenVPN importer offline, validates the plugin, and runs `qmllint` with Quickshell and Omarchy 4.6.3. QML syntax and import errors fail the job. Other warnings remain visible in the log.

Locally, `scripts/lint-qml` uses the Omarchy modules in `/usr/share/omarchy` by default. Set `OMARCHY_PATH` to the root of an Omarchy checkout to use that version.

### Translations

The widget follows **Setup → Region → Language**. English is included. To add a language, create `i18n/<code>.json` using the keys in [i18n/en.json](i18n/en.json). Partial translations work. For example, `pt-BR` falls back to `pt`, then to English for each missing message.

Keep placeholders such as `%1` and `%2` in the translated text. You can reorder them. For plural entries, include `other` and the forms your language uses. The panel updates when you change the language. The backend and setup prompt read the selected language each time they run.

### Local development

The backend can be run on its own:

```bash
scripts/openvpn-plugin list --config-dir ~/.config/openvpn
```

For live development, install once, then push each change into the user plugin directory. Add `--restart` whenever `Panel.qml` changed:

```bash
./install.sh --update            # backend-only changes
./install.sh --update --restart  # Panel.qml changes
```

## Uninstallation

```bash
omarchy plugin remove rmarchei.openvpn   # plugin manager install
./uninstall.sh                           # install.sh install
```

Both keep imported NetworkManager profiles, keyring entries, local state, and system packages. To remove them, use **Delete** on each profile before uninstalling.

## License

[MIT](LICENSE)

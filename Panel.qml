pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui

Panel {
  id: root
  moduleName: "rmarchei.openvpn"
  ipcTarget: "rmarchei.openvpn"
  manageIpc: false

  Commons.Translations {
    id: strings
    directory: Qt.resolvedUrl("i18n")
    // Refresh problems reported by the backend in the newly selected language.
    onLanguageChanged: Qt.callLater(root.refresh)
  }

  readonly property color foreground: bar ? bar.foreground : Commons.Color.foreground
  readonly property color urgent: bar ? bar.urgent : Commons.Color.urgent
  readonly property color dim: Qt.darker(foreground, 1.55)
  readonly property string fontFamily: bar ? bar.fontFamily : Style.font.family
  readonly property string scriptsDir: decodeURIComponent(String(Qt.resolvedUrl("scripts/")).replace(/^file:\/\//, ""))
  readonly property string helperPath: scriptsDir + "openvpn-plugin"
  readonly property string dependenciesPath: scriptsDir + "openvpn-dependencies"
  readonly property string configDirectory: String(setting("configDirectory", "~/.config/openvpn"))
  readonly property int refreshIntervalSec: Math.max(5, Number(setting("refreshIntervalSec", 10)) || 10)
  readonly property bool singleConnection: setting("singleConnection", true) !== false
  readonly property bool autoReconnect: setting("autoReconnect", true) !== false
  readonly property bool splitTunnel: setting("splitTunnel", false) === true
  readonly property var activeProfiles: profiles.filter(function(profile) { return profile.active })
  readonly property bool anyActive: activeProfiles.length > 0
  // NetworkManager also counts activating profiles as active. Only show a
  // check once at least one tunnel is connected.
  readonly property string connectionIcon: shieldIcon(activeProfiles.some(function(profile) { return profile.state === "activated" }))
  readonly property bool connecting: actionKind === "connect" || activeProfiles.some(function(profile) { return profile.state === "activating" })

  property var profiles: []
  property string optionsPath: ""
  property bool refreshPending: false
  property string missingPackages: ""
  property bool packagesChecked: false
  property bool packageCheckFailed: false
  property bool setupBusy: false
  property bool installRequested: false
  readonly property bool showSetup: !packagesChecked || packageCheckFailed || setupBusy || missingPackages !== ""
  // Keep the connection status available when only the file chooser is missing.
  readonly property bool missingBackend: missingPackages.split(" ").some(name => ["python", "networkmanager", "libsecret"].includes(name))
  readonly property bool canAddProfile: !showSetup && !packageCheck.running && !pickProcess.running && !actionProcess.running
  readonly property bool showEmptyState: !showSetup && profiles.length === 0 && shownError === ""
  property string editPath: ""
  property string editName: ""
  property var editFields: []
  property string renamePath: ""
  property string renameText: ""
  property string usernameText: ""
  property string passwordText: ""
  property string passphraseText: ""
  property string deletePath: ""
  property string message: ""
  // Action errors last until the panel closes or the next action starts;
  // list errors until the backend answers a refresh again.
  property string errorMessage: ""
  property string listErrorMessage: ""
  readonly property string shownError: errorMessage !== "" ? errorMessage : (showSetup && opened ? "" : listErrorMessage)
  property string actionKind: ""
  property string actionPath: ""
  property bool cancelling: false
  property string actionInput: ""
  property bool connectAfterSave: false

  // Tunnel traffic, sampled only while the panel is open:
  // device -> { rx, tx, time, rxRate, txRate }. Rates need two samples.
  property var traffic: ({})
  property real now: Date.now() / 1000
  readonly property var trafficDevices: activeProfiles
    .map(function(profile) { return profile.details ? profile.details.device : "" })
    .filter(function(device) { return device !== "" })
  readonly property string trafficScript: 'for device; do printf "%s %s %s\\n" "$device" "$(cat /sys/class/net/$device/statistics/rx_bytes 2>/dev/null)" "$(cat /sys/class/net/$device/statistics/tx_bytes 2>/dev/null)"; done'

  implicitWidth: barButton.implicitWidth
  implicitHeight: barButton.implicitHeight

  function parseResult(raw) {
    try {
      return JSON.parse(String(raw || "{}"))
    } catch (error) {
      return { ok: false, error: strings.t("error.invalidData") }
    }
  }

  function refreshFromPanel() {
    // Show missing packages before offering to install them, even after a failed check.
    refresh(true, missingPackages !== "")
  }

  function refresh(checkPackages, installIfMissing) {
    if (checkPackages) {
      if (packageCheck.running) return
      installRequested = installIfMissing === true
      packageCheck.running = true
      return
    }
    if (listProcess.running || packageCheck.running || setupBusy || missingBackend) return
    listProcess.command = [helperPath, "list", "--config-dir", configDirectory]
    listProcess.running = true
  }

  function shieldIcon(connected) {
    return connected ? "󰕥" : "󰒙"
  }

  // The host controls the text format of shared headers and tooltips.
  function sharedLabel(value) {
    return String(value).replace(/</g, "‹").replace(/>/g, "›")
  }

  function heroTitle() {
    if (activeProfiles.length === 0) return "OpenVPN"
    return activeProfiles.map(function(profile) { return sharedLabel(profile.name) }).join(" · ")
  }

  function heroMeta() {
    if (cancelling) return strings.t("status.cancelling")
    if (connecting) return strings.t("status.connecting")
    if (activeProfiles.length > 1)
      return strings.tn("status.connections", activeProfiles.length).arg(Commons.I18n.formatNumber(activeProfiles.length))
    return anyActive ? strings.t("status.connected") : strings.t("status.disconnected")
  }

  function formatBytes(bytes) {
    var n = Number(bytes)
    if (!isFinite(n) || n < 0) n = 0
    if (n < 1024) return Commons.I18n.formatNumber(Math.round(n)) + " B"
    if (n < 1024 * 1024) return Commons.I18n.formatNumber(n / 1024, 1) + " KB"
    if (n < 1024 * 1024 * 1024) return Commons.I18n.formatNumber(n / (1024 * 1024), 1) + " MB"
    return Commons.I18n.formatNumber(n / (1024 * 1024 * 1024), 2) + " GB"
  }

  function formatDuration(seconds) {
    var total = Math.max(0, Math.floor(seconds))
    var days = Math.floor(total / 86400)
    var hours = Math.floor(total % 86400 / 3600)
    var minutes = Math.floor(total % 3600 / 60)
    if (days > 0) return strings.t("duration.daysHours").arg(Commons.I18n.formatNumber(days)).arg(Commons.I18n.formatNumber(hours))
    if (hours > 0) return strings.t("duration.hoursMinutes").arg(Commons.I18n.formatNumber(hours)).arg(Commons.I18n.formatNumber(minutes))
    if (minutes > 0) return strings.t("duration.minutesSeconds").arg(Commons.I18n.formatNumber(minutes)).arg(Commons.I18n.formatNumber(total % 60))
    return strings.t("duration.seconds").arg(Commons.I18n.formatNumber(total % 60))
  }

  function rateText(device, key) {
    var sample = traffic[device]
    return sample && sample[key] !== undefined ? formatBytes(sample[key]) + "/s" : "--"
  }

  function totalText(device, key) {
    var sample = traffic[device]
    return sample ? formatBytes(sample[key]) : "--"
  }

  function authLabel(profile) {
    switch (profile.auth) {
    case "certificate": return profile.pkcs12 ? strings.t("auth.pkcs12") : strings.t("auth.certificate")
    case "password-certificate": return strings.t("auth.combined")
    case "password": return strings.t("auth.password")
    case "static-key": return strings.t("auth.staticKey")
    default: return strings.t("auth.none")
    }
  }

  function missingSecrets(profile) {
    return profile.requiredSecrets.filter(function(name) { return profile.storedSecrets.indexOf(name) < 0 })
  }

  function statusLabel(profile) {
    if (actionPath === profile.path && actionKind === "connect")
      return cancelling ? strings.t("status.cancellingProgress") : strings.t("status.connectingProgress")
    if (actionPath === profile.path && actionKind === "disconnect") return strings.t("status.disconnectingProgress")
    if (profile.state === "activating") return strings.t("status.connectingProgress")
    if (profile.active) return strings.t("status.connected")
    if (profile.problems.length > 0) return profile.problems[0]
    if (profile.requiredSecrets.length === 0) return strings.t("status.ready")
    if (profile.hasSecrets) return strings.t("status.saved")
    var missing = missingSecrets(profile)
    if (missing.length === 1 && missing[0] === "cert-pass") return strings.t("status.passphraseRequired")
    return strings.t("status.credentialsRequired")
  }

  function needs(field) {
    return editFields.indexOf(field) >= 0
  }

  function firstEditField() {
    if (needs("username")) return usernameField
    if (needs("password")) return passwordField
    return passphraseField
  }

  function openCredentials(profile, thenConnect) {
    optionsPath = ""
    closeRename()
    deletePath = ""
    editPath = profile.path
    editName = profile.name
    editFields = profile.requiredSecrets
    usernameText = ""
    passwordText = ""
    passphraseText = ""
    connectAfterSave = thenConnect === true
    Qt.callLater(function() { root.firstEditField().forceActiveFocus() })
  }

  function closeCredentials() {
    editPath = ""
    editName = ""
    editFields = []
    usernameText = ""
    passwordText = ""
    passphraseText = ""
    connectAfterSave = false
    if (opened) Qt.callLater(function() { keyCatcher.forceActiveFocus() })
  }

  function openRename(profile) {
    optionsPath = ""
    closeCredentials()
    deletePath = ""
    renamePath = profile.path
    renameText = profile.name
    Qt.callLater(function() {
      profileNameField.forceActiveFocus()
      profileNameField.selectAll()
    })
  }

  function closeRename() {
    renamePath = ""
    renameText = ""
    if (opened && editPath === "") Qt.callLater(function() { keyCatcher.forceActiveFocus() })
  }

  function closeEditors() {
    if (editPath !== "") closeCredentials()
    if (renamePath !== "") closeRename()
  }

  function saveRename() {
    var name = renameText.trim()
    if (name === "") {
      errorMessage = strings.t("error.nameRequired")
      return
    }
    runAction("rename", renamePath, JSON.stringify({ name: name }) + "\n")
  }

  function toggleOptions(profile) {
    closeEditors()
    deletePath = ""
    optionsPath = optionsPath === profile.path ? "" : profile.path
  }

  function saveOption(path, key, choice) {
    const change = {}
    change[key] = choice === "default" ? null : choice === "on"
    runAction("save-options", path, JSON.stringify(change) + "\n")
  }

  function actionCommand(kind, path) {
    if (kind === "disconnect-all") return [helperPath, kind]
    if (kind === "add-profile") return [helperPath, kind, "--source", path, "--config-dir", configDirectory]
    var command = [helperPath, kind, "--config", path, "--config-dir", configDirectory]
    if (kind === "connect") {
      command.push("--cancellable")
      if (singleConnection) command.push("--exclusive")
      if (autoReconnect) command.push("--auto-reconnect")
      if (splitTunnel) command.push("--split-tunnel")
    }
    return command
  }

  function runAction(kind, path, input) {
    if (actionProcess.running) return
    if (kind === "connect" || kind === "disconnect" || kind === "disconnect-all") closeEditors()
    actionKind = kind
    actionPath = path || ""
    actionInput = input || ""
    message = ""
    errorMessage = ""
    actionProcess.command = actionCommand(kind, actionPath)
    actionProcess.running = true
  }

  // Opens the desktop file chooser; the chosen profile or zip bundle is then
  // copied into the profiles directory by the add-profile action. The panel
  // steps aside while the dialog is up and comes back with the result.
  function addProfile() {
    if (!canAddProfile) return
    closeEditors()
    pickProcess.running = true
    close()
  }

  function activate(profile) {
    if (!profile) return
    if (actionProcess.running) {
      if (actionKind === "connect" && actionPath === profile.path && !cancelling) {
        cancelling = true
        if (actionProcess.processId) actionProcess.write("cancel\n")
      }
      return
    }
    deletePath = ""
    if (profile.active || profile.state === "activating") runAction("disconnect", profile.path)
    else if (profile.problems.length > 0) errorMessage = profile.problems[0]
    else if (profile.hasSecrets) runAction("connect", profile.path)
    else openCredentials(profile, true)
  }

  // Two clicks: the first arms the button, the second deletes.
  function deleteProfile(profile) {
    closeEditors()
    optionsPath = ""
    if (deletePath !== profile.path) {
      deletePath = profile.path
      return
    }
    deletePath = ""
    runAction("delete", profile.path)
  }

  function saveCredentials() {
    const required = {
      username: strings.t("error.usernameRequired"),
      password: strings.t("error.passwordRequired"),
      "cert-pass": strings.t("error.passphraseRequired")
    }
    var values = { username: usernameText.trim(), password: passwordText, "cert-pass": passphraseText }
    for (let index = 0; index < editFields.length; index++) {
      if (values[editFields[index]] === "") {
        errorMessage = required[editFields[index]]
        return
      }
    }
    var payload = JSON.stringify({ username: values.username, password: values.password, passphrase: values["cert-pass"] }) + "\n"
    usernameText = ""
    passwordText = ""
    passphraseText = ""
    runAction("save-credentials", editPath, payload)
  }

  onOpenedChanged: {
    deletePath = ""
    optionsPath = ""
    if (opened) {
      refresh(true)
    } else {
      installRequested = false
      message = ""
      errorMessage = ""
      traffic = ({})
    }
  }

  onMessageChanged: if (message !== "") messageTimer.restart()

  Timer {
    id: messageTimer
    interval: 4000
    onTriggered: root.message = ""
  }

  IpcHandler {
    target: root.ipcTarget
    function open(): void { root.open() }
    function close(): void { root.close() }
    function show(): void { root.open() }
    function hide(): void { root.close() }
    function toggle(): void { root.toggle() }
    function refresh(): string { root.refresh(true); return "ok" }
    function disconnectAll(): string { root.runAction("disconnect-all", ""); return "ok" }
  }

  Process {
    id: packageCheck
    command: [root.dependenciesPath, "check"]
    stdout: StdioCollector { id: packageOutput; waitForEnd: true }
    onExited: function(exitCode) {
      const install = root.installRequested && root.opened
      root.installRequested = false
      root.setupBusy = exitCode === 75
      root.packageCheckFailed = exitCode !== 0 && !root.setupBusy
      root.missingPackages = exitCode === 0 ? packageOutput.text.trim() : ""
      root.packagesChecked = true
      // Only the install button or R with missing packages listed can launch setup.
      if (install && root.missingPackages !== "") {
        root.close()
        Util.execArgv(["omarchy-launch-floating-terminal-with-presentation",
          Util.shellQuote(root.dependenciesPath) + " setup"])
      } else {
        Qt.callLater(root.refresh)
      }
    }
  }

  Process {
    id: listProcess
    running: false
    command: []
    stdout: StdioCollector { id: listOutput; waitForEnd: true }
    stderr: StdioCollector { id: listError; waitForEnd: true }
    onExited: function(exitCode) {
      // An action may have finished while this older snapshot was loading.
      if (root.refreshPending) {
        root.refreshPending = false
        Qt.callLater(root.refresh)
        return
      }
      var result = root.parseResult(listOutput.text)
      if (exitCode === 0 && result.ok) {
        root.profiles = result.profiles || []
        root.listErrorMessage = ""
      } else {
        root.listErrorMessage = result.error || String(listError.text || strings.t("error.loadProfiles")).trim()
      }
    }
  }

  Process {
    id: pickProcess
    running: false
    command: [root.helperPath, "pick-file"]
    stdout: StdioCollector { id: pickOutput; waitForEnd: true }
    stderr: StdioCollector { id: pickError; waitForEnd: true }
    onExited: function(exitCode) {
      var result = root.parseResult(pickOutput.text)
      root.open()
      if (exitCode === 0 && result.ok) {
        if (result.path) root.runAction("add-profile", result.path)
      } else {
        root.errorMessage = result.error || String(pickError.text || strings.t("error.openChooser")).trim()
      }
    }
  }

  Process {
    id: actionProcess
    running: false
    command: []
    stdinEnabled: true
    stdout: StdioCollector { id: actionOutput; waitForEnd: true }
    stderr: StdioCollector { id: actionError; waitForEnd: true }
    onStarted: {
      if (root.cancelling) write("cancel\n")
      else if (root.actionInput !== "") {
        write(root.actionInput)
        root.actionInput = ""
      }
    }
    onExited: function(exitCode) {
      var completedKind = root.actionKind
      var completedPath = root.actionPath
      var cancelled = root.cancelling
      var shouldConnect = completedKind === "save-credentials" && root.connectAfterSave
      var result = root.parseResult(actionOutput.text)
      root.actionKind = ""
      root.actionPath = ""
      root.cancelling = false
      if (listProcess.running) root.refreshPending = true
      if (exitCode === 0 && result.ok) {
        if (completedKind === "save-options") {
          // The selected button shows the saved value without shifting the panel.
          root.message = ""
        } else if (completedKind === "add-profile" && result.added && result.added.length > 1) {
          root.message = strings.tn("result.addedCount", result.added.length)
            .arg(Commons.I18n.formatNumber(result.added.length)).arg(completedPath.split("/").pop())
        } else {
          root.message = result.message || strings.t("result.done")
        }
        root.errorMessage = ""
        if (completedKind === "save-credentials") root.closeCredentials()
        if (completedKind === "rename") root.closeRename()
        // The request can cross a successful activation while the backend
        // restores profile settings. Honour that late click as a disconnect.
        if (cancelled && !result.cancelled) Qt.callLater(function() { root.runAction("disconnect", completedPath) })
        else if (shouldConnect) Qt.callLater(function() { root.runAction("connect", completedPath) })
        else root.refresh()
      } else {
        root.errorMessage = result.error || String(actionError.text || strings.t("error.action")).trim()
        root.connectAfterSave = false
        root.refresh()
      }
    }
  }

  Timer {
    interval: 1000
    repeat: true
    running: root.opened && root.trafficDevices.length > 0
    triggeredOnStart: true
    onTriggered: {
      root.now = Date.now() / 1000
      if (trafficProcess.running) return
      trafficProcess.command = ["sh", "-c", root.trafficScript, "sh"].concat(root.trafficDevices)
      trafficProcess.running = true
    }
  }

  Process {
    id: trafficProcess
    running: false
    command: []
    stdout: StdioCollector { id: trafficOutput; waitForEnd: true }
    onExited: {
      var sampled = Date.now() / 1000
      var next = {}
      var lines = String(trafficOutput.text || "").split("\n")
      for (let index = 0; index < lines.length; index++) {
        const fields = lines[index].trim().split(/\s+/)
        if (fields.length < 3) continue
        const sample = { rx: Number(fields[1]), tx: Number(fields[2]), time: sampled }
        if (!isFinite(sample.rx) || !isFinite(sample.tx)) continue
        const previous = root.traffic[fields[0]]
        if (previous && sampled > previous.time && sample.rx >= previous.rx && sample.tx >= previous.tx) {
          sample.rxRate = (sample.rx - previous.rx) / (sampled - previous.time)
          sample.txRate = (sample.tx - previous.tx) / (sampled - previous.time)
        }
        next[fields[0]] = sample
      }
      root.traffic = next
    }
  }

  Timer {
    interval: root.refreshIntervalSec * 1000
    repeat: true
    running: true
    triggeredOnStart: true
    // Detect a cancelled installation even if the terminal closed without an IPC refresh.
    onTriggered: root.refresh(root.setupBusy)
  }

  BarIconButton {
    id: barButton
    anchors.fill: parent
    bar: root.bar
    text: root.connectionIcon
    // `active` paints the icon in the urgent color, so it flags problems only;
    // the glyph alone shows whether a profile is connected.
    active: root.shownError !== ""
    onPressed: function(buttonCode) {
      if (buttonCode === Qt.MiddleButton) root.refresh(true)
      else root.toggle()
    }
  }

  KeyboardPanel {
    id: popup
    anchorItem: barButton
    owner: root
    bar: root.bar
    open: root.opened
    focusTarget: keyCatcher
    contentWidth: popup.fittedContentWidth(Style.space(420))
    contentHeight: popup.fittedContentHeight(contentColumn.implicitHeight, Style.space(640))

    PanelKeyCatcher {
      id: keyCatcher
      anchors.fill: parent
      blocked: root.editPath !== "" || root.renamePath !== ""
      onCloseRequested: {
        if (root.optionsPath !== "") root.optionsPath = ""
        else root.close()
      }
      onTabRequested: function(direction) { root.switchPanel(direction) }
      onTextKey: function(text) {
        if (text === "r" || text === "R") {
          root.refreshFromPanel()
        } else if (text === "a" || text === "A") root.addProfile()
      }

      Flickable {
        anchors.fill: parent
        contentWidth: width
        contentHeight: contentColumn.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        interactive: contentHeight > height
        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

        Column {
          id: contentColumn
          width: parent.width
          spacing: Style.space(12)

          Item {
            id: header
            width: parent.width
            implicitHeight: hero.implicitHeight
            // The hero's components are reached through `header` rather than
            // `root`, matching how the first-party panels expose panel state.
            readonly property string iconText: root.connectionIcon
            readonly property bool canDisconnectAll: root.activeProfiles.length > 1 && !actionProcess.running
            readonly property color iconColor: root.anyActive ? root.foreground : root.dim
            function disconnectAll() { root.runAction("disconnect-all", "") }

            PanelHero {
              id: hero
              width: parent.width
              title: root.heroTitle()
              meta: root.heroMeta()
              foreground: root.foreground
              fontFamily: root.fontFamily
              iconComponent: Component {
                Text {
                  textFormat: Text.PlainText
                  text: header.iconText
                  color: header.iconColor
                  font.family: hero.fontFamily
                  font.pixelSize: Style.font.display
                }
              }
              trailingControl: Component {
                PanelActionButton {
                  visible: header.canDisconnectAll
                  iconText: "󰍃"
                  tooltipText: strings.t("action.disconnectAll")
                  foreground: hero.foreground
                  fontFamily: hero.fontFamily
                  onClicked: header.disconnectAll()
                }
              }
            }
          }

          Column {
            visible: root.showSetup
            width: parent.width
            spacing: Style.space(8)

            InfoLabel {
              width: parent.width
              text: !root.packagesChecked ? strings.t("setup.checking")
                : root.setupBusy ? strings.t("setup.busy")
                : root.packageCheckFailed ? strings.t("setup.checkFailed")
                : strings.t("setup.missing")
              wrapMode: Text.Wrap
              horizontalAlignment: Text.AlignHCenter
            }

            InfoValue {
              visible: root.missingPackages !== ""
              width: parent.width
              text: root.missingPackages.split(" ").join("\n")
              wrapMode: Text.Wrap
              elide: Text.ElideNone
              horizontalAlignment: Text.AlignHCenter
            }

            Button {
              anchors.horizontalCenter: parent.horizontalCenter
              visible: root.packagesChecked && !root.setupBusy
              enabled: !packageCheck.running && !actionProcess.running && !pickProcess.running
              text: root.packageCheckFailed ? strings.t("setup.retryCheck") : strings.t("setup.installPackages")
              foreground: root.foreground
              fontFamily: root.fontFamily
              bordered: true
              onClicked: root.refreshFromPanel()
            }
          }

          Text {
            visible: root.message !== "" || root.shownError !== ""
            width: parent.width
            textFormat: Text.PlainText
            text: root.shownError !== "" ? root.shownError : root.message
            color: root.shownError !== "" ? root.urgent : root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.bodySmall
            wrapMode: Text.WordWrap
          }

          PanelSeparator { visible: profileHeader.visible; width: parent.width; foreground: root.foreground }

          RowLayout {
            id: profileHeader
            visible: !root.showSetup || root.profiles.length > 0
            width: parent.width
            spacing: Style.space(8)

            PanelSectionHeader {
              Layout.fillWidth: true
              Layout.alignment: Qt.AlignVCenter
              text: strings.t("section.profiles")
              foreground: root.foreground
              fontFamily: root.fontFamily
            }

            PanelActionButton {
              visible: !root.showSetup && root.profiles.length > 0
              enabled: root.canAddProfile
              iconText: "󰐕"
              tooltipText: strings.t("action.addFiles")
              foreground: root.foreground
              fontFamily: root.fontFamily
              Layout.alignment: Qt.AlignVCenter
              onClicked: root.addProfile()
            }
          }

          Text {
            visible: root.showEmptyState
            textFormat: Text.PlainText
            width: parent.width
            text: strings.t("profiles.empty").arg(root.configDirectory)
            color: root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.body
            wrapMode: Text.WordWrap
            horizontalAlignment: Text.AlignHCenter
          }

          Button {
            visible: root.showEmptyState
            anchors.horizontalCenter: parent.horizontalCenter
            text: pickProcess.running ? strings.t("action.choosing") : strings.t("action.add")
            foreground: root.foreground
            fontFamily: root.fontFamily
            bordered: true
            enabled: root.canAddProfile
            onClicked: root.addProfile()
          }

          Column {
            width: parent.width
            spacing: Style.space(6)

            Repeater {
              model: root.profiles

              CursorSurface {
                id: profileItem
                required property var modelData
                readonly property bool pending: root.actionKind === "connect" && root.actionPath === modelData.path
                readonly property bool live: pending || modelData.active || modelData.state === "activating"
                readonly property bool optionsOpen: root.optionsPath === modelData.path
                readonly property bool confirmingDelete: root.deletePath === modelData.path
                readonly property var details: modelData.details || ({})
                width: parent.width
                implicitHeight: profileColumn.implicitHeight + Style.space(12)
                current: modelData.active
                foreground: root.foreground

                // Only the summary row toggles the connection; the details are read-only.
                MouseArea {
                  anchors.left: parent.left
                  anchors.right: parent.right
                  anchors.top: parent.top
                  height: profileColumn.y + profileRow.height + Style.space(6)
                  cursorShape: Qt.PointingHandCursor
                  onClicked: root.activate(profileItem.modelData)
                }

                ColumnLayout {
                  id: profileColumn
                  anchors.left: parent.left
                  anchors.right: parent.right
                  anchors.verticalCenter: parent.verticalCenter
                  anchors.leftMargin: Style.space(8)
                  anchors.rightMargin: Style.space(6)
                  spacing: Style.space(8)

                  RowLayout {
                    id: profileRow
                    Layout.fillWidth: true
                    spacing: Style.space(8)

                    Text {
                      id: profileIcon
                      textFormat: Text.PlainText
                      text: profileItem.live
                        ? root.shieldIcon(profileItem.modelData.state === "activated")
                        : (profileItem.modelData.auth === "password" ? "󰦝" : "󰄤")
                      color: profileItem.live ? root.foreground : root.dim
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.icon
                      Layout.alignment: Qt.AlignVCenter
                    }

                    ColumnLayout {
                      Layout.fillWidth: true
                      spacing: Style.space(1)

                      Text {
                        Layout.fillWidth: true
                        textFormat: Text.PlainText
                        text: profileItem.modelData.name
                        color: root.foreground
                        font.family: root.fontFamily
                        font.pixelSize: Style.font.body
                        font.bold: profileItem.modelData.active
                        elide: Text.ElideRight
                      }
                      Text {
                        Layout.fillWidth: true
                        textFormat: Text.PlainText
                        text: strings.t("profiles.summary").arg(root.authLabel(profileItem.modelData)).arg(root.statusLabel(profileItem.modelData))
                        color: profileItem.modelData.problems.length > 0 && !profileItem.live ? root.urgent : root.dim
                        font.family: root.fontFamily
                        font.pixelSize: Style.font.caption
                        elide: Text.ElideRight
                      }
                    }

                    PanelActionButton {
                      visible: !profileItem.live
                      enabled: !actionProcess.running && profileItem.modelData.problems.length === 0
                      iconText: "󰍂"
                      tooltipText: strings.t("action.connect")
                      foreground: root.foreground
                      fontFamily: root.fontFamily
                      Layout.alignment: Qt.AlignVCenter
                      onClicked: root.activate(profileItem.modelData)
                    }

                    PanelActionButton {
                      enabled: !actionProcess.running
                      iconText: "󰒓"
                      tooltipText: strings.t("action.options")
                      hasCursor: profileItem.optionsOpen
                      foreground: root.foreground
                      fontFamily: root.fontFamily
                      Layout.alignment: Qt.AlignVCenter
                      onClicked: root.toggleOptions(profileItem.modelData)
                    }

                    PanelActionButton {
                      visible: !profileItem.live
                      enabled: !actionProcess.running
                      iconText: "󰏫"
                      tooltipText: strings.t("action.rename")
                      foreground: root.foreground
                      fontFamily: root.fontFamily
                      Layout.alignment: Qt.AlignVCenter
                      onClicked: root.openRename(profileItem.modelData)
                    }

                    PanelActionButton {
                      visible: !profileItem.live && profileItem.modelData.requiredSecrets.length > 0
                      enabled: !actionProcess.running
                      iconText: "󰌆"
                      tooltipText: profileItem.modelData.auth === "certificate" ? strings.t("action.editPassphrase") : strings.t("action.editCredentials")
                      foreground: root.foreground
                      fontFamily: root.fontFamily
                      Layout.alignment: Qt.AlignVCenter
                      onClicked: root.openCredentials(profileItem.modelData, false)
                    }

                    PanelActionButton {
                      visible: !profileItem.live
                      enabled: !actionProcess.running
                      iconText: "󰆴"
                      tooltipText: profileItem.confirmingDelete
                        ? strings.t("action.confirmDelete").arg(root.sharedLabel(profileItem.modelData.relativePath))
                        : strings.t("action.delete")
                      foreground: profileItem.confirmingDelete ? root.urgent : root.foreground
                      fontFamily: root.fontFamily
                      Layout.alignment: Qt.AlignVCenter
                      onClicked: root.deleteProfile(profileItem.modelData)
                    }

                    PanelActionButton {
                      visible: profileItem.live
                      enabled: profileItem.pending ? !root.cancelling : !actionProcess.running
                      iconText: profileItem.pending ? "󰅖" : "󰍃"
                      tooltipText: profileItem.pending ? strings.t("action.cancelConnection") : strings.t("action.disconnect")
                      foreground: root.foreground
                      fontFamily: root.fontFamily
                      Layout.alignment: Qt.AlignVCenter
                      onClicked: root.activate(profileItem.modelData)
                    }
                  }

                  Loader {
                    active: profileItem.optionsOpen
                    visible: active
                    Layout.fillWidth: true
                    sourceComponent: ColumnLayout {
                      spacing: Style.space(6)

                      OptionRow {
                        profile: profileItem.modelData
                        optionKey: "splitTunnel"
                        label: strings.t("options.splitTunnel")
                        defaultOn: root.splitTunnel
                      }
                      OptionRow {
                        profile: profileItem.modelData
                        optionKey: "autoReconnect"
                        label: strings.t("options.autoReconnect")
                        defaultOn: root.autoReconnect
                      }
                      InfoLabel {
                        Layout.fillWidth: true
                        text: strings.t("options.nextConnection")
                        wrapMode: Text.WordWrap
                      }
                    }
                  }

                  GridLayout {
                    visible: profileItem.modelData.active && profileItem.modelData.details !== null
                    Layout.fillWidth: true
                    // Lines up with the profile name, past the status icon.
                    Layout.leftMargin: profileIcon.width + profileRow.spacing
                    Layout.rightMargin: Style.space(4)
                    // Two equal columns of label/value pairs: widths never follow the
                    // numbers, so values change in place instead of shifting the grid.
                    columns: 2
                    uniformCellWidths: true
                    columnSpacing: Style.space(20)
                    rowSpacing: Style.spacing.labelGap

                    DetailPair { label: strings.t("details.receiving"); value: root.rateText(profileItem.details.device, "rxRate") }
                    DetailPair { label: strings.t("details.sending"); value: root.rateText(profileItem.details.device, "txRate") }
                    DetailPair { label: strings.t("details.downloaded"); value: root.totalText(profileItem.details.device, "rx") }
                    DetailPair { label: strings.t("details.uploaded"); value: root.totalText(profileItem.details.device, "tx") }
                    DetailPair { label: strings.t("details.tunnelIp"); value: profileItem.details.address || "--" }
                    DetailPair {
                      label: strings.t("details.connected")
                      value: profileItem.details.since ? root.formatDuration(root.now - profileItem.details.since) : "--"
                    }
                    DetailPair {
                      Layout.columnSpan: 2
                      label: strings.t("details.server")
                      value: profileItem.details.server || "--"
                    }
                  }
                }
              }
            }
          }

          Column {
            visible: root.renamePath !== ""
            width: parent.width
            spacing: Style.space(8)

            PanelSeparator { width: parent.width; foreground: root.foreground }
            PanelSectionHeader {
              text: strings.t("section.profileName")
              foreground: root.foreground
              fontFamily: root.fontFamily
            }

            TextField {
              id: profileNameField
              width: parent.width
              foreground: root.foreground
              placeholderText: strings.t("field.profileName")
              text: root.renameText
              onTextChanged: root.renameText = text
              onAccepted: root.saveRename()
              Keys.onEscapePressed: root.closeRename()
            }

            Row {
              width: parent.width
              spacing: Style.space(8)

              Button {
                text: strings.t("action.saveName")
                foreground: root.foreground
                fontFamily: root.fontFamily
                bordered: true
                enabled: !actionProcess.running
                onClicked: root.saveRename()
              }
              Button {
                text: strings.t("action.cancel")
                foreground: root.foreground
                fontFamily: root.fontFamily
                onClicked: root.closeRename()
              }
            }
          }

          Column {
            visible: root.editPath !== ""
            width: parent.width
            spacing: Style.space(8)

            PanelSeparator { width: parent.width; foreground: root.foreground }
            PanelSectionHeader {
              text: (root.editFields.length === 1 && root.needs("cert-pass")
                ? strings.t("section.passphrase") : strings.t("section.credentials")).arg(root.sharedLabel(root.editName.toUpperCase()))
              foreground: root.foreground
              fontFamily: root.fontFamily
            }

            TextField {
              id: usernameField
              visible: root.needs("username")
              width: parent.width
              foreground: root.foreground
              placeholderText: strings.t("field.username")
              text: root.usernameText
              onTextChanged: root.usernameText = text
              onAccepted: passwordField.forceActiveFocus()
              Keys.onEscapePressed: root.closeCredentials()
            }

            TextField {
              id: passwordField
              visible: root.needs("password")
              width: parent.width
              foreground: root.foreground
              placeholderText: strings.t("field.password")
              password: true
              text: root.passwordText
              onTextChanged: root.passwordText = text
              onAccepted: root.needs("cert-pass") ? passphraseField.forceActiveFocus() : root.saveCredentials()
              Keys.onEscapePressed: root.closeCredentials()
            }

            TextField {
              id: passphraseField
              visible: root.needs("cert-pass")
              width: parent.width
              foreground: root.foreground
              placeholderText: strings.t("field.passphrase")
              password: true
              text: root.passphraseText
              onTextChanged: root.passphraseText = text
              onAccepted: root.saveCredentials()
              Keys.onEscapePressed: root.closeCredentials()
            }

            Row {
              width: parent.width
              spacing: Style.space(8)

              Button {
                text: root.connectAfterSave ? strings.t("action.saveConnect") : strings.t("action.saveKeyring")
                foreground: root.foreground
                fontFamily: root.fontFamily
                bordered: true
                enabled: !actionProcess.running
                onClicked: root.saveCredentials()
              }
              Button {
                text: strings.t("action.cancel")
                foreground: root.foreground
                fontFamily: root.fontFamily
                onClicked: root.closeCredentials()
              }
            }
          }
        }
      }
    }
  }

  component OptionRow: GridLayout {
    id: optionRow
    required property var profile
    required property string optionKey
    required property string label
    required property bool defaultOn
    readonly property var overrideValue: (profile.options || {})[optionKey]
    Layout.fillWidth: true
    columns: width >= title.implicitWidth + choices.implicitWidth + columnSpacing ? 2 : 1
    columnSpacing: Style.space(8)
    rowSpacing: Style.space(4)

    InfoValue {
      id: title
      text: optionRow.label
      horizontalAlignment: Text.AlignLeft
    }

    ButtonGroup {
      id: choices
      enabled: !actionProcess.running
      foreground: root.foreground
      fontFamily: root.fontFamily
      value: optionRow.overrideValue === true ? "on" : optionRow.overrideValue === false ? "off" : "default"
      options: [
        { value: "default", label: optionRow.defaultOn ? strings.t("options.defaultOn") : strings.t("options.defaultOff") },
        { value: "on", label: strings.t("options.on") },
        { value: "off", label: strings.t("options.off") }
      ]
      onChanged: function(choice) {
        if (choice !== value) root.saveOption(optionRow.profile.path, optionRow.optionKey, choice)
      }
    }
  }

  component InfoLabel: Text {
    textFormat: Text.PlainText
    color: root.foreground
    opacity: 0.6
    font.family: root.fontFamily
    font.pixelSize: Style.font.bodySmall
  }

  component InfoValue: Text {
    textFormat: Text.PlainText
    color: root.foreground
    font.family: root.fontFamily
    font.pixelSize: Style.font.bodySmall
    horizontalAlignment: Text.AlignRight
    elide: Text.ElideMiddle
    Layout.fillWidth: true
  }

  component DetailPair: RowLayout {
    id: pair
    property string label: ""
    property string value: "--"
    Layout.fillWidth: true
    spacing: Style.space(8)

    InfoLabel { text: pair.label }
    InfoValue { text: pair.value }
  }
}

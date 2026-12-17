import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui

Panel {
  id: root
  moduleName: "io.github.geidelguerra.opencode-expense"
  ipcTarget: "io.github.geidelguerra.opencode-expense"
  manageIpc: false

  // Items inside the panel's lazily built content, null until it first opens.
  readonly property Item panelFlick: panel.loadedContent ? panel.loadedContent.panelFlick : null
  readonly property Item hero: panel.loadedContent ? panel.loadedContent.hero : null
  readonly property Item column: panel.loadedContent ? panel.loadedContent.column : null

  readonly property color foreground: bar ? bar.foreground : Commons.Color.foreground
  readonly property color urgent: bar ? bar.urgent : Commons.Color.urgent
  readonly property color dim: Qt.darker(foreground, 1.55)
  readonly property color track: Style.selectedFillFor(foreground, Commons.Color.accent)
  readonly property string fontFamily: bar ? bar.fontFamily : Style.font.family

  readonly property string pluginDir: decodeURIComponent(Qt.resolvedUrl(".").toString().replace(/^file:\/\//, ""))
  readonly property string collectorPath: pluginDir + "/collect.py"
  // Hard ceiling before JSON.parse; the collector's own report cap is the
  // real protection.
  readonly property int panelTextCap: 2097152

  Commons.Translations {
    id: strings
    directory: Qt.resolvedUrl("i18n")
  }

  property var report: ({})
  property string loadError: ""
  property bool loading: false
  // Ages and countdowns read this, so an open panel keeps telling the truth.
  property double nowMs: Date.now()
  // updatedAt from the collector, in milliseconds since the epoch.
  property double lastUpdatedAt: 0
  property bool lastRunParsed: false
  // Monotonic-ish ticks for the watchdog, so suspend/resume or an NTP jump
  // cannot skip a hung collector forever.
  property int collectorElapsedSec: 0
  property bool collectorTimedOut: false

  readonly property var month: root.report && typeof root.report.month === "object" && root.report.month !== null
    ? root.report.month : null
  readonly property bool hasMonth: root.month !== null
  readonly property string source: root.report && typeof root.report.source === "string"
    ? root.report.source : ""
  readonly property bool consoleSource: root.source === "console"
  readonly property real monthRequests: root.month ? root.num(root.month.requests) : 0
  readonly property string monthAsOf: root.month && typeof root.month.asOf === "string"
    ? root.month.asOf : ""
  readonly property string asOfText: {
    if (!root.consoleSource || root.monthAsOf === "") return ""
    var date = new Date(root.monthAsOf)
    if (isNaN(date.getTime())) return ""
    return strings.t("asOf").arg(Qt.formatDateTime(date, "h:mm AP"))
  }
  readonly property string sourceText: {
    if (!root.hasMonth || root.source === "") return ""
    return root.consoleSource
      ? strings.t("consoleSource") + (root.asOfText !== "" ? " · " + root.asOfText : "")
      : strings.t("localEstimate")
  }
  readonly property string monthLabel: {
    if (root.month && typeof root.month.label === "string" && root.month.label !== "")
      return root.month.label
    return Qt.formatDateTime(new Date(), "MMMM yyyy")
  }
  readonly property double monthCost: root.month ? root.num(root.month.cost) : 0
  readonly property var tokenData: root.month && typeof root.month.tokens === "object" && root.month.tokens !== null
    ? root.month.tokens : ({})
  readonly property double tokenTotal: root.num(root.tokenData.total)
  readonly property var goLimits: {
    var go = root.report ? root.report.go : null
    if (!go || typeof go !== "object" || !Array.isArray(go.limits)) return []
    return go.limits
  }
  readonly property bool hasGo: root.goLimits.length > 0
  readonly property string goError: root.report && typeof root.report.goError === "string" ? root.report.goError : ""

  readonly property var models: root.report && Array.isArray(root.report.models) ? root.report.models : []
  readonly property string modelsError: root.report && typeof root.report.modelsError === "string"
    ? root.report.modelsError : ""
  // Sorted here as well as in the collector, so an older record still reads
  // in the order the money went.
  readonly property var sortedModels: {
    var list = root.models.slice(0)
    list.sort(function(left, right) {
      var leftCost = root.num(left ? left.cost : 0)
      var rightCost = root.num(right ? right.cost : 0)
      if (leftCost !== rightCost) return rightCost - leftCost
      var leftTokens = left && left.tokens ? root.num(left.tokens.total) : 0
      var rightTokens = right && right.tokens ? root.num(right.tokens.total) : 0
      return rightTokens - leftTokens
    })
    return list
  }
  readonly property var visibleModels: root.sortedModels.slice(0, 12)
  // The collector may cap its list; prefer its truthful total when present.
  readonly property int totalModelCount: {
    var reported = root.report ? root.num(root.report.modelsTotal) : 0
    return Math.max(root.sortedModels.length, reported)
  }
  readonly property int hiddenModelCount: Math.max(0, root.totalModelCount - 12)

  readonly property real modelRequestsCol: Style.space(62)
  readonly property real modelInputCol: Style.space(58)
  readonly property real modelCacheReadCol: Style.space(74)
  readonly property real modelCacheWriteCol: Style.space(74)
  readonly property real modelOutputCol: Style.space(58)
  readonly property real modelCostCol: Style.space(62)
  readonly property real modelColSpacing: Style.space(8)

  readonly property var budget: root.report && root.report.budget
    && typeof root.report.budget === "object" ? root.report.budget : null
  readonly property real budgetLimit: root.budget ? root.num(root.budget.limit) : 0
  readonly property real budgetSpent: root.budget ? root.num(root.budget.spent) : 0
  readonly property real budgetRemaining: root.budget
    ? root.num(root.budget.remaining) : 0
  readonly property bool hasBudget: root.budget !== null && root.budgetLimit > 0
  readonly property bool budgetAlarming: root.hasBudget && root.budgetLimit > 0
    && root.budgetSpent / root.budgetLimit >= 0.9
  readonly property string budgetError: root.report && typeof root.report.budgetError === "string"
    ? root.report.budgetError : ""

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  function num(value) {
    var parsed = Number(value)
    return isFinite(parsed) ? parsed : 0
  }

  function clamp(value, low, high) {
    return Math.max(low, Math.min(high, value))
  }

  function formatCost(value) {
    var amount = Number(value)
    if (!isFinite(amount)) amount = 0
    return "$" + (Math.round(amount * 100) / 100).toFixed(2)
  }

  function compactTokens(value) {
    var count = Math.max(0, Math.round(root.num(value)))
    if (count >= 1000000000) return (count / 1000000000).toFixed(2) + "B"
    if (count >= 1000000) return (count / 1000000).toFixed(1) + "M"
    if (count >= 1000) return (count / 1000).toFixed(1) + "K"
    return String(count)
  }

  function grouped(value) {
    var count = Math.max(0, Math.round(root.num(value)))
    return count.toLocaleString(Qt.locale(Commons.I18n.formatLocale), "f", 0)
  }

  function modelRequests(model) {
    if (!model) return 0
    if (model.requests !== undefined && model.requests !== null) return root.num(model.requests)
    return root.num(model.steps)
  }

  function consoleTokens(value) {
    var count = Math.max(0, Math.round(root.num(value)))
    if (count === 0) return "-"
    if (count >= 1000000000) return (count / 1000000000).toFixed(2) + "B"
    if (count >= 1000000) return (count / 1000000).toFixed(1) + "M"
    if (count >= 1000) return (count / 1000).toFixed(1) + "k"
    return String(count)
  }

  function formatModelCost(value) {
    var amount = Math.max(0, root.num(value))
    if (amount > 0 && amount < 0.01) return "< $0.01"
    return root.formatCost(amount)
  }

  // The budget resets at a UTC midnight; read its date parts directly so a
  // western timezone does not show the previous day.
  function budgetResetDate() {
    var iso = root.budget ? String(root.budget.resetsAt || "") : ""
    var parts = iso.match(/^(\d{4})-(\d{2})-(\d{2})/)
    if (!parts) return ""
    var months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
                  "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    var month = parseInt(parts[2], 10)
    if (!(month >= 1 && month <= 12)) return ""
    return months[month - 1] + " " + parseInt(parts[3], 10) + ", " + parts[1]
  }

  function budgetFooter() {
    var text = root.formatCost(root.budgetSpent) + " " + strings.t("spent")
    var date = root.budgetResetDate()
    if (date !== "") text += " · " + strings.t("resets") + " " + date
    return text
  }

  function budgetErrorText() {
    var error = String(root.budgetError || "")
    if (error === "" || error === "Budget unavailable") return strings.t("budgetUnavailable")
    return strings.t("budgetUnavailable") + " · " + error
  }

  readonly property var modelTotals: {
    // Every row, not just the twelve shown: the Total must reconcile with
    // the month even when the rest is behind "and N more".
    var totals = { steps: 0, requests: 0, cost: 0, input: 0, cacheRead: 0, cacheWrite: 0, output: 0 }
    for (var i = 0; i < root.sortedModels.length; i++) {
      var item = root.sortedModels[i] || {}
      var counts = item.tokens && typeof item.tokens === "object" ? item.tokens : ({})
      totals.requests += root.modelRequests(item)
      totals.steps += root.modelRequests(item)
      totals.cost += root.num(item.cost)
      totals.input += root.num(counts.input)
      totals.cacheRead += root.num(counts.cacheRead)
      totals.cacheWrite += root.num(counts.cacheWrite)
      totals.output += root.num(counts.output)
    }
    return totals
  }

  function modelSubtitle(model) {
    if (!model) return ""
    var provider = String(model.provider || "")
    var variant = String(model.variant || "")
    var parts = []
    if (provider !== "") parts.push(provider)
    if (variant !== "" && variant !== "default") parts.push(variant)
    return parts.join(" · ")
  }

  function modelTooltip(model, share) {
    if (!model) return ""
    var lines = []
    var subtitle = root.modelSubtitle(model)
    lines.push(String(model.id || "") + (subtitle !== "" ? " · " + subtitle : ""))
    var costLine = root.formatModelCost(model.cost)
    if (root.monthCost > 0) costLine += " · " + Math.round(root.num(share)) + "%"
    lines.push(costLine)
    lines.push(root.consoleSource ? strings.t("consoleUsage") : strings.t("localEstimate"))
    if (root.consoleSource && root.asOfText !== "") lines.push(root.asOfText)
    var requestLine = root.grouped(root.modelRequests(model)) + " " + strings.t("requests").toLowerCase()
    if (!root.consoleSource) requestLine += " (" + strings.t("stepsNote") + ")"
    lines.push(requestLine)
    var counts = model.tokens || {}
    lines.push(strings.t("input") + ": " + root.fullTokens(counts.input))
    lines.push(strings.t("output") + ": " + root.fullTokens(counts.output))
    lines.push(strings.t("reasoning") + ": " + root.fullTokens(counts.reasoning))
    lines.push(strings.t("cacheRead") + ": " + root.fullTokens(counts.cacheRead))
    lines.push(strings.t("cacheWrite") + ": " + root.fullTokens(counts.cacheWrite))
    return lines.join("\n")
  }

  function fullTokens(value) {
    var count = Math.max(0, Math.round(root.num(value)))
    if (Commons.I18n && typeof Commons.I18n.formatNumber === "function")
      return Commons.I18n.formatNumber(count, 0)
    return String(count)
  }

  function formatDuration(ms) {
    if (!(ms > 0)) return strings.t("durationNow")
    var minutes = Math.floor(ms / 60000)
    var hours = Math.floor(minutes / 60)
    var days = Math.floor(hours / 24)
    if (days > 0) return strings.t("durationDays").arg(days).arg(hours % 24)
    if (hours > 0) return strings.t("durationHours").arg(hours).arg(minutes % 60)
    return strings.t("durationMinutes").arg(Math.max(1, minutes))
  }

  function updatedAge() {
    if (!(root.lastUpdatedAt > 0)) return ""
    var elapsed = root.nowMs - root.lastUpdatedAt
    if (elapsed < 60000) return strings.t("justNow")
    var minutes = Math.floor(elapsed / 60000)
    if (minutes < 60) return strings.t("minutesAgo").arg(minutes)
    var hours = Math.floor(minutes / 60)
    if (hours < 48) return strings.t("hoursAgo").arg(hours)
    return strings.t("daysAgo").arg(Math.floor(hours / 24))
  }

  function limitLabel(limit) {
    var id = limit ? String(limit.id || "") : ""
    if (id === "rolling") return strings.t("goRolling")
    if (id === "weekly") return strings.t("goWeekly")
    if (id === "monthly") return strings.t("goMonthly")
    return limit && limit.label ? String(limit.label) : strings.t("goLimits")
  }

  function resetText(limit) {
    if (!limit) return strings.t("resetting")
    var at = Date.parse(String(limit.resetsAt || ""))
    if (!isFinite(at)) return strings.t("resetting")
    var remaining = at - root.nowMs
    if (!(remaining > 0)) return strings.t("resetting")
    return strings.t("resetsIn").arg(root.formatDuration(remaining))
      + " · " + Qt.formatDateTime(new Date(at), "ddd d MMM HH:mm")
  }

  function goErrorDetail() {
    var error = String(root.goError || "")
    if (error === "" || error === "No OpenCode Go key") return strings.t("noKey")
    if (error === "Go limits unavailable") return ""
    return error
  }

  function barTooltip() {
    var parts = []
    if (root.hasMonth) {
      parts.push(root.monthLabel + " · " + root.formatCost(root.monthCost))
      parts.push(root.grouped(root.monthRequests) + " " + strings.t("requests").toLowerCase())
    } else {
      parts.push(strings.t("loading"))
    }
    if (root.hasBudget) {
      parts.push(strings.t("monthlyBudget") + " " + root.formatCost(root.budgetRemaining)
        + " " + strings.t("left") + " " + root.formatCost(root.budgetLimit))
    }
    if (root.hasGo) {
      var monthly = null
      for (var i = 0; i < root.goLimits.length; i++) {
        if (String(root.goLimits[i].id || "") === "monthly") monthly = root.goLimits[i]
      }
      if (monthly) parts.push(strings.t("goMonthly") + " " + Math.round(root.num(monthly.percent)) + "%")
    } else if (root.goError !== "") {
      parts.push(root.goError === "No OpenCode Go key" ? strings.t("noKey") : strings.t("goUnavailable"))
    }
    return parts.join(" · ")
  }

  function refresh() {
    if (collector.running) return
    root.loading = true
    root.lastRunParsed = false
    root.collectorTimedOut = false
    root.collectorElapsedSec = 0
    collector.running = true
  }

  function applyData(text) {
    var output = String(text || "")
    if (output.length > root.panelTextCap) {
      root.loadError = strings.t("loadFailed")
      root.lastRunParsed = false
      root.loading = false
      return
    }
    var parsed = null
    try {
      parsed = JSON.parse(output)
    } catch (error) {
      parsed = null
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)
        || !parsed.month || typeof parsed.month !== "object" || Array.isArray(parsed.month)
        || !parsed.month.tokens || typeof parsed.month.tokens !== "object"
        || Array.isArray(parsed.month.tokens)) {
      root.loadError = root.collectorTimedOut ? strings.t("collectorTimeout") : strings.t("loadFailed")
      root.lastRunParsed = false
      root.loading = false
      return
    }
    // Keep the last good reading on a bad run; only replace it with this one.
    root.report = parsed
    root.lastUpdatedAt = root.num(parsed.updatedAt)
    root.loadError = parsed.ok === false ? strings.t("loadFailed") : ""
    root.lastRunParsed = true
    root.loading = false
  }

  onOpenedChanged: if (opened) {
    nowMs = Date.now()
    refresh()
    Qt.callLater(function() {
      if (root.panelFlick) root.panelFlick.contentY = 0
      if (panel.loadedContent) panel.loadedContent.forceActiveFocus()
    })
  }

  Timer {
    id: refreshTimer
    interval: Math.max(30, Number(root.setting("refreshIntervalSec", 120))) * 1000
    running: true
    repeat: true
    triggeredOnStart: true
    onTriggered: root.refresh()
  }

  Timer {
    interval: 30000
    running: root.opened
    repeat: true
    onTriggered: root.nowMs = Date.now()
  }

  Process {
    id: collector
    command: ["python3", root.collectorPath]
    running: false
    stdout: StdioCollector {
      id: collectorOut
      waitForEnd: true
      onStreamFinished: root.applyData(text)
    }
    stderr: StdioCollector {
      waitForEnd: true
    }
    onExited: function(exitCode) {
      root.loading = false
      root.collectorElapsedSec = 0
      collectKillTimer.stop()
      collectReapTimer.stop()
      if (exitCode !== 0 && !root.lastRunParsed)
        root.loadError = root.collectorTimedOut ? strings.t("collectorTimeout") : strings.t("collectorFailed")
    }
  }

  // The collector has a 45 s global budget, so 60 s of ticks is only a real
  // hang. Ticks do not jump when the machine suspends.
  Timer {
    id: collectWatchdog
    interval: 1000
    repeat: true
    running: collector.running
    onTriggered: {
      if (!collector.running) return
      root.collectorElapsedSec += 1
      if (root.collectorTimedOut) return
      if (root.collectorElapsedSec < 60) return
      root.collectorTimedOut = true
      root.loadError = strings.t("collectorTimeout")
      collector.signal(15)
      collectKillTimer.restart()
    }
  }

  Timer {
    id: collectKillTimer
    interval: 3000
    repeat: false
    onTriggered: {
      if (!collector.running) return
      collector.signal(9)
      collectReapTimer.restart()
    }
  }

  // SIGKILL should end it; this is only the last resort if the process is
  // somehow still reported running.
  Timer {
    id: collectReapTimer
    interval: 2000
    repeat: false
    onTriggered: {
      if (collector.running) {
        collector.running = false
        root.loading = false
      }
    }
  }

  ShellIpc {
    target: root.ipcTarget
    function open(): void { root.open() }
    function close(): void { root.close() }
    function show(): void { root.open() }
    function hide(): void { root.close() }
    function toggle(): void { root.toggle() }
    function refresh(): string { root.refresh(); return "ok" }
  }

  TextMetrics {
    id: costMetrics
    font.family: root.fontFamily
    font.pixelSize: Style.bar.iconFont
    text: button.labelText
  }

  BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: ""
    iconComponent: Component {
      OpencodeIcon {
        color: root.foreground
        size: Style.bar.iconCanvas
      }
    }
    labelText: button.vertical ? "" : (root.hasMonth ? root.formatCost(root.monthCost) : "$—")
    // The glyph, the label, and the button's own horizontal margins.
    slotSize: button.vertical || ("labelExtent" in button)
      ? Style.bar.iconSlot
      : Math.ceil(costMetrics.advanceWidth) + Style.bar.iconCanvas + Style.space(4) + Style.space(17)
    tooltipText: root.barTooltip()
    active: root.budgetAlarming
    dimmed: root.loadError !== "" && !root.hasMonth
    onPressed: function(buttonCode) {
      if (buttonCode === Qt.RightButton || buttonCode === Qt.MiddleButton) root.refresh()
      else root.toggle()
    }
  }

  KeyboardPanel {
    id: panel
    anchorItem: button
    owner: root
    bar: root.bar
    open: root.opened
    focusTarget: panel.loadedContent
    contentWidth: panel.fittedContentWidth(Style.space(660))
    contentHeight: panel.fittedContentHeight(panel.loadedContentHeight, Style.space(760))

    content: PanelKeyCatcher {
      id: keyCatcher
      property alias panelFlick: panelFlick
      property alias hero: hero
      property alias column: column
      implicitHeight: column.implicitHeight
      anchors.fill: parent

      onMoveRequested: function(dx, dy) {
        if (dy === 0 || !panelFlick) return
        panelFlick.contentY = root.clamp(
          panelFlick.contentY + dy * Style.space(44),
          0,
          Math.max(0, panelFlick.contentHeight - panelFlick.height))
      }
      onCloseRequested: root.close()
      onTextKey: function(text) {
        if (text === "r" || text === "R") root.refresh()
      }

      Flickable {
        id: panelFlick
        anchors.fill: parent
        contentWidth: width
        contentHeight: column.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.VerticalFlick
        interactive: contentHeight > height
        ScrollBar.vertical: ScrollBar {
          policy: ScrollBar.AsNeeded
        }

        Column {
          id: column
          width: panelFlick.width - (panelFlick.interactive ? Style.space(10) : 0)
          spacing: Style.space(12)

          PanelHero {
            id: hero
            width: parent.width
            title: strings.t("title")
            meta: root.monthLabel
            foreground: root.foreground
            fontFamily: root.fontFamily

            iconComponent: Component {
              OpencodeIcon {
                color: root.foreground
                size: Style.font.display
              }
            }
          }

          Column {
            width: parent.width
            spacing: Style.space(2)

            Text {
              textFormat: Text.PlainText
              text: root.hasMonth ? root.formatCost(root.monthCost) : "—"
              color: root.foreground
              font.family: root.fontFamily
              font.pixelSize: Math.round(Style.font.display * 1.9)
              font.bold: true
            }

            Text {
              textFormat: Text.PlainText
              width: parent.width
              text: root.hasMonth
                ? root.grouped(root.monthRequests) + " " + strings.t("requests").toLowerCase()
                  + " · " + root.compactTokens(root.tokenTotal) + " " + strings.t("tokens").toLowerCase()
                : (root.loading ? strings.t("loading") : strings.t("loadFailed"))
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              elide: Text.ElideRight
            }

            Text {
              width: parent.width
              textFormat: Text.PlainText
              visible: root.hasMonth && root.sourceText !== ""
              text: root.sourceText
              color: root.consoleSource ? root.dim : root.urgent
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              elide: Text.ElideRight
            }
          }

          Rectangle {
            id: budgetCard
            width: parent.width
            visible: root.hasBudget
            implicitHeight: budgetColumn.implicitHeight + Style.space(14) * 2
            radius: Style.cornerRadius
            color: Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.04)
            border.width: Math.max(1, Math.round(Style.space(1)))
            border.color: Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.12)

            Column {
              id: budgetColumn
              anchors.left: parent.left
              anchors.right: parent.right
              anchors.leftMargin: Style.space(14)
              anchors.rightMargin: Style.space(14)
              anchors.verticalCenter: parent.verticalCenter
              spacing: Style.space(8)

              Text {
                width: parent.width
                textFormat: Text.PlainText
                text: strings.t("monthlyBudget")
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
              }

              RowLayout {
                width: parent.width
                spacing: Style.space(8)

                Text {
                  textFormat: Text.PlainText
                  text: root.formatCost(root.budgetRemaining)
                  color: root.foreground
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.title
                  font.bold: true
                }

                Text {
                  Layout.fillWidth: true
                  Layout.alignment: Qt.AlignRight | Qt.AlignBottom
                  textFormat: Text.PlainText
                  text: strings.t("leftOf").arg(root.formatCost(root.budgetLimit))
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.bodySmall
                  horizontalAlignment: Text.AlignRight
                  elide: Text.ElideRight
                }
              }

              Meter {
                width: parent.width
                value: root.budgetLimit > 0 ? root.clamp(root.budgetSpent / root.budgetLimit, 0, 1) : 0
                alarming: root.budgetAlarming
                thickness: Math.max(Style.space(5), Math.round(Style.spacing.controlHeight * 0.16))
              }

              Text {
                width: parent.width
                textFormat: Text.PlainText
                text: root.budgetFooter()
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.bodySmall
                elide: Text.ElideRight
              }
            }
          }

          Text {
            width: parent.width
            textFormat: Text.PlainText
            visible: !root.hasBudget && root.budgetError !== ""
            text: root.budgetErrorText()
            color: root.urgent
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            wrapMode: Text.WordWrap
          }

          PanelSeparator {
            foreground: root.foreground
          }

          Column {
            id: modelSection
            width: parent.width
            spacing: Style.space(8)
            visible: root.visibleModels.length > 0

            PanelSectionHeader {
              text: strings.t("modelsTitle")
              foreground: root.foreground
              fontFamily: root.fontFamily
            }

            RowLayout {
              width: parent.width
              spacing: root.modelColSpacing

              Text {
                Layout.fillWidth: true
                textFormat: Text.PlainText
                text: strings.t("model")
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
                elide: Text.ElideRight
              }

              Text {
                Layout.preferredWidth: root.modelRequestsCol
                textFormat: Text.PlainText
                text: strings.t("requests")
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
                horizontalAlignment: Text.AlignRight
              }

              Text {
                Layout.preferredWidth: root.modelInputCol
                textFormat: Text.PlainText
                text: strings.t("input")
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
                horizontalAlignment: Text.AlignRight
              }

              Text {
                Layout.preferredWidth: root.modelCacheReadCol
                textFormat: Text.PlainText
                text: strings.t("cacheReadHeader")
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
                horizontalAlignment: Text.AlignRight
              }

              Text {
                Layout.preferredWidth: root.modelCacheWriteCol
                textFormat: Text.PlainText
                text: strings.t("cacheWriteHeader")
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
                horizontalAlignment: Text.AlignRight
              }

              Text {
                Layout.preferredWidth: root.modelOutputCol
                textFormat: Text.PlainText
                text: strings.t("output")
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
                horizontalAlignment: Text.AlignRight
              }

              Text {
                Layout.preferredWidth: root.modelCostCol
                textFormat: Text.PlainText
                text: strings.t("cost")
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
                horizontalAlignment: Text.AlignRight
              }
            }

            Repeater {
              model: root.visibleModels

              ModelRow {
                required property var modelData
                width: modelSection.width
                model: modelData
                share: root.monthCost > 0 ? root.num(modelData.cost) / root.monthCost * 100 : 0
              }
            }

            Text {
              width: parent.width
              textFormat: Text.PlainText
              visible: root.hiddenModelCount > 0
              text: strings.t("andMore").arg(root.hiddenModelCount)
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
            }

            PanelSeparator {
              foreground: root.foreground
            }

            RowLayout {
              width: parent.width
              spacing: root.modelColSpacing

              Text {
                Layout.fillWidth: true
                textFormat: Text.PlainText
                text: strings.t("tokenTotal")
                color: root.foreground
                font.family: root.fontFamily
                font.pixelSize: Style.font.bodySmall
                font.bold: true
                elide: Text.ElideRight
              }

              Text {
                Layout.preferredWidth: root.modelRequestsCol
                textFormat: Text.PlainText
                text: root.grouped(root.modelTotals.requests)
                color: root.foreground
                font.family: root.fontFamily
                font.pixelSize: Style.font.bodySmall
                font.bold: true
                horizontalAlignment: Text.AlignRight
              }

              Text {
                Layout.preferredWidth: root.modelInputCol
                textFormat: Text.PlainText
                text: root.consoleTokens(root.modelTotals.input)
                color: root.foreground
                font.family: root.fontFamily
                font.pixelSize: Style.font.bodySmall
                font.bold: true
                horizontalAlignment: Text.AlignRight
              }

              Text {
                Layout.preferredWidth: root.modelCacheReadCol
                textFormat: Text.PlainText
                text: root.consoleTokens(root.modelTotals.cacheRead)
                color: root.foreground
                font.family: root.fontFamily
                font.pixelSize: Style.font.bodySmall
                font.bold: true
                horizontalAlignment: Text.AlignRight
              }

              Text {
                Layout.preferredWidth: root.modelCacheWriteCol
                textFormat: Text.PlainText
                text: root.consoleTokens(root.modelTotals.cacheWrite)
                color: root.foreground
                font.family: root.fontFamily
                font.pixelSize: Style.font.bodySmall
                font.bold: true
                horizontalAlignment: Text.AlignRight
              }

              Text {
                Layout.preferredWidth: root.modelOutputCol
                textFormat: Text.PlainText
                text: root.consoleTokens(root.modelTotals.output)
                color: root.foreground
                font.family: root.fontFamily
                font.pixelSize: Style.font.bodySmall
                font.bold: true
                horizontalAlignment: Text.AlignRight
              }

              Text {
                Layout.preferredWidth: root.modelCostCol
                textFormat: Text.PlainText
                text: root.formatModelCost(root.modelTotals.cost)
                color: root.foreground
                font.family: root.fontFamily
                font.pixelSize: Style.font.bodySmall
                font.bold: true
                horizontalAlignment: Text.AlignRight
              }
            }

            Text {
              width: parent.width
              textFormat: Text.PlainText
              visible: root.modelsError !== ""
              text: root.modelsError
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.bodySmall
              elide: Text.ElideRight
            }
          }

          PanelSeparator {
            foreground: root.foreground
          }

          PanelSectionHeader {
            text: strings.t("goLimits")
            foreground: root.foreground
            fontFamily: root.fontFamily
          }

          Column {
            id: goColumn
            width: parent.width
            spacing: Style.space(10)

            Repeater {
              model: root.goLimits
              LimitRow {
                required property var modelData
                width: goColumn.width
                limit: modelData
              }
            }

            Column {
              width: parent.width
              spacing: Style.space(3)
              visible: !root.hasGo

              Text {
                width: parent.width
                textFormat: Text.PlainText
                text: strings.t("goUnavailable")
                color: root.foreground
                font.family: root.fontFamily
                font.pixelSize: Style.font.bodySmall
              }

              Text {
                width: parent.width
                textFormat: Text.PlainText
                text: root.goErrorDetail()
                visible: text !== ""
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                wrapMode: Text.WordWrap
              }
            }
          }

          PanelSeparator {
            foreground: root.foreground
          }

          PanelSectionHeader {
            text: strings.t("tokens")
            foreground: root.foreground
            fontFamily: root.fontFamily
          }

          TokenRow {
            width: column.width
            label: strings.t("tokenTotal")
            count: root.tokenTotal
            strong: true
          }

          TokenRow {
            width: column.width
            label: strings.t("input")
            count: root.num(root.tokenData.input)
          }

          TokenRow {
            width: column.width
            label: strings.t("output")
            count: root.num(root.tokenData.output)
          }

          TokenRow {
            width: column.width
            visible: !root.consoleSource
            label: strings.t("reasoning")
            count: root.num(root.tokenData.reasoning)
          }

          TokenRow {
            width: column.width
            label: strings.t("cacheRead")
            count: root.num(root.tokenData.cacheRead)
          }

          TokenRow {
            width: column.width
            label: strings.t("cacheWrite")
            count: root.num(root.tokenData.cacheWrite)
          }
          PanelSeparator {
            foreground: root.foreground
          }

          Column {
            width: parent.width
            spacing: Style.space(3)

            Text {
              width: parent.width
              textFormat: Text.PlainText
              text: root.lastUpdatedAt > 0
                ? strings.t("updated").arg(root.updatedAge())
                : (root.loading ? strings.t("loading") : strings.t("loadFailed"))
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              horizontalAlignment: Text.AlignHCenter
              elide: Text.ElideRight
            }

            Text {
              width: parent.width
              textFormat: Text.PlainText
              text: strings.t("refreshHint")
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              horizontalAlignment: Text.AlignHCenter
              elide: Text.ElideRight
            }

            Text {
              width: parent.width
              textFormat: Text.PlainText
              visible: root.loadError !== ""
              text: root.loadError
              color: root.urgent
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              horizontalAlignment: Text.AlignHCenter
              wrapMode: Text.WordWrap
            }
          }
        }
      }
    }
  }

  // One row of the model table: the Console's columns, in the same order and
  // with the same widths as the header above it.
  component ModelRow: Item {
    id: modelRow
    property var model: null
    property real share: 0

    readonly property real cost: model ? root.num(model.cost) : 0
    readonly property bool free: !(cost > 0)
    readonly property var counts: model && model.tokens && typeof model.tokens === "object" ? model.tokens : ({})

    width: parent ? parent.width : 0
    implicitHeight: modelLine.implicitHeight + Style.space(8)
    opacity: free ? 0.6 : 1

    RowLayout {
      id: modelLine
      anchors.left: parent.left
      anchors.right: parent.right
      anchors.verticalCenter: parent.verticalCenter
      spacing: root.modelColSpacing

      Column {
        Layout.fillWidth: true
        spacing: Style.space(1)

        Text {
          width: parent.width
          textFormat: Text.PlainText
          text: modelRow.model ? String(modelRow.model.id || "") : ""
          color: root.foreground
          font.family: root.fontFamily
          font.pixelSize: Style.font.bodySmall
          font.bold: true
          elide: Text.ElideRight
        }

        Text {
          width: parent.width
          textFormat: Text.PlainText
          text: root.modelSubtitle(modelRow.model)
          visible: text !== ""
          color: root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          elide: Text.ElideRight
        }
      }

      Text {
        Layout.preferredWidth: root.modelRequestsCol
        textFormat: Text.PlainText
        text: root.grouped(root.modelRequests(modelRow.model))
        color: root.foreground
        font.family: root.fontFamily
        font.pixelSize: Style.font.bodySmall
        horizontalAlignment: Text.AlignRight
      }

      Text {
        Layout.preferredWidth: root.modelInputCol
        textFormat: Text.PlainText
        text: root.consoleTokens(modelRow.counts.input)
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.bodySmall
        horizontalAlignment: Text.AlignRight
      }

      Text {
        Layout.preferredWidth: root.modelCacheReadCol
        textFormat: Text.PlainText
        text: root.consoleTokens(modelRow.counts.cacheRead)
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.bodySmall
        horizontalAlignment: Text.AlignRight
      }

      Text {
        Layout.preferredWidth: root.modelCacheWriteCol
        textFormat: Text.PlainText
        text: root.consoleTokens(modelRow.counts.cacheWrite)
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.bodySmall
        horizontalAlignment: Text.AlignRight
      }

      Text {
        Layout.preferredWidth: root.modelOutputCol
        textFormat: Text.PlainText
        text: root.consoleTokens(modelRow.counts.output)
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.bodySmall
        horizontalAlignment: Text.AlignRight
      }

      Text {
        Layout.preferredWidth: root.modelCostCol
        textFormat: Text.PlainText
        text: root.formatModelCost(modelRow.cost)
        color: modelRow.free ? root.dim : root.foreground
        font.family: root.fontFamily
        font.pixelSize: Style.font.bodySmall
        font.bold: true
        horizontalAlignment: Text.AlignRight
      }
    }

    MouseArea {
      id: modelMouse
      anchors.fill: parent
      hoverEnabled: true
      acceptedButtons: Qt.NoButton
    }

    PanelToolTip {
      visible: modelMouse.containsMouse
      text: root.modelTooltip(modelRow.model, modelRow.share)
      fontFamily: root.fontFamily
    }
  }

  // One token row. The compact figure is what is read; the full count is on
  // the tooltip so a billion cached tokens still fits.
  component TokenRow: Item {
    id: tokenRow
    property string label: ""
    property real count: 0
    property bool strong: false

    width: parent ? parent.width : 0
    implicitHeight: tokenLayout.implicitHeight + Style.space(4)

    RowLayout {
      id: tokenLayout
      anchors.left: parent.left
      anchors.right: parent.right
      anchors.verticalCenter: parent.verticalCenter
      spacing: Style.space(8)

      Text {
        Layout.fillWidth: true
        textFormat: Text.PlainText
        text: tokenRow.label
        color: tokenRow.strong ? root.foreground : root.dim
        font.family: root.fontFamily
        font.pixelSize: tokenRow.strong ? Style.font.body : Style.font.bodySmall
        font.bold: tokenRow.strong
        elide: Text.ElideRight
      }

      Text {
        Layout.alignment: Qt.AlignRight
        textFormat: Text.PlainText
        text: root.compactTokens(tokenRow.count)
        color: root.foreground
        font.family: root.fontFamily
        font.pixelSize: tokenRow.strong ? Style.font.body : Style.font.bodySmall
        font.bold: tokenRow.strong
      }
    }

    MouseArea {
      id: tokenMouse
      anchors.fill: parent
      hoverEnabled: true
      acceptedButtons: Qt.NoButton
    }

    PanelToolTip {
      visible: tokenMouse.containsMouse
      text: tokenRow.label + ": " + root.fullTokens(tokenRow.count)
      fontFamily: root.fontFamily
    }
  }

  // One Go window: name and percentage over a rounded meter, with the reset
  // time underneath.
  component LimitRow: Column {
    id: limitRow
    property var limit: null

    readonly property real percent: limit ? root.clamp(root.num(limit.percent), 0, 100) : 0
    readonly property string limitStatus: limit ? String(limit.status || "ok") : "ok"

    width: parent ? parent.width : 0
    spacing: Style.space(6)

    RowLayout {
      width: parent.width
      spacing: Style.space(8)

      Text {
        Layout.fillWidth: true
        textFormat: Text.PlainText
        text: root.limitLabel(limitRow.limit)
        color: root.foreground
        font.family: root.fontFamily
        font.pixelSize: Style.font.bodySmall
        elide: Text.ElideRight
      }

      Text {
        Layout.alignment: Qt.AlignRight
        textFormat: Text.PlainText
        text: Math.round(limitRow.percent) + "%"
        color: root.foreground
        font.family: root.fontFamily
        font.pixelSize: Style.font.bodySmall
        font.bold: true
      }
    }

    Meter {
      width: parent.width
      value: limitRow.percent / 100
      alarming: limitRow.percent >= 90
    }

    RowLayout {
      width: parent.width
      spacing: Style.space(8)

      Text {
        visible: limitRow.limitStatus === "rate-limited"
        Layout.fillWidth: true
        textFormat: Text.PlainText
        text: strings.t("rateLimited")
        color: root.urgent
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        font.bold: true
      }

      Text {
        Layout.fillWidth: limitRow.limitStatus !== "rate-limited"
        Layout.alignment: Qt.AlignRight
        textFormat: Text.PlainText
        text: root.resetText(limitRow.limit)
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        elide: Text.ElideRight
        horizontalAlignment: Text.AlignRight
      }
    }
  }

  // Fill and track are drawn from the panel's own foreground, so every theme
  // reads correctly without a hardcoded colour.
  component Meter: Item {
    id: meter
    property real value: -1
    property bool alarming: false
    property real thickness: Math.max(Style.space(4), Math.round(Style.spacing.controlHeight * 0.14))

    implicitHeight: thickness

    Rectangle {
      id: meterTrack
      anchors.fill: parent
      radius: height / 2
      color: root.track
    }

    Rectangle {
      anchors.left: meterTrack.left
      anchors.verticalCenter: meterTrack.verticalCenter
      height: meterTrack.height
      radius: meterTrack.radius
      width: meterTrack.width * root.clamp(meter.value, 0, 1)
      color: meter.alarming ? root.urgent : root.foreground

      Behavior on width {
        NumberAnimation {
          duration: Style.duration(160)
          easing.type: Easing.OutCubic
        }
      }
    }
  }
}

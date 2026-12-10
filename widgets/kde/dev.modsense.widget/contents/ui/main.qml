import QtQuick
import QtQuick.Layouts
import org.kde.plasma.plasmoid
import org.kde.plasma.core as PlasmaCore
import org.kde.plasma.components 3.0 as PlasmaComponents3
import org.kde.plasma.plasma5support as Plasma5Support
import org.kde.kirigami as Kirigami

PlasmoidItem {
    id: root

    Plasmoid.backgroundHints: PlasmaCore.Types.NoBackground
    Plasmoid.status: PlasmaCore.Types.ActiveStatus

    property var telemetry: ({})
    property var rxHist: [0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0]
    property var txHist: [0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0]
    property string ctlBin: "mod-sense-ctl"

    function fmtRate(kbs) {
        var v = Number(kbs || 0);
        if (v >= 1024.0) return (v / 1024.0).toFixed(1) + " MB/s";
        return v.toFixed(1) + " KB/s";
    }

    function pushHist(arr, val) {
        var next = arr.slice(1);
        next.push(Math.max(0, Number(val || 0)));
        return next;
    }

    function thermalColor(lvl) {
        if (lvl === "crit") return "#ff7b63";
        if (lvl === "warn") return "#f8e45c";
        return "#57e389";
    }

    function thermalBg(lvl) {
        if (lvl === "crit") return Qt.rgba(0.93, 0.20, 0.23, 0.24);
        if (lvl === "warn") return Qt.rgba(0.96, 0.76, 0.07, 0.22);
        return Qt.rgba(0.18, 0.76, 0.49, 0.20);
    }

    function runCmd(cmd) {
        execSource.connectSource(cmd);
    }

    Component.onCompleted: {
        pollSource.connectSource("PATH=\"$HOME/.local/bin:$PATH\" " + ctlBin + " status");
    }

    Plasma5Support.DataSource {
        id: pollSource
        engine: "executable"
        connectedSources: []
        onNewData: function(sourceName, data) {
            if (data["stdout"]) {
                try {
                    var parsed = JSON.parse(data["stdout"]);
                    root.telemetry = parsed;
                    if (parsed.network) {
                        root.rxHist = root.pushHist(root.rxHist, parsed.network.rx_kbs);
                        root.txHist = root.pushHist(root.txHist, parsed.network.tx_kbs);
                    }
                } catch (e) {}
            }
            disconnectSource(sourceName);
        }
    }

    Plasma5Support.DataSource {
        id: execSource
        engine: "executable"
        connectedSources: []
        onNewData: function(sourceName, _data) {
            disconnectSource(sourceName);
            pollSource.connectSource("PATH=\"$HOME/.local/bin:$PATH\" " + ctlBin + " status");
        }
    }

    Timer {
        interval: 1000
        running: true
        repeat: true
        onTriggered: pollSource.connectSource("PATH=\"$HOME/.local/bin:$PATH\" " + ctlBin + " status")
    }

    compactRepresentation: MouseArea {
        implicitWidth: compactRow.implicitWidth + 16
        implicitHeight: compactRow.implicitHeight + 6
        onClicked: root.expanded = !root.expanded

        Rectangle {
            anchors.fill: parent
            radius: 8
            color: Qt.rgba(0.05, 0.08, 0.11, 0.75)
            border.color: Qt.rgba(0.22, 0.88, 0.96, 0.30)
            border.width: 1
        }

        RowLayout {
            id: compactRow
            anchors.centerIn: parent
            spacing: 8
            Text {
                color: "#38e0f4"
                font.bold: true
                font.pixelSize: 12
                text: {
                    var t = root.telemetry;
                    var pm = t.power_mode_label || "Mod Sense";
                    var c = t.cpu || {};
                    var g = t.gpu || {};
                    var ct = c.temp_c !== undefined && c.temp_c !== null ? Math.round(c.temp_c) + "°C" : "--";
                    var cw = c.power_w !== undefined && c.power_w !== null ? Math.round(c.power_w) + "W" : "--";
                    var gp = g.pct !== undefined && g.pct !== null ? Math.round(g.pct) + "%" : "--";
                    var gt = g.temp_c !== undefined && g.temp_c !== null ? Math.round(g.temp_c) + "°C" : "--";
                    return "⚡ " + pm + "  |  CPU " + ct + " " + cw + "  |  GPU " + gp + " " + gt;
                }
            }
        }
    }

    fullRepresentation: Item {
        Layout.minimumWidth: 320
        Layout.minimumHeight: 580
        Layout.preferredWidth: 350
        Layout.preferredHeight: 650

        Rectangle {
            anchors.fill: parent
            radius: 16
            color: Qt.rgba(0.05, 0.07, 0.10, 0.80)
            border.color: Qt.rgba(0.22, 0.88, 0.96, 0.25)
            border.width: 1

            ColumnLayout {
                anchors.fill: parent
                anchors.margins: 12
                spacing: 8

                // Header
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 6
                    Text {
                        text: "Mod Sense Monitor"
                        color: "#ffffff"
                        font.bold: true
                        font.pixelSize: 14
                        Layout.fillWidth: true
                    }
                    Rectangle {
                        radius: 99
                        color: root.thermalBg(root.telemetry.thermal_level)
                        implicitWidth: thermTxt.implicitWidth + 14
                        implicitHeight: thermTxt.implicitHeight + 6
                        Text {
                            id: thermTxt
                            anchors.centerIn: parent
                            text: root.telemetry.thermal_status || "Normal"
                            color: root.thermalColor(root.telemetry.thermal_level)
                            font.bold: true
                            font.pixelSize: 10
                        }
                    }
                    Rectangle {
                        radius: 6
                        implicitWidth: osdBtnTxt.implicitWidth + 10
                        implicitHeight: 22
                        color: osdHover.containsMouse ? Qt.rgba(0.0, 0.90, 1.0, 0.25) : Qt.rgba(1, 1, 1, 0.08)
                        Text {
                            id: osdBtnTxt
                            anchors.centerIn: parent
                            text: "OSD"
                            color: "#6df2ff"
                            font.bold: true
                            font.pixelSize: 10
                        }
                        MouseArea {
                            id: osdHover
                            anchors.fill: parent
                            hoverEnabled: true
                            onClicked: root.runCmd("PATH=\"$HOME/.local/bin:$PATH\" " + root.ctlBin + " toggle-osd")
                        }
                    }
                    Rectangle {
                        radius: 6
                        implicitWidth: 24
                        implicitHeight: 22
                        color: openHover.containsMouse ? Qt.rgba(1, 1, 1, 0.12) : "transparent"
                        Text {
                            anchors.centerIn: parent
                            text: "↗"
                            color: "#d8ecf4"
                            font.bold: true
                            font.pixelSize: 12
                        }
                        MouseArea {
                            id: openHover
                            anchors.fill: parent
                            hoverEnabled: true
                            onClicked: root.runCmd("PATH=\"$HOME/.local/bin:$PATH\" " + root.ctlBin + " open-app")
                        }
                    }
                }

                // Quick Power Mode switcher
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 5
                    Repeater {
                        model: [
                            { key: "eco", label: "Eco" },
                            { key: "balanced", label: "Balanceado" },
                            { key: "performance", label: "Performance" }
                        ]
                        delegate: Rectangle {
                            required property var modelData
                            Layout.fillWidth: true
                            height: 24
                            radius: 7
                            property bool isActive: (root.telemetry.power_mode || "balanced") === modelData.key
                            color: isActive ? Qt.rgba(0.0, 0.90, 1.0, 0.22) : Qt.rgba(1, 1, 1, 0.06)
                            border.color: isActive ? Qt.rgba(0.0, 0.90, 1.0, 0.60) : Qt.rgba(1, 1, 1, 0.08)
                            border.width: 1
                            Text {
                                anchors.centerIn: parent
                                text: modelData.label
                                color: parent.isActive ? "#6df2ff" : "#dcebf4"
                                font.bold: true
                                font.pixelSize: 11
                            }
                            MouseArea {
                                anchors.fill: parent
                                onClicked: root.runCmd("PATH=\"$HOME/.local/bin:$PATH\" " + root.ctlBin + " set-mode " + modelData.key)
                            }
                        }
                    }
                }

                // 1) NETWORK card with Canvas sparklines
                Rectangle {
                    Layout.fillWidth: true
                    implicitHeight: netCol.implicitHeight + 16
                    radius: 12
                    color: Qt.rgba(1, 1, 1, 0.045)
                    border.color: Qt.rgba(1, 1, 1, 0.07)
                    border.width: 1
                    ColumnLayout {
                        id: netCol
                        anchors.fill: parent
                        anchors.margins: 9
                        spacing: 3
                        Text {
                            text: "NETWORK"
                            color: "#38e0f4"
                            font.bold: true
                            font.pixelSize: 10
                            font.letterSpacing: 0.7
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            Text { text: "Download:"; color: "#b8cad6"; font.pixelSize: 11; Layout.fillWidth: true }
                            Text {
                                text: root.fmtRate(root.telemetry.network ? root.telemetry.network.rx_kbs : 0)
                                color: "#ffffff"; font.bold: true; font.pixelSize: 11
                            }
                        }
                        Canvas {
                            id: dlCanvas
                            Layout.fillWidth: true
                            height: 28
                            property var series: root.rxHist
                            onSeriesChanged: requestPaint()
                            onPaint: {
                                var ctx = getContext("2d");
                                ctx.clearRect(0, 0, width, height);
                                var pts = series || [];
                                if (pts.length < 2) return;
                                var maxV = 10.0;
                                for (var i = 0; i < pts.length; i++) maxV = Math.max(maxV, pts[i] * 1.15);
                                var dx = width / (pts.length - 1);
                                ctx.beginPath();
                                ctx.lineWidth = 1.8;
                                ctx.strokeStyle = "rgba(0, 229, 255, 0.92)";
                                ctx.moveTo(0, height - 2 - (pts[0] / maxV) * (height - 5));
                                for (var j = 1; j < pts.length; j++) {
                                    var px = (j - 1) * dx;
                                    var py = height - 2 - (pts[j - 1] / maxV) * (height - 5);
                                    var cx = j * dx;
                                    var cy = height - 2 - (pts[j] / maxV) * (height - 5);
                                    var mx = (px + cx) * 0.5;
                                    ctx.bezierCurveTo(mx, py, mx, cy, cx, cy);
                                }
                                ctx.stroke();
                            }
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            Text { text: "Upload:"; color: "#b8cad6"; font.pixelSize: 11; Layout.fillWidth: true }
                            Text {
                                text: root.fmtRate(root.telemetry.network ? root.telemetry.network.tx_kbs : 0)
                                color: "#ffffff"; font.bold: true; font.pixelSize: 11
                            }
                        }
                        Canvas {
                            id: ulCanvas
                            Layout.fillWidth: true
                            height: 24
                            property var series: root.txHist
                            onSeriesChanged: requestPaint()
                            onPaint: {
                                var ctx = getContext("2d");
                                ctx.clearRect(0, 0, width, height);
                                var pts = series || [];
                                if (pts.length < 2) return;
                                var maxV = 10.0;
                                for (var i = 0; i < pts.length; i++) maxV = Math.max(maxV, pts[i] * 1.15);
                                var dx = width / (pts.length - 1);
                                ctx.beginPath();
                                ctx.lineWidth = 1.8;
                                ctx.strokeStyle = "rgba(0, 229, 255, 0.85)";
                                ctx.moveTo(0, height - 2 - (pts[0] / maxV) * (height - 5));
                                for (var j = 1; j < pts.length; j++) {
                                    var px = (j - 1) * dx;
                                    var py = height - 2 - (pts[j - 1] / maxV) * (height - 5);
                                    var cx = j * dx;
                                    var cy = height - 2 - (pts[j] / maxV) * (height - 5);
                                    var mx = (px + cx) * 0.5;
                                    ctx.bezierCurveTo(mx, py, mx, cy, cx, cy);
                                }
                                ctx.stroke();
                            }
                        }
                    }
                }

                // 2) CPU card (Segmented LEDs + Watts/TDP/Clock + Thermal bar)
                Rectangle {
                    Layout.fillWidth: true
                    implicitHeight: cpuCol.implicitHeight + 16
                    radius: 12
                    color: Qt.rgba(1, 1, 1, 0.045)
                    border.color: Qt.rgba(1, 1, 1, 0.07)
                    border.width: 1
                    ColumnLayout {
                        id: cpuCol
                        anchors.fill: parent
                        anchors.margins: 9
                        spacing: 5
                        RowLayout {
                            Layout.fillWidth: true
                            Text { text: "CPU"; color: "#38e0f4"; font.bold: true; font.pixelSize: 10; font.letterSpacing: 0.7 }
                            Text {
                                Layout.fillWidth: true
                                horizontalAlignment: Text.AlignRight
                                color: "#b8cad6"; font.pixelSize: 11
                                text: {
                                    var c = root.telemetry.cpu || {};
                                    var pw = c.power_w !== undefined && c.power_w !== null ? c.power_w.toFixed(1) + "W" : "--W";
                                    var lim = c.tdp_limit_w > 0 ? "/" + c.tdp_limit_w + "W" : "";
                                    var clk = c.clock_mhz ? Math.round(c.clock_mhz) + "MHz" : "--";
                                    return pw + lim + " • " + clk;
                                }
                            }
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 8
                            Row {
                                Layout.fillWidth: true
                                spacing: 3
                                property real pct: root.telemetry.cpu ? Number(root.telemetry.cpu.pct || 0) : 0
                                Repeater {
                                    model: 20
                                    Rectangle {
                                        width: Math.max(4, (parent.width - 19 * 3) / 20)
                                        height: 15
                                        radius: 2
                                        property int litCount: Math.round((parent.pct / 100.0) * 20)
                                        color: index < litCount ? "#05e6ff" : Qt.rgba(1, 1, 1, 0.11)
                                    }
                                }
                            }
                            Text {
                                text: Math.round(root.telemetry.cpu ? (root.telemetry.cpu.pct || 0) : 0) + "%"
                                color: "#ffffff"; font.bold: true; font.pixelSize: 12
                                Layout.preferredWidth: 38; horizontalAlignment: Text.AlignRight
                            }
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 8
                            Rectangle {
                                Layout.fillWidth: true
                                height: 5
                                radius: 2.5
                                color: Qt.rgba(1, 1, 1, 0.11)
                                property real frac: {
                                    var t = root.telemetry.cpu && root.telemetry.cpu.temp_c ? Number(root.telemetry.cpu.temp_c) : 0;
                                    return t > 0 ? Math.max(0, Math.min(1, (t - 25.0) / 70.0)) : 0;
                                }
                                Rectangle {
                                    width: parent.width * parent.frac
                                    height: parent.height
                                    radius: 2.5
                                    gradient: Gradient {
                                        orientation: Gradient.Horizontal
                                        GradientStop { position: 0.0; color: "#05e6ff" }
                                        GradientStop { position: 0.5; color: "#f5c211" }
                                        GradientStop { position: 1.0; color: "#ed333b" }
                                    }
                                }
                            }
                            Text {
                                text: (root.telemetry.cpu && root.telemetry.cpu.temp_c !== null && root.telemetry.cpu.temp_c !== undefined) ? Math.round(root.telemetry.cpu.temp_c) + "°C" : "--°C"
                                color: "#ffffff"; font.bold: true; font.pixelSize: 12
                                Layout.preferredWidth: 38; horizontalAlignment: Text.AlignRight
                            }
                        }
                    }
                }

                // 3) RAM card
                Rectangle {
                    Layout.fillWidth: true
                    implicitHeight: ramCol.implicitHeight + 16
                    radius: 12
                    color: Qt.rgba(1, 1, 1, 0.045)
                    border.color: Qt.rgba(1, 1, 1, 0.07)
                    border.width: 1
                    ColumnLayout {
                        id: ramCol
                        anchors.fill: parent
                        anchors.margins: 9
                        spacing: 4
                        RowLayout {
                            Layout.fillWidth: true
                            Text { text: "RAM"; color: "#38e0f4"; font.bold: true; font.pixelSize: 10; font.letterSpacing: 0.7 }
                            Text {
                                Layout.fillWidth: true
                                horizontalAlignment: Text.AlignRight
                                color: "#ffffff"; font.bold: true; font.pixelSize: 11
                                text: {
                                    var r = root.telemetry.ram || {};
                                    return (r.used_gb || 0).toFixed(1) + " / " + (r.total_gb || 0).toFixed(0) + " GB (" + Math.round(r.pct || 0) + "%)";
                                }
                            }
                        }
                        Row {
                            Layout.fillWidth: true
                            spacing: 3
                            property real pct: root.telemetry.ram ? Number(root.telemetry.ram.pct || 0) : 0
                            Repeater {
                                model: 24
                                Rectangle {
                                    width: Math.max(4, (parent.width - 23 * 3) / 24)
                                    height: 10
                                    radius: 2
                                    property int litCount: Math.round((parent.pct / 100.0) * 24)
                                    color: index < litCount ? "#05e6ff" : Qt.rgba(1, 1, 1, 0.11)
                                }
                            }
                        }
                    }
                }

                // 4) GPU & VRAM card
                Rectangle {
                    Layout.fillWidth: true
                    implicitHeight: gpuCol.implicitHeight + 16
                    radius: 12
                    color: Qt.rgba(1, 1, 1, 0.045)
                    border.color: Qt.rgba(1, 1, 1, 0.07)
                    border.width: 1
                    ColumnLayout {
                        id: gpuCol
                        anchors.fill: parent
                        anchors.margins: 9
                        spacing: 5
                        RowLayout {
                            Layout.fillWidth: true
                            Text {
                                text: ((root.telemetry.gpu && root.telemetry.gpu.name) || "GPU").replace("NVIDIA GeForce ", "").replace(" Laptop GPU", "")
                                color: "#38e0f4"; font.bold: true; font.pixelSize: 10
                                elide: Text.ElideRight; Layout.maximumWidth: 165
                            }
                            Text {
                                Layout.fillWidth: true
                                horizontalAlignment: Text.AlignRight
                                color: "#b8cad6"; font.pixelSize: 11
                                text: {
                                    var g = root.telemetry.gpu || {};
                                    var pw = g.power_w !== undefined && g.power_w !== null ? Math.round(g.power_w) + "W" : "--W";
                                    var lim = g.power_limit_w ? "/" + Math.round(g.power_limit_w) + "W" : "";
                                    var clk = g.clock_mhz ? Math.round(g.clock_mhz) + "MHz" : "--";
                                    return pw + lim + " • " + clk;
                                }
                            }
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 8
                            Row {
                                Layout.fillWidth: true
                                spacing: 3
                                property real pct: root.telemetry.gpu && root.telemetry.gpu.pct ? Number(root.telemetry.gpu.pct) : 0
                                Repeater {
                                    model: 20
                                    Rectangle {
                                        width: Math.max(4, (parent.width - 19 * 3) / 20)
                                        height: 15
                                        radius: 2
                                        property int litCount: Math.round((parent.pct / 100.0) * 20)
                                        color: index < litCount ? "#05e6ff" : Qt.rgba(1, 1, 1, 0.11)
                                    }
                                }
                            }
                            Text {
                                text: (root.telemetry.gpu && root.telemetry.gpu.pct !== null && root.telemetry.gpu.pct !== undefined) ? Math.round(root.telemetry.gpu.pct) + "%" : "--%"
                                color: "#ffffff"; font.bold: true; font.pixelSize: 12
                                Layout.preferredWidth: 38; horizontalAlignment: Text.AlignRight
                            }
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 8
                            Rectangle {
                                Layout.fillWidth: true
                                height: 5
                                radius: 2.5
                                color: Qt.rgba(1, 1, 1, 0.11)
                                property real frac: {
                                    var t = root.telemetry.gpu && root.telemetry.gpu.temp_c ? Number(root.telemetry.gpu.temp_c) : 0;
                                    return t > 0 ? Math.max(0, Math.min(1, (t - 25.0) / 70.0)) : 0;
                                }
                                Rectangle {
                                    width: parent.width * parent.frac
                                    height: parent.height
                                    radius: 2.5
                                    gradient: Gradient {
                                        orientation: Gradient.Horizontal
                                        GradientStop { position: 0.0; color: "#05e6ff" }
                                        GradientStop { position: 0.5; color: "#f5c211" }
                                        GradientStop { position: 1.0; color: "#ed333b" }
                                    }
                                }
                            }
                            Text {
                                text: (root.telemetry.gpu && root.telemetry.gpu.temp_c !== null && root.telemetry.gpu.temp_c !== undefined) ? Math.round(root.telemetry.gpu.temp_c) + "°C" : "--°C"
                                color: "#ffffff"; font.bold: true; font.pixelSize: 12
                                Layout.preferredWidth: 38; horizontalAlignment: Text.AlignRight
                            }
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            Text { text: "VRAM"; color: "#b8cad6"; font.pixelSize: 11 }
                            Text {
                                Layout.fillWidth: true
                                horizontalAlignment: Text.AlignRight
                                color: "#ffffff"; font.bold: true; font.pixelSize: 11
                                text: {
                                    var g = root.telemetry.gpu || {};
                                    if (!g.vram_total_mb) return "--";
                                    return ((g.vram_used_mb || 0) / 1024.0).toFixed(2) + " / " + (g.vram_total_mb / 1024.0).toFixed(1) + " GB (" + Math.round(g.vram_pct || 0) + "%)";
                                }
                            }
                        }
                        Row {
                            Layout.fillWidth: true
                            spacing: 3
                            property real pct: root.telemetry.gpu && root.telemetry.gpu.vram_pct ? Number(root.telemetry.gpu.vram_pct) : 0
                            Repeater {
                                model: 24
                                Rectangle {
                                    width: Math.max(4, (parent.width - 23 * 3) / 24)
                                    height: 9
                                    radius: 2
                                    property int litCount: Math.round((parent.pct / 100.0) * 24)
                                    color: index < litCount ? "#05e6ff" : Qt.rgba(1, 1, 1, 0.11)
                                }
                            }
                        }
                    }
                }

                // 5) Fans + Active Game (Mod Sense Exclusive)
                Rectangle {
                    Layout.fillWidth: true
                    implicitHeight: msCol.implicitHeight + 16
                    radius: 12
                    property bool hasGame: !!root.telemetry.active_game
                    color: hasGame ? Qt.rgba(0.0, 0.90, 1.0, 0.09) : Qt.rgba(1, 1, 1, 0.045)
                    border.color: hasGame ? Qt.rgba(0.0, 0.90, 1.0, 0.28) : Qt.rgba(1, 1, 1, 0.07)
                    border.width: 1
                    ColumnLayout {
                        id: msCol
                        anchors.fill: parent
                        anchors.margins: 9
                        spacing: 4
                        RowLayout {
                            Layout.fillWidth: true
                            Text { text: "FANS"; color: "#38e0f4"; font.bold: true; font.pixelSize: 10; font.letterSpacing: 0.7 }
                            Text {
                                Layout.fillWidth: true
                                horizontalAlignment: Text.AlignRight
                                color: "#ffffff"; font.bold: true; font.pixelSize: 11
                                text: {
                                    var items = (root.telemetry.fans && root.telemetry.fans.items) || [];
                                    if (!items.length) return "Auto EC";
                                    var parts = [];
                                    for (var i = 0; i < items.length; i++) parts.push(items[i].name.replace("Fan ", "") + ":" + items[i].rpm);
                                    return parts.join(" | ");
                                }
                            }
                            Rectangle {
                                radius: 6
                                implicitWidth: fanTargetTxt.implicitWidth + 12
                                implicitHeight: 20
                                color: Qt.rgba(0.0, 0.90, 1.0, 0.18)
                                border.color: Qt.rgba(0.0, 0.90, 1.0, 0.45)
                                border.width: 1
                                Text {
                                    id: fanTargetTxt
                                    anchors.centerIn: parent
                                    text: (root.telemetry.fans && root.telemetry.fans.target) || "Auto"
                                    color: "#6df2ff"; font.bold: true; font.pixelSize: 10
                                }
                                MouseArea {
                                    anchors.fill: parent
                                    onClicked: root.runCmd("PATH=\"$HOME/.local/bin:$PATH\" " + root.ctlBin + " toggle-fans")
                                }
                            }
                        }
                        Text {
                            visible: !!(root.telemetry.igpu && root.telemetry.igpu.name)
                            color: "#b8cad6"; font.pixelSize: 11
                            text: {
                                var ig = root.telemetry.igpu || {};
                                var ip = ig.pct !== undefined && ig.pct !== null ? Math.round(ig.pct) + "%" : "--%";
                                var ic = ig.clock_mhz ? Math.round(ig.clock_mhz) + "MHz" : "--";
                                return "iGPU: " + ip + " • " + ic;
                            }
                        }
                        Text {
                            Layout.fillWidth: true
                            wrapMode: Text.WordWrap
                            color: root.telemetry.active_game ? "#e9f7ff" : "#b8cad6"
                            font.pixelSize: 11
                            font.bold: !!root.telemetry.active_game
                            text: {
                                var ag = root.telemetry.active_game;
                                if (!ag) return "🎮 Nenhum jogo ativo • Auto Game Mode pronto";
                                var warn = ag.likely_using_igpu ? " ⚠ Usando iGPU" : "";
                                var gp = ag.gpu_pct !== undefined && ag.gpu_pct !== null ? " • GPU " + Math.round(ag.gpu_pct) + "%" : "";
                                var fp = root.telemetry.fps;
                                var fpsLine = (fp && fp.cur !== undefined && fp.cur !== null)
                                    ? "\nFPS: " + Math.round(fp.cur) + " • Méd " + Math.round(fp.avg || fp.cur) + " • -1% Low " + Math.round(fp.low1 || fp.cur)
                                    : "";
                                return "🎮 " + ag.name + " (PID " + ag.pid + ")" + warn + "\nCPU " + Math.round(ag.cpu_pct || 0) + "% • RAM " + ((ag.ram_mb || 0) / 1024.0).toFixed(1) + "GB" + gp + fpsLine;
                            }
                        }
                    }
                }
            }
        }
    }
}

import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

RowLayout {
    id: root

    property real value: -1
    property string percentText: ""
    property int barWidth: -1
    property int barHeight: 6
    property bool showPercent: true
    property bool animate: true
    property string labelObjectName: ""
    property int labelPixelSize: 12
    property int labelMinWidth: 46
    property string accessibleName: qsTr("Прогресс обработки")

    readonly property bool indeterminate: typeof value !== "number" || value < 0
    readonly property real clampedValue: indeterminate ? 0 : Math.max(0, Math.min(100, value))

    spacing: 7

    Rectangle {
        id: track
        Layout.fillWidth: root.barWidth <= 0
        Layout.preferredWidth: root.barWidth > 0 ? root.barWidth : -1
        Layout.alignment: Qt.AlignVCenter
        implicitHeight: root.barHeight
        radius: root.barHeight / 2
        color: Theme.background
        clip: true
        Accessible.role: Accessible.ProgressBar
        Accessible.name: root.accessibleName

        Rectangle {
            visible: !root.indeterminate
            width: track.width * (root.clampedValue / 100)
            height: track.height
            radius: track.radius
            color: Theme.accent
            Behavior on width { NumberAnimation { duration: 190; easing.type: Easing.OutCubic } }
        }

        Rectangle {
            visible: root.indeterminate
            property real slidePos: 0
            width: Math.max(20, track.width * 0.36)
            height: track.height
            x: Math.max(0, track.width - width) * slidePos
            radius: track.radius
            color: Theme.accent

            SequentialAnimation on slidePos {
                running: root.indeterminate && root.visible && root.animate && track.width > 0
                loops: Animation.Infinite
                NumberAnimation { from: 0; to: 1; duration: 950; easing.type: Easing.InOutQuad }
                NumberAnimation { from: 1; to: 0; duration: 950; easing.type: Easing.InOutQuad }
            }
        }
    }

    Label {
        objectName: root.labelObjectName
        visible: root.showPercent && !root.indeterminate && root.percentText.length > 0
        text: root.percentText
        textFormat: Text.PlainText
        color: Theme.accent
        font.family: Theme.bodyFont
        font.pixelSize: root.labelPixelSize
        font.weight: Font.DemiBold
        Layout.alignment: Qt.AlignVCenter
        Layout.minimumWidth: root.labelMinWidth
        horizontalAlignment: Text.AlignRight
    }
}

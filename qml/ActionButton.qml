import QtQuick
import QtQuick.Controls.Basic

Button {
    id: control

    property bool primary: false
    property bool destructive: false
    property bool success: false
    property bool compact: false
    property string hint: ""
    property string spokenName: text

    implicitWidth: Math.max(compact ? 34 : 72, implicitContentWidth + leftPadding + rightPadding)
    implicitHeight: compact ? 34 : 40
    leftPadding: compact ? 10 : 14
    rightPadding: leftPadding
    topPadding: 0
    bottomPadding: 0
    hoverEnabled: true
    font.family: Theme.bodyFont
    font.pixelSize: 13
    font.weight: primary ? Font.DemiBold : Font.Medium

    Accessible.name: spokenName
    ToolTip.text: hint
    ToolTip.delay: 450
    ToolTip.visible: hint.length > 0 && (hovered || visualFocus)

    contentItem: Text {
        text: control.text
        textFormat: Text.PlainText
        font: control.font
        color: !control.enabled ? Theme.subtle
             : control.success ? "#22c55e"
             : control.destructive ? Theme.live
             : control.primary ? "#ffffff" : Theme.text
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
        elide: Text.ElideRight
    }

    background: Rectangle {
        radius: 9
        border.width: control.visualFocus ? 2 : 1
        border.color: control.visualFocus ? Theme.accent
                    : control.success ? "#16a34a"
                    : control.primary && control.enabled ? Theme.accentFill : Theme.border
        color: !control.enabled ? Theme.surface
             : control.success ? (control.hovered || control.down ? "#1f3a2b" : "#172b20")
             : control.primary ? (control.down ? Theme.accentFill : control.hovered ? Theme.accentHover : Theme.accentFill)
             : control.destructive ? (control.hovered || control.down ? Theme.liveSoft : Theme.surface)
             : (control.hovered || control.down ? Theme.hover : Theme.raised)

        Behavior on color { ColorAnimation { duration: Theme.quickMotion } }
    }
}

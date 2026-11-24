import QtQuick
import QtQuick.Controls.Basic

Switch {
    id: control

    implicitWidth: 46
    implicitHeight: 29
    leftPadding: 2
    rightPadding: 2

    indicator: Rectangle {
        x: control.leftPadding
        anchors.verticalCenter: parent.verticalCenter
        implicitWidth: 41
        implicitHeight: 23
        radius: 12
        color: control.checked ? Theme.accentFill : Theme.raised
        border.color: control.visualFocus ? Theme.accent : Theme.strongBorder
        border.width: control.visualFocus ? 2 : 1

        Behavior on color { ColorAnimation { duration: Theme.quickMotion } }

        Rectangle {
            anchors.verticalCenter: parent.verticalCenter
            x: control.checked ? parent.width - width - 4 : 4
            width: 15
            height: 15
            radius: 7.5
            color: control.checked ? Theme.text : Theme.muted

            Behavior on x {
                NumberAnimation { duration: Theme.quickMotion; easing.type: Easing.OutCubic }
            }
        }
    }
}

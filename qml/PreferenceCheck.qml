import QtQuick
import QtQuick.Controls.Basic

CheckBox {
    id: control

    implicitHeight: 28
    leftPadding: 0
    rightPadding: 3
    font.family: Theme.bodyFont
    font.pixelSize: 13

    indicator: Rectangle {
        x: control.leftPadding
        anchors.verticalCenter: parent.verticalCenter
        implicitWidth: 17
        implicitHeight: 17
        radius: 4
        color: control.checked ? Theme.accentFill : Theme.background
        border.width: control.visualFocus ? 2 : 1
        border.color: control.visualFocus ? Theme.accent : Theme.strongBorder

        Item {
            anchors.centerIn: parent
            width: 9
            height: 7
            visible: control.checked

            Rectangle {
                x: 0
                y: 3.5
                width: 4.5
                height: 1.5
                radius: 0.75
                rotation: 45
                color: Theme.text
            }

            Rectangle {
                x: 2
                y: 2
                width: 7.5
                height: 1.5
                radius: 0.75
                rotation: -45
                color: Theme.text
            }
        }
    }

    contentItem: Text {
        leftPadding: control.indicator.width + 8
        text: control.text
        textFormat: Text.PlainText
        font: control.font
        color: control.enabled ? Theme.muted : Theme.subtle
        verticalAlignment: Text.AlignVCenter
    }
}

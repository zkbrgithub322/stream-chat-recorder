import QtQuick
import QtQuick.Controls.Basic

MenuItem {
    id: item

    implicitHeight: 36
    leftPadding: 12
    rightPadding: 12
    font.family: Theme.bodyFont
    font.pixelSize: 13

    background: Rectangle {
        radius: 6
        color: item.highlighted || item.visualFocus ? Theme.hover : "transparent"
    }

    contentItem: Text {
        text: item.text
        textFormat: Text.PlainText
        font: item.font
        color: item.enabled ? Theme.text : Theme.subtle
        verticalAlignment: Text.AlignVCenter
        elide: Text.ElideRight
    }
}

import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

MenuItem {
    id: item

    property string iconName: ""
    property color iconColor: Theme.muted

    implicitHeight: 36
    leftPadding: 12
    rightPadding: 12
    font.family: Theme.bodyFont
    font.pixelSize: 13

    background: Rectangle {
        radius: 6
        color: item.highlighted || item.visualFocus ? Theme.hover : "transparent"
    }

    contentItem: RowLayout {
        spacing: item.iconName.length > 0 ? 10 : 0

        MenuIcon {
            objectName: "menuItemIcon"
            visible: item.iconName.length > 0
            Layout.alignment: Qt.AlignVCenter
            Layout.preferredWidth: 16
            Layout.preferredHeight: 16
            iconName: item.iconName
            iconColor: item.enabled ? item.iconColor : Theme.subtle
            opacity: item.enabled ? 1.0 : 0.48
        }

        Text {
            objectName: "menuItemLabel"
            Layout.fillWidth: true
            Layout.alignment: Qt.AlignVCenter
            text: item.text
            textFormat: Text.PlainText
            font: item.font
            color: item.enabled ? Theme.text : Theme.subtle
            verticalAlignment: Text.AlignVCenter
            elide: Text.ElideRight
        }
    }
}

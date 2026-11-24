import QtQuick
import QtQuick.Controls.Basic

TextField {
    id: field

    implicitHeight: 42
    leftPadding: 13
    rightPadding: 13
    color: Theme.text
    placeholderTextColor: Theme.subtle
    selectionColor: Theme.accentFill
    selectedTextColor: Theme.text
    font.family: Theme.bodyFont
    font.pixelSize: 14

    background: Rectangle {
        radius: 9
        color: Theme.background
        border.color: field.activeFocus ? Theme.accent : Theme.strongBorder
        border.width: field.activeFocus ? 2 : 1
    }
}

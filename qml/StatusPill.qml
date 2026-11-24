import QtQuick

Rectangle {
    id: pill

    required property string label
    property color ink: Theme.muted
    property color fill: Theme.raised

    implicitWidth: caption.implicitWidth + 20
    implicitHeight: 25
    radius: 6
    color: fill

    Behavior on color { ColorAnimation { duration: Theme.quickMotion } }

    Text {
        id: caption
        anchors.centerIn: parent
        text: pill.label
        textFormat: Text.PlainText
        color: pill.ink
        font.family: Theme.bodyFont
        font.pixelSize: 12
        font.weight: Font.DemiBold
    }
}

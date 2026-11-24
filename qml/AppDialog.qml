import QtQuick
import QtQuick.Controls.Basic

Dialog {
    id: dialog

    property real preferredWidth: 460
    property real preferredHeight: implicitHeight
    readonly property bool compact: parent && (parent.width < 550 || parent.height < 440)

    parent: Overlay.overlay
    anchors.centerIn: parent
    width: parent ? Math.max(1, Math.min(preferredWidth, parent.width - (compact ? 20 : 40))) : preferredWidth
    height: parent ? Math.max(1, Math.min(preferredHeight, parent.height - (compact ? 20 : 40))) : preferredHeight
    modal: true
    focus: true
    padding: compact ? 13 : 18
    spacing: 0
    closePolicy: Popup.CloseOnEscape
    popupType: Popup.Item

    Overlay.modal: Rectangle { color: "#900b090e" }

    background: Rectangle {
        radius: 15
        color: Theme.header
        border.color: Theme.strongBorder
    }

    header: Label {
        visible: dialog.title.length > 0
        leftPadding: 19
        rightPadding: 19
        topPadding: 17
        bottomPadding: 4
        text: dialog.title
        textFormat: Text.PlainText
        color: Theme.text
        font.family: Theme.bodyFont
        font.pixelSize: 19
        font.weight: Font.DemiBold
        elide: Text.ElideRight
    }

    enter: Transition {
        NumberAnimation { property: "opacity"; from: 0; to: 1; duration: Theme.quickMotion }
    }
    exit: Transition {
        NumberAnimation { property: "opacity"; from: 1; to: 0; duration: Theme.quickMotion }
    }
}

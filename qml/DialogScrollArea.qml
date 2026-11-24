import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Window

ScrollView {
    id: view

    default property alias controls: column.data

    implicitHeight: column.implicitHeight
    spacing: 10
    rightPadding: 11
    clip: true
    ScrollBar.horizontal.policy: ScrollBar.AlwaysOff

    ScrollBar.vertical: ScrollBar {
        id: bar
        objectName: "dialogVerticalScrollBar"
        parent: view
        x: view.width - width
        width: 9
        height: view.availableHeight
        minimumSize: 0.07
        hoverEnabled: true
        policy: size < 1 ? ScrollBar.AlwaysOn : ScrollBar.AlwaysOff

        contentItem: Rectangle {
            radius: width / 2
            color: bar.pressed ? Theme.accent : bar.hovered ? "#a38abf" : "#685875"
        }
    }

    contentItem: Flickable {
        id: flick
        contentWidth: width
        contentHeight: column.implicitHeight
        boundsBehavior: Flickable.StopAtBounds

        Connections {
            target: view.Window.window
            function onActiveFocusItemChanged() {
                const focused = view.Window.window.activeFocusItem
                for (let item = focused; item; item = item.parent) {
                    if (item === column) {
                        const top = focused.mapToItem(column, 0, 0).y
                        const bottom = top + focused.height
                        if (top < flick.contentY)
                            flick.contentY = Math.max(0, top)
                        else if (bottom > flick.contentY + flick.height)
                            flick.contentY = Math.min(bottom - flick.height,
                                                     Math.max(0, flick.contentHeight - flick.height))
                        return
                    }
                }
            }
        }

        ColumnLayout {
            id: column
            width: flick.width
            spacing: view.spacing
        }
    }
}

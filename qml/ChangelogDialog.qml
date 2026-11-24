import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

AppDialog {
    id: dialog

    title: qsTr("История версий")
    preferredWidth: 650
    preferredHeight: 710

    function releaseDate(value) {
        if (!value)
            return ""
        const parts = value.split("-")
        const date = new Date(Number(parts[0]), Number(parts[1]) - 1, Number(parts[2]))
        return date.toLocaleDateString(Qt.locale("ru_RU"), "d MMMM yyyy")
    }

    onOpened: {
        historyView.contentItem.contentY = 0
        historyView.forceActiveFocus()
    }

    header: Label {
        leftPadding: 22
        rightPadding: 22
        topPadding: 19
        bottomPadding: 13
        text: dialog.title
        textFormat: Text.PlainText
        color: Theme.text
        font.family: Theme.bodyFont
        font.pixelSize: 26
        font.weight: Font.DemiBold
    }

    contentItem: ColumnLayout {
        spacing: 12

        ScrollView {
            id: historyView
            objectName: "releaseTimeline"
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            rightPadding: 11
            contentWidth: availableWidth
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
            Accessible.name: qsTr("Изменения по версиям")

            ScrollBar.vertical: ScrollBar {
                id: scrollBar
                objectName: "dialogVerticalScrollBar"
                parent: historyView
                x: historyView.width - width
                width: 9
                height: historyView.availableHeight
                minimumSize: 0.07
                hoverEnabled: true
                policy: size < 1 ? ScrollBar.AlwaysOn : ScrollBar.AlwaysOff

                contentItem: Rectangle {
                    radius: width / 2
                    color: scrollBar.pressed ? Theme.accent : scrollBar.hovered ? "#a38abf" : "#685875"
                    Behavior on color { ColorAnimation { duration: Theme.quickMotion } }
                }
            }

            Column {
                id: timeline
                width: historyView.availableWidth
                spacing: 10

                Repeater {
                    id: releases
                    model: backend.releaseNotes

                    delegate: Item {
                        id: entry
                        required property var modelData
                        required property int index
                        readonly property bool current: modelData.current
                        readonly property int markerY: current ? 34 : 26
                        width: timeline.width
                        height: card.implicitHeight

                        Rectangle {
                            visible: releases.count > 1
                            x: 8
                            y: entry.index === 0 ? entry.markerY : 0
                            width: 1
                            height: (entry.index === releases.count - 1
                                     ? entry.markerY : entry.height + timeline.spacing) - y
                            color: Theme.strongBorder
                        }

                        Rectangle {
                            visible: entry.modelData.version.length > 0
                            x: entry.current ? 1 : 4
                            y: entry.markerY - height / 2
                            width: entry.current ? 15 : 9
                            height: width
                            radius: width / 2
                            color: entry.current ? Theme.accentSoft : Theme.header
                            border.color: entry.current ? Theme.accent : "#88739f"

                            Rectangle {
                                visible: entry.current
                                anchors.centerIn: parent
                                width: 5
                                height: 5
                                radius: 3
                                color: "#d4b9ff"
                            }
                        }

                        Rectangle {
                            id: card
                            anchors.left: parent.left
                            anchors.leftMargin: 23
                            anchors.right: parent.right
                            implicitHeight: cardLayout.implicitHeight + 2 * cardLayout.anchors.margins
                            height: implicitHeight
                            radius: 12
                            color: Theme.surface
                            border.color: entry.current ? "#694e8f" : Theme.border
                            gradient: entry.current ? currentGradient : null

                            Gradient {
                                id: currentGradient
                                GradientStop { position: 0; color: "#302442" }
                                GradientStop { position: 1; color: "#251f31" }
                            }

                            ColumnLayout {
                                id: cardLayout
                                anchors.fill: parent
                                anchors.margins: entry.current ? 17 : 14
                                spacing: entry.current ? 12 : 8

                                RowLayout {
                                    visible: entry.modelData.version.length > 0
                                    Layout.fillWidth: true
                                    spacing: 10

                                    ColumnLayout {
                                        Layout.fillWidth: true
                                        spacing: 2

                                        Label {
                                            visible: entry.current
                                            text: qsTr("Текущая версия")
                                            color: "#d1b6f6"
                                            font.family: Theme.bodyFont
                                            font.pixelSize: 12
                                            font.weight: Font.DemiBold
                                        }

                                        Label {
                                            Layout.fillWidth: true
                                            text: entry.modelData.version
                                            textFormat: Text.PlainText
                                            wrapMode: Text.Wrap
                                            color: Theme.text
                                            font.family: Theme.bodyFont
                                            font.pixelSize: entry.current ? 30 : 18
                                            font.weight: Font.DemiBold
                                        }
                                    }

                                    Label {
                                        visible: text.length > 0
                                        Layout.alignment: Qt.AlignTop
                                        text: dialog.releaseDate(entry.modelData.date)
                                        color: Theme.muted
                                        font.family: Theme.bodyFont
                                        font.pixelSize: 13
                                    }
                                }

                                Rectangle {
                                    visible: entry.current
                                    Layout.fillWidth: true
                                    implicitHeight: 1
                                    color: "#523e68"
                                }

                                TextArea {
                                    visible: text.length > 0
                                    Layout.fillWidth: true
                                    padding: 0
                                    text: entry.modelData.body
                                    textFormat: TextEdit.RichText
                                    readOnly: true
                                    selectByMouse: true
                                    wrapMode: TextEdit.Wrap
                                    color: "#e1dae9"
                                    selectionColor: Theme.accentFill
                                    selectedTextColor: Theme.text
                                    font.family: Theme.bodyFont
                                    font.pixelSize: 14
                                    background: null
                                    Accessible.name: entry.modelData.version || qsTr("Изменения")
                                }
                            }
                        }
                    }
                }
            }
        }

        Rectangle {
            Layout.fillWidth: true
            implicitHeight: 1
            color: Theme.border
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: 8

            ActionButton {
                visible: typeof backend.openChangelog === "function"
                text: qsTr("Открыть файл")
                onClicked: backend.openChangelog()
            }

            Item { Layout.fillWidth: true }

            ActionButton {
                primary: true
                text: qsTr("Закрыть")
                onClicked: dialog.close()
            }
        }
    }
}

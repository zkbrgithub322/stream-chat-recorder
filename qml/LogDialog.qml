import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

AppDialog {
    id: dialog

    title: backend.logTitle || qsTr("Лог записи")
    preferredWidth: 740
    preferredHeight: 540

    property bool following: true
    property bool _autoScrolling: false
    property bool _updatingDocument: false
    property real _readingY: 0

    function scrollToTail() {
        if (!dialog.following)
            return
        dialog._autoScrolling = true
        transcriptView.contentY = Math.max(0, transcriptView.contentHeight - transcriptView.height)
        dialog._autoScrolling = false
    }

    onAboutToShow: backend.bindLogDocument(transcript.textDocument)
    onAboutToHide: backend.bindLogDocument(null)

    onOpened: {
        dialog.following = true
        Qt.callLater(dialog.scrollToTail)
    }
    onClosed: {
        copyAllButton.copied = false
        copyResetTimer.stop()
    }

    Connections {
        target: backend

        function onLogAboutToSync(firstKeptPosition) {
            dialog._updatingDocument = true
            dialog._readingY = transcriptView.contentY
            if (dialog.opened && !dialog.following && firstKeptPosition > 0) {
                const firstKept = transcript.positionToRectangle(firstKeptPosition)
                const first = transcript.positionToRectangle(0)
                dialog._readingY = Math.max(0, dialog._readingY - (firstKept.y - first.y))
            }
        }

        function onLogSynced() {
            if (dialog.opened) {
                if (dialog.following)
                    dialog.scrollToTail()
                else
                    transcriptView.contentY = Math.min(dialog._readingY,
                                                       Math.max(0, transcriptView.contentHeight - transcriptView.height))
            }
            dialog._updatingDocument = false
        }
    }

    contentItem: ColumnLayout {
        spacing: 12

        Rectangle {
            Layout.fillWidth: true
            Layout.fillHeight: true
            radius: 8
            color: Theme.background
            border.color: Theme.border
            clip: true

            Flickable {
                id: transcriptView
                objectName: "logFlickable"
                anchors.fill: parent
                anchors.margins: 2
                clip: true
                contentWidth: width
                contentHeight: Math.max(height, transcript.paintedHeight + 24)
                boundsBehavior: Flickable.StopAtBounds
                onContentYChanged: {
                    if (dialog.opened && !dialog._autoScrolling && !dialog._updatingDocument)
                        dialog.following = atYEnd
                }
                onHeightChanged: {
                    if (dialog.opened && dialog.following)
                        dialog.scrollToTail()
                }
                onContentHeightChanged: {
                    if (dialog.opened && dialog.following)
                        dialog.scrollToTail()
                }
                ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

                TextEdit {
                    id: transcript
                    objectName: "logTranscript"
                    width: transcriptView.width
                    height: Math.max(transcriptView.height, paintedHeight + 24)
                    textFormat: TextEdit.PlainText
                    readOnly: true
                    selectByMouse: true
                    wrapMode: TextEdit.WrapAnywhere
                    color: Theme.text
                    selectionColor: Theme.accentFill
                    selectedTextColor: Theme.text
                    leftPadding: 12
                    rightPadding: 21
                    topPadding: 12
                    bottomPadding: 12
                    font.family: Theme.monoFont
                    font.pixelSize: 13
                    Accessible.name: qsTr("Вывод записи")
                }

                Text {
                    visible: transcript.length === 0
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.top: parent.top
                    anchors.leftMargin: 12
                    anchors.rightMargin: 21
                    anchors.topMargin: 12
                    text: qsTr("Здесь появится вывод записи.")
                    color: Theme.subtle
                    wrapMode: Text.Wrap
                    font.family: Theme.monoFont
                    font.pixelSize: 13
                }
            }
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: 8

            ActionButton {
                id: copyAllButton
                objectName: "copyAllButton"
                compact: dialog.compact
                property bool copied: false
                text: copied ? qsTr("✓ Скопировано") : qsTr("Копировать всё")
                success: copied
                enabled: transcript.length > 0
                onClicked: {
                    if (transcript.length === 0)
                        return
                    const ok = backend.copyToClipboard(transcript.text)
                    if (ok) {
                        copied = true
                        copyResetTimer.restart()
                    }
                }

                Timer {
                    id: copyResetTimer
                    interval: 2000
                    onTriggered: copyAllButton.copied = false
                }
            }

            ActionButton {
                compact: dialog.compact
                text: qsTr("Очистить экран")
                enabled: transcript.length > 0
                onClicked: backend.clearLog()
            }

            Item { Layout.fillWidth: true }

            ActionButton {
                compact: dialog.compact
                text: qsTr("Закрыть")
                onClicked: dialog.close()
            }
        }
    }
}

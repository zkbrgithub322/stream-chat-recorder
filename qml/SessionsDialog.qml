import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

AppDialog {
    id: dialog

    title: qsTr("Сессии записи")
    preferredWidth: 850
    preferredHeight: 590

    property string selectedId: ""
    property string sessionNotice: ""
    property bool cleanupRequested: false
    readonly property bool canCleanSelection: selectedRow !== null
        && !["active", "recording", "processing"].includes(selectedRow.state)
    readonly property bool shortActions: availableWidth < 440
    readonly property var visibleRows: {
        const term = filter.text.trim().toLowerCase()
        const rows = backend.sessions || []
        if (!term.length)
            return rows
        return rows.filter(row => [row.channel, row.session_id, row.created].some(
            value => String(value || "").toLowerCase().includes(term)
        ))
    }
    readonly property var selectedRow: visibleRows.find(row => row.session_id === selectedId) || visibleRows[0] || null

    function moveSelection(offset) {
        if (!visibleRows.length)
            return
        const current = visibleRows.indexOf(selectedRow)
        const next = Math.max(0, Math.min(visibleRows.length - 1, current + offset))
        selectedId = visibleRows[next].session_id
        rowsView.positionViewAtIndex(next, ListView.Contain)
    }

    function requestCleanup(all, includeFiles) {
        const row = all ? null : selectedRow
        if ((!all && !canCleanSelection) || backend.sessionsBusy || backend.sessionCleanupBusy)
            return
        cleanupRequested = true
        cleanupConfirmation.selectionLabel = row ? qsTr("%1 · %2").arg(row.channel).arg(row.created) : ""
        backend.requestSessionCleanup(row ? row.session_id : "", includeFiles)
    }

    onOpened: {
        dialog.sessionNotice = ""
        backend.setSessionsVisible(true)
        filter.forceActiveFocus()
    }
    onAboutToHide: {
        cleanupRequested = false
        cleanupMenu.close()
        cleanupConfirmation.close()
    }
    onClosed: backend.setSessionsVisible(false)

    Connections {
        target: backend

        function onNoticeChanged() {
            if (dialog.opened)
                dialog.sessionNotice = backend.notice
        }

        function onSessionCleanupPreviewChanged() {
            const preview = backend.sessionCleanupPreview
            if (!preview.token)
                return
            if (!dialog.opened || !dialog.cleanupRequested) {
                backend.cancelSessionCleanup(preview.token)
                return
            }
            dialog.cleanupRequested = false
            cleanupConfirmation.plan = preview
            cleanupConfirmation.open()
        }
    }

    SessionCleanupDialog {
        id: cleanupConfirmation
        onConfirmed: token => backend.confirmSessionCleanup(token)
        onDismissed: token => backend.cancelSessionCleanup(token)
        onClosed: {
            if (dialog.opened && cleanupButton.enabled)
                cleanupButton.forceActiveFocus()
        }
    }

    contentItem: ColumnLayout {
        spacing: 10

        RowLayout {
            Layout.fillWidth: true
            spacing: 8

            InputField {
                id: filter
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                implicitHeight: dialog.compact ? 34 : 42
                placeholderText: qsTr("Канал, дата или UUID")
                Accessible.name: qsTr("Поиск сессий")
                onAccepted: rowsView.forceActiveFocus()
            }

            ActionButton {
                compact: dialog.compact
                text: backend.sessionsBusy ? qsTr("Загрузка…") : qsTr("Обновить")
                enabled: !backend.sessionsBusy && !backend.sessionCleanupBusy
                onClicked: backend.refreshSessions()
            }

            ActionButton {
                id: cleanupButton
                objectName: "sessionCleanupMenuButton"
                compact: dialog.compact
                text: backend.sessionCleanupBusy ? qsTr("Очистка…") : qsTr("Очистить…")
                enabled: !backend.sessionsBusy && !backend.sessionCleanupBusy && (backend.sessions || []).length > 0
                onClicked: cleanupMenu.open()

                Menu {
                    id: cleanupMenu
                    objectName: "sessionCleanupMenu"
                    parent: cleanupButton
                    x: cleanupButton.width - width
                    y: cleanupButton.height + 4
                    width: 280
                    padding: 5
                    popupType: Popup.Item

                    background: Rectangle {
                        radius: 10
                        color: Theme.header
                        border.color: Theme.strongBorder
                    }

                    AppMenuItem {
                        objectName: "cleanupSelectedListAction"
                        text: qsTr("Убрать выбранную из списка…")
                        iconName: "list-remove"
                        iconColor: "#fbbf77"
                        enabled: dialog.canCleanSelection
                        onTriggered: dialog.requestCleanup(false, false)
                    }

                    AppMenuItem {
                        objectName: "cleanupSelectedFilesAction"
                        text: qsTr("Удалить выбранную с файлами…")
                        iconName: "trash"
                        iconColor: "#f87171"
                        enabled: dialog.canCleanSelection
                        onTriggered: dialog.requestCleanup(false, true)
                    }

                    MenuSeparator {
                        padding: 4
                        contentItem: Rectangle {
                            implicitHeight: 1
                            color: Theme.border
                        }
                    }

                    AppMenuItem {
                        objectName: "cleanupAllListAction"
                        text: qsTr("Очистить весь список…")
                        iconName: "list-clear"
                        iconColor: "#fb923c"
                        onTriggered: dialog.requestCleanup(true, false)
                    }

                    AppMenuItem {
                        objectName: "cleanupAllFilesAction"
                        text: qsTr("Удалить все с файлами…")
                        iconName: "trash-all"
                        iconColor: "#fb7185"
                        onTriggered: dialog.requestCleanup(true, true)
                    }
                }
            }
        }

        GridLayout {
            id: sessionPanels
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            Layout.fillHeight: true
            columns: dialog.availableWidth < 515 && dialog.height >= 370 ? 1 : 2
            columnSpacing: 10
            rowSpacing: 7

            Rectangle {
                Layout.fillWidth: sessionPanels.columns === 1
                Layout.fillHeight: true
                Layout.preferredWidth: sessionPanels.columns === 1 ? -1 : Math.min(315, sessionPanels.width * 0.40)
                Layout.minimumWidth: sessionPanels.columns === 1 ? 0 : dialog.compact ? 135 : 190
                Layout.preferredHeight: 115
                radius: 8
                color: Theme.background
                border.color: rowsView.activeFocus ? Theme.accent : Theme.border
                clip: true

                ListView {
                    id: rowsView
                    objectName: "sessionList"
                    anchors.fill: parent
                    anchors.margins: 5
                    boundsBehavior: Flickable.StopAtBounds
                    model: dialog.visibleRows
                    spacing: 3
                    clip: true
                    activeFocusOnTab: true
                    keyNavigationEnabled: false
                    Keys.onUpPressed: dialog.moveSelection(-1)
                    Keys.onDownPressed: dialog.moveSelection(1)
                    Accessible.name: qsTr("Список сессий")
                    ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

                    delegate: ItemDelegate {
                        id: rowButton

                        required property var modelData
                        width: ListView.view.width - 7
                        highlighted: dialog.selectedRow !== null && modelData.session_id === dialog.selectedRow.session_id
                        leftPadding: 10
                        rightPadding: 10
                        topPadding: 9
                        bottomPadding: 9
                        focusPolicy: Qt.ClickFocus
                        Accessible.name: qsTr("%1, %2, %3").arg(
                            modelData.channel || qsTr("Без канала"), modelData.created || "", modelData.stateLabel || "")
                        onClicked: {
                            dialog.selectedId = modelData.session_id
                            rowsView.forceActiveFocus()
                        }

                        background: Rectangle {
                            radius: 7
                            color: rowButton.highlighted ? Theme.accentSoft : rowButton.hovered ? Theme.surface : "transparent"
                            border.color: rowButton.highlighted ? Theme.strongBorder : "transparent"
                        }

                        contentItem: Column {
                            spacing: 4

                            Label {
                                width: parent.width
                                text: rowButton.modelData.channel || qsTr("Без канала")
                                textFormat: Text.PlainText
                                elide: Text.ElideRight
                                color: Theme.text
                                font.family: Theme.bodyFont
                                font.pixelSize: 14
                                font.weight: Font.DemiBold
                            }

                            Label {
                                width: parent.width
                                text: rowButton.modelData.created || "—"
                                textFormat: Text.PlainText
                                elide: Text.ElideRight
                                color: Theme.subtle
                                font.family: Theme.bodyFont
                                font.pixelSize: 12
                            }

                            Label {
                                width: parent.width
                                text: rowButton.modelData.stateLabel || "—"
                                textFormat: Text.PlainText
                                elide: Text.ElideRight
                                color: rowButton.modelData.state === "processing" ? Theme.accent
                                     : rowButton.modelData.state === "error" ? Theme.live : Theme.muted
                                font.family: Theme.bodyFont
                                font.pixelSize: 12
                            }

                            StageProgressBar {
                                width: parent.width
                                visible: rowButton.modelData.state === "processing"
                                barHeight: 4
                                value: typeof rowButton.modelData.progress === "number" ? rowButton.modelData.progress : -1
                                percentText: rowButton.modelData.progressText || ""
                                labelPixelSize: 11
                                labelMinWidth: 40
                                labelObjectName: "sessionRowPercentLabel"
                                animate: dialog.opened
                            }
                        }
                    }
                }

                Label {
                    anchors.centerIn: parent
                    width: parent.width - 24
                    visible: dialog.visibleRows.length === 0
                    text: backend.sessionsBusy ? qsTr("Загрузка сессий…")
                          : filter.text.length ? qsTr("Совпадений нет") : qsTr("Сессий пока нет")
                    wrapMode: Text.Wrap
                    horizontalAlignment: Text.AlignHCenter
                    color: Theme.subtle
                    font.family: Theme.bodyFont
                    font.pixelSize: 13
                }
            }

            Rectangle {
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.preferredHeight: 135
                radius: 8
                color: Theme.surface
                border.color: Theme.border
                clip: true

                ColumnLayout {
                    anchors.fill: parent
                    spacing: 0

                    Rectangle {
                        id: recoveryProgressCard
                        objectName: "sessionRecoveryProgressCard"
                        Layout.fillWidth: true
                        visible: dialog.selectedRow !== null && dialog.selectedRow.state === "processing"
                        color: Theme.accentSoft
                        implicitHeight: recoveryCardLayout.implicitHeight + (dialog.compact ? 14 : 20)

                        ColumnLayout {
                            id: recoveryCardLayout
                            anchors.fill: parent
                            anchors.leftMargin: 12
                            anchors.rightMargin: 12
                            anchors.topMargin: dialog.compact ? 7 : 10
                            anchors.bottomMargin: dialog.compact ? 7 : 10
                            spacing: 6

                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 8

                                StatusPill {
                                    objectName: "sessionRecoveryStagePill"
                                    label: dialog.selectedRow ? (dialog.selectedRow.stateLabel || qsTr("Обработка")) : ""
                                    ink: Theme.accent
                                    fill: Theme.raised
                                }

                                Label {
                                    objectName: "sessionRecoveryPartLabel"
                                    visible: !!(dialog.selectedRow && dialog.selectedRow.partLabel)
                                    text: dialog.selectedRow ? (dialog.selectedRow.partLabel || "") : ""
                                    textFormat: Text.PlainText
                                    color: Theme.muted
                                    font.family: Theme.bodyFont
                                    font.pixelSize: 12
                                    font.weight: Font.Medium
                                }

                                Item { Layout.fillWidth: true }
                            }

                            Label {
                                objectName: "sessionRecoveryDetailLabel"
                                Layout.fillWidth: true
                                visible: text.length > 0
                                text: dialog.selectedRow ? (dialog.selectedRow.stageDetail || "") : ""
                                textFormat: Text.PlainText
                                color: Theme.text
                                font.family: Theme.bodyFont
                                font.pixelSize: 12
                                elide: Text.ElideRight

                                HoverHandler { id: recoveryDetailHover }
                                ToolTip.text: text
                                ToolTip.visible: recoveryDetailHover.hovered && truncated
                            }

                            StageProgressBar {
                                Layout.fillWidth: true
                                barHeight: 6
                                value: dialog.selectedRow && typeof dialog.selectedRow.progress === "number"
                                       ? dialog.selectedRow.progress : -1
                                percentText: dialog.selectedRow ? (dialog.selectedRow.progressText || "") : ""
                                labelObjectName: "sessionRecoveryPercentLabel"
                                animate: dialog.opened
                            }
                        }
                    }

                    Rectangle {
                        Layout.fillWidth: true
                        implicitHeight: 1
                        visible: recoveryProgressCard.visible
                        color: Theme.border
                    }

                    ScrollView {
                        id: detailsView
                        objectName: "sessionDetails"
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        Layout.margins: 2
                        clip: true
                        ScrollBar.horizontal.policy: ScrollBar.AlwaysOff

                        TextArea {
                            text: dialog.selectedRow ? dialog.selectedRow.details || "" : qsTr("Здесь появятся сведения о сессии.")
                            textFormat: TextEdit.PlainText
                            readOnly: true
                            selectByMouse: true
                            wrapMode: TextEdit.WrapAnywhere
                            color: dialog.selectedRow ? Theme.text : Theme.subtle
                            selectionColor: Theme.accentFill
                            selectedTextColor: Theme.text
                            padding: 12
                            rightPadding: 21
                            font.family: Theme.bodyFont
                            font.pixelSize: 13
                            background: Item {}
                            Accessible.name: qsTr("Сведения о выбранной сессии")
                        }
                    }
                }
            }
        }

        Label {
            Layout.fillWidth: true
            visible: text.length > 0
            text: dialog.sessionNotice
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
            maximumLineCount: 2
            elide: Text.ElideRight
            color: Theme.muted
            font.family: Theme.bodyFont
            font.pixelSize: 13
            HoverHandler { id: sessionNoticeHover }
            ToolTip.text: text
            ToolTip.visible: sessionNoticeHover.hovered && truncated
        }

        GridLayout {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            columns: sessionFiles.implicitWidth + sessionActions.implicitWidth + columnSpacing <= dialog.availableWidth ? 2 : 1
            columnSpacing: 7
            rowSpacing: 5

            RowLayout {
                id: sessionFiles
                Layout.fillWidth: true
                spacing: 7

                ActionButton {
                    compact: dialog.compact
                    text: qsTr("Папка")
                    enabled: !backend.sessionCleanupBusy && dialog.selectedRow !== null && !!dialog.selectedRow.canOpen
                    onClicked: backend.openSessionFolder(dialog.selectedRow.session_id)
                }

                ActionButton {
                    compact: dialog.compact
                    text: dialog.shortActions ? qsTr("Видео") : qsTr("Открыть видео")
                    spokenName: qsTr("Открыть видео")
                    enabled: !backend.sessionCleanupBusy && dialog.selectedRow !== null && !!dialog.selectedRow.canOpen
                    onClicked: backend.openSessionFile(dialog.selectedRow.session_id)
                }

                Item { Layout.fillWidth: true }
            }

            RowLayout {
                id: sessionActions
                Layout.alignment: Qt.AlignRight
                spacing: 7

                ActionButton {
                    compact: dialog.compact
                    primary: true
                    text: dialog.shortActions ? qsTr("Повторить") : qsTr("Повторить обработку")
                    spokenName: qsTr("Повторить обработку")
                    enabled: !backend.sessionCleanupBusy && dialog.selectedRow !== null && !!dialog.selectedRow.can_retry
                    hint: (dialog.selectedRow ? dialog.selectedRow.block_reason : "") || spokenName
                    onClicked: backend.processSession(dialog.selectedRow.session_id)
                }

                ActionButton {
                    compact: dialog.compact
                    objectName: "sessionsDoneButton"
                    text: qsTr("Закрыть")
                    onClicked: dialog.close()
                }
            }
        }
    }
}

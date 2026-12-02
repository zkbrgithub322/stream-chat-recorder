import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

Item {
    id: card
    objectName: "channelCard"

    required property var entry
    property bool playPetals: false
    signal stopRequested(var entry)
    signal removalRequested(var entry)
    signal logRequested(string login)
    signal offlineRecordRequested(var entry)
    signal disableChannelChatRequested(var entry)

    readonly property string stage: entry.stage || "idle"
    readonly property bool compact: width < 565
    readonly property bool hasPetals: entry.login === "alinadef"
    readonly property bool liveNow: entry.isLive && !entry.active && stage === "idle"
    readonly property color stageTone: Theme.stageTone(stage, liveNow)
    readonly property bool showsProgress: typeof entry.progress === "number" && entry.progress >= 0
    readonly property string information: entry.active || (stage !== "idle" && entry.detail)
                                            ? (entry.detail || "")
                                            : ([entry.game, entry.title].filter(value => value).join(" · ") || entry.detail || "")
    readonly property string stateLabel: liveNow
                                         ? qsTr("В эфире · %1").arg(Number(entry.viewers || 0).toLocaleString(Qt.locale(), "f", 0))
                                         : entry.badge || qsTr("Офлайн")

    implicitHeight: content.implicitHeight + content.anchors.topMargin + content.anchors.bottomMargin
    height: implicitHeight

    Rectangle {
        anchors.fill: parent
        radius: 13
        color: card.hasPetals ? (hover.hovered ? "#372537" : "#2b2030")
                              : (hover.hovered ? Theme.raised : Theme.surface)
        border.color: card.hasPetals ? "#d17b9e" : card.entry.active ? Theme.strongBorder : Theme.border
        Behavior on color { ColorAnimation { duration: Theme.quickMotion } }

        Rectangle {
            anchors.left: parent.left
            anchors.verticalCenter: parent.verticalCenter
            height: parent.height - 26
            width: 3
            radius: 1.5
            color: card.stageTone
            opacity: card.entry.active || card.liveNow ? 1 : 0
            Behavior on opacity { NumberAnimation { duration: Theme.quickMotion } }
        }
    }

    Loader {
        anchors.fill: parent
        anchors.margins: 3
        active: card.hasPetals
        sourceComponent: PetalFall { animate: card.playPetals }
    }

    HoverHandler { id: hover }

    TapHandler {
        acceptedButtons: Qt.RightButton
        onTapped: menu.popup()
    }

    GridLayout {
        id: content
        anchors.fill: parent
        anchors.leftMargin: 16
        anchors.rightMargin: 14
        anchors.topMargin: card.compact ? 10 : 14
        anchors.bottomMargin: card.compact ? 10 : 15
        columns: card.compact ? 2 : 3
        columnSpacing: 13
        rowSpacing: 8

        Rectangle {
            Layout.alignment: Qt.AlignTop
            Layout.preferredWidth: 44
            Layout.preferredHeight: 44
            radius: 10
            color: Theme.accentSoft
            border.color: Theme.strongBorder
            clip: true

            Text {
                anchors.centerIn: parent
                visible: avatar.status !== Image.Ready
                text: String(card.entry.displayName || card.entry.login || "?").slice(0, 1).toUpperCase()
                textFormat: Text.PlainText
                color: Theme.accent
                font.family: Theme.bodyFont
                font.pixelSize: 20
                font.weight: Font.DemiBold
                Accessible.ignored: true
            }

            Image {
                id: avatar
                anchors.fill: parent
                anchors.margins: 1
                source: card.entry.avatarUrl || ""
                fillMode: Image.PreserveAspectCrop
                asynchronous: true
                sourceSize.width: 88
                sourceSize.height: 88
                Accessible.ignored: true
            }
        }

        ColumnLayout {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            spacing: 4

            Item {
                Layout.fillWidth: true
                implicitHeight: Math.max(channelName.implicitHeight, statePill.implicitHeight)

                Label {
                    id: channelName
                    anchors.left: parent.left
                    anchors.verticalCenter: parent.verticalCenter
                    width: Math.max(0, Math.min(implicitWidth, parent.width - statePill.width
                        - (pinBadge.visible ? pinBadge.width + 6 : 0)
                        - (autoRecordBadge.visible ? autoRecordBadge.width + 6 : 0) - 9))
                    text: card.entry.displayName || card.entry.login || ""
                    textFormat: Text.PlainText
                    font.family: Theme.bodyFont
                    font.pixelSize: 16
                    font.weight: Font.DemiBold
                    color: Theme.text
                    elide: Text.ElideRight

                    HoverHandler { id: nameHover }
                    ToolTip {
                        text: channelName.text
                        visible: channelName.truncated && nameHover.hovered
                        width: Math.min(450, implicitWidth, card.width - 14)
                        delay: 400
                    }
                }

                Rectangle {
                    id: pinBadge
                    objectName: "pinBadge"
                    visible: !!card.entry.pinned && !!backend.settings.pin_streamers
                    anchors.left: channelName.right
                    anchors.leftMargin: 6
                    anchors.verticalCenter: parent.verticalCenter
                    width: 18
                    height: 18
                    radius: 4
                    color: pinMouseArea.containsMouse ? Theme.hover : Theme.accentSoft
                    border.color: Theme.strongBorder
                    border.width: 1

                    Canvas {
                        id: pinCanvas
                        anchors.centerIn: parent
                        width: 12
                        height: 12
                        contextType: "2d"
                        onPaint: {
                            context.reset()
                            context.save()
                            context.translate(6, 6)
                            context.rotate(-Math.PI / 4)
                            context.fillStyle = Theme.accent
                            context.strokeStyle = Theme.accent
                            context.lineWidth = 1.4
                            context.beginPath()
                            context.arc(0, -2.5, 2.5, 0, Math.PI * 2)
                            context.fill()
                            context.beginPath()
                            context.moveTo(0, 0)
                            context.lineTo(0, 4.5)
                            context.stroke()
                            context.restore()
                        }
                    }

                    ToolTip {
                        text: qsTr("Закреплённый стример (нажмите, чтобы открепить)")
                        visible: pinMouseArea.containsMouse
                        delay: 300
                    }

                    MouseArea {
                        id: pinMouseArea
                        anchors.fill: parent
                        cursorShape: Qt.PointingHandCursor
                        hoverEnabled: true
                        onClicked: backend.togglePinChannel(card.entry.login)
                    }
                }

                Rectangle {
                    id: autoRecordBadge
                    objectName: "autoRecordBadge"
                    visible: !!card.entry.autoRecord
                    anchors.left: pinBadge.visible ? pinBadge.right : channelName.right
                    anchors.leftMargin: 6
                    anchors.verticalCenter: parent.verticalCenter
                    width: autoRecordBadgeLabel.implicitWidth + 10
                    height: 18
                    radius: 4
                    color: Theme.accentSoft
                    border.color: Theme.strongBorder
                    border.width: 1

                    Label {
                        id: autoRecordBadgeLabel
                        anchors.centerIn: parent
                        text: qsTr("Авто")
                        textFormat: Text.PlainText
                        color: Theme.accent
                        font.family: Theme.bodyFont
                        font.pixelSize: 11
                        font.weight: Font.DemiBold
                    }

                    HoverHandler { id: autoRecordHover }
                    ToolTip {
                        text: qsTr("Автозапись включена: запись начнётся автоматически при старте эфира")
                        visible: autoRecordHover.hovered
                        width: Math.min(340, implicitWidth, card.width - 14)
                        delay: 300
                    }
                }

                StatusPill {
                    id: statePill
                    anchors.left: autoRecordBadge.visible ? autoRecordBadge.right : (pinBadge.visible ? pinBadge.right : channelName.right)
                    anchors.leftMargin: 9
                    anchors.verticalCenter: parent.verticalCenter
                    label: card.stateLabel
                    ink: card.stageTone
                    fill: Theme.stageFill(card.stage, card.liveNow)
                }
            }

            Label {
                id: detailLabel
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                visible: text.length > 0
                text: card.information
                textFormat: Text.PlainText
                color: Theme.muted
                font.family: Theme.bodyFont
                font.pixelSize: 13
                elide: Text.ElideRight

                HoverHandler { id: detailHover }
                ToolTip {
                    text: detailLabel.text
                    visible: detailLabel.truncated && detailHover.hovered
                    width: Math.min(450, implicitWidth, card.width - 14)
                    delay: 400
                }
            }

            Label {
                id: telemetryLabel
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                visible: card.entry.active && text.length > 0
                text: card.entry.telemetry || ""
                textFormat: Text.PlainText
                color: Theme.subtle
                font.family: Theme.bodyFont
                font.pixelSize: 12
                elide: Text.ElideRight

                HoverHandler { id: telemetryHover }
                ToolTip {
                    text: telemetryLabel.text
                    visible: telemetryLabel.truncated && telemetryHover.hovered
                    width: Math.min(450, implicitWidth, card.width - 14)
                    delay: 400
                }
            }
        }

        ColumnLayout {
            Layout.columnSpan: card.compact ? 2 : 1
            Layout.alignment: Qt.AlignRight | Qt.AlignVCenter
            spacing: 8

            RowLayout {
                Layout.alignment: Qt.AlignRight
                spacing: 6

                ActionButton {
                    text: qsTr("Ждать")
                    compact: true
                    visible: !card.entry.active && !card.entry.isLive
                    hint: qsTr("Начать запись при запуске эфира")
                    onClicked: backend.startRecording(card.entry.login, true)
                }

                ActionButton {
                    objectName: "recordStreamButton"
                    text: qsTr("Запись")
                    compact: true
                    primary: true
                    visible: !card.entry.active
                    onClicked: {
                        if (card.entry.isOffline === true)
                            card.offlineRecordRequested(card.entry)
                        else
                            backend.startRecording(card.entry.login, false)
                    }
                }

                ActionButton {
                    text: card.stage === "reconnecting" && card.entry.hasMedia
                          ? qsTr("Обработать") : card.entry.hasMedia ? qsTr("Стоп") : qsTr("Отменить")
                    compact: true
                    primary: !card.entry.hasMedia || card.stage === "reconnecting"
                    destructive: card.entry.hasMedia && card.stage !== "reconnecting"
                    visible: card.entry.active && card.entry.canStop
                    onClicked: card.stopRequested(card.entry)
                }

                ActionButton {
                    text: qsTr("Лог")
                    compact: true
                    visible: card.entry.active && card.entry.hasLog
                    onClicked: card.logRequested(card.entry.login)
                }

                ActionButton {
                    objectName: "chatPositionButton"
                    text: qsTr("Чат")
                    compact: true
                    spokenName: qsTr("Редактор позиции чата для %1").arg(card.entry.displayName || card.entry.login)
                    hint: card.entry.recordChat !== false
                          ? qsTr("Открыть редактор позиции чата")
                          : qsTr("Открыть редактор (запись чата отключена для этого стримера)")
                    opacity: card.entry.recordChat !== false ? 1.0 : 0.65
                    onClicked: backend.openChatEditor(card.entry.login)
                }

                ActionButton {
                    id: moreButton
                    objectName: "channelMoreButton"
                    text: "…"
                    compact: true
                    spokenName: qsTr("Действия для %1").arg(card.entry.displayName || card.entry.login)
                    hint: qsTr("Открыть папку или журнал")
                    onClicked: {
                        if (menu.visible) {
                            menu.close()
                            return
                        }
                        const overlay = Overlay.overlay
                        const top = moreButton.mapToItem(overlay, 0, 0).y
                        const below = moreButton.height + 4
                        // A closed menu can report a smaller height before its items are laid out.
                        let maximumHeight = menu.topPadding + menu.bottomPadding
                        for (let i = 0; i < menu.count; ++i)
                            maximumHeight += menu.itemAt(i).implicitHeight
                        if (top + below + maximumHeight <= overlay.height)
                            menu.popup(moreButton, moreButton.width - menu.width, below)
                        else
                            menu.popup(moreButton, -menu.width - 4, 0)
                    }

                    Menu {
                        id: menu
                        objectName: "channelActionsMenu"
                        parent: moreButton
                        width: 248
                        height: Math.min(implicitHeight, Overlay.overlay ? Overlay.overlay.height - 8 : implicitHeight)
                        margins: 4
                        padding: 5
                        popupType: Popup.Item
                        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutsideParent

                        background: Rectangle {
                            radius: 10
                            color: Theme.header
                            border.color: Theme.strongBorder
                        }

                        AppMenuItem {
                            objectName: "pinMenuItem"
                            text: card.entry.pinned ? qsTr("Открепить") : qsTr("Закрепить")
                            iconName: card.entry.pinned ? "pin-off" : "pin"
                            iconColor: "#c084fc"
                            visible: !!backend.settings.pin_streamers
                            height: visible ? implicitHeight : 0
                            onTriggered: backend.togglePinChannel(card.entry.login)
                        }
                        AppMenuItem {
                            objectName: "autoRecordMenuItem"
                            text: card.entry.autoRecord ? qsTr("Отключить автозапись") : qsTr("Автозапись эфиров")
                            iconName: card.entry.autoRecord ? "auto-record-off" : "auto-record"
                            iconColor: "#fb7185"
                            onTriggered: backend.toggleChannelAutoRecord(card.entry.login)
                        }
                        AppMenuItem {
                            text: qsTr("Ждать начала эфира")
                            iconName: "wait-clock"
                            iconColor: "#facc15"
                            visible: !card.entry.active && card.entry.isLive
                            height: visible ? implicitHeight : 0
                            onTriggered: backend.startRecording(card.entry.login, true)
                        }
                        AppMenuItem {
                            objectName: "chatToggleMenuItem"
                            text: card.entry.recordChat !== false ? qsTr("Отключить запись чата") : qsTr("Включить запись чата")
                            iconName: card.entry.recordChat !== false ? "chat-off" : "chat"
                            iconColor: "#a78bfa"
                            onTriggered: {
                                if (card.entry.recordChat !== false)
                                    card.disableChannelChatRequested(card.entry)
                                else
                                    backend.toggleChannelChat(card.entry.login)
                            }
                        }
                        AppMenuItem {
                            text: qsTr("Открыть папку")
                            iconName: "folder-open"
                            iconColor: "#fbbf77"
                            onTriggered: backend.openFolder(card.entry.login)
                        }
                        AppMenuItem {
                            text: qsTr("Изменить папку…")
                            iconName: "folder-edit"
                            iconColor: "#60a5fa"
                            onTriggered: backend.chooseChannelDirectory(card.entry.login)
                        }
                        AppMenuItem {
                            text: qsTr("Сбросить папку")
                            iconName: "folder-reset"
                            iconColor: "#fb923c"
                            enabled: !!card.entry.folder
                            onTriggered: backend.resetChannelDirectory(card.entry.login)
                        }
                        AppMenuItem {
                            text: qsTr("Открыть запись")
                            iconName: "video-play"
                            iconColor: "#6ee7b7"
                            enabled: !!card.entry.savedFile
                            onTriggered: backend.openRecording(card.entry.login)
                        }
                        AppMenuItem {
                            text: qsTr("Открыть лог")
                            iconName: "log-file"
                            iconColor: "#7dd3fc"
                            enabled: card.entry.active || card.entry.hasLog
                            onTriggered: card.logRequested(card.entry.login)
                        }
                        AppMenuItem {
                            text: qsTr("Удалить из списка")
                            iconName: "trash"
                            iconColor: "#f87171"
                            enabled: !card.entry.active
                            onTriggered: card.removalRequested(card.entry)
                        }
                    }
                }
            }

            RowLayout {
                visible: card.showsProgress
                Layout.alignment: Qt.AlignRight
                spacing: 7

                ProgressBar {
                    id: progress
                    Layout.preferredWidth: 91
                    implicitHeight: 6
                    from: 0
                    to: 100
                    value: card.showsProgress ? card.entry.progress : 0

                    Accessible.name: qsTr("Прогресс обработки записи")

                    background: Rectangle {
                        radius: 3
                        color: Theme.background
                    }

                    contentItem: Item {
                        Rectangle {
                            width: parent.width * progress.visualPosition
                            height: parent.height
                            radius: 3
                            color: Theme.accent
                            Behavior on width { NumberAnimation { duration: 190; easing.type: Easing.OutCubic } }
                        }
                    }
                }

                Label {
                    Layout.minimumWidth: 44
                    horizontalAlignment: Text.AlignRight
                    text: qsTr("%1%").arg(Math.round(progress.value))
                    color: Theme.accent
                    font.family: Theme.bodyFont
                    font.pixelSize: 12
                    font.weight: Font.DemiBold
                }
            }
        }
    }
}

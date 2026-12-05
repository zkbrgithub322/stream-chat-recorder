import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Window

ApplicationWindow {
    id: window

    objectName: "streamChatRecorderMain"
    visible: false
    width: backend ? backend.windowWidth : 762
    height: backend ? backend.windowHeight : 730
    minimumWidth: backend.minimumWindowWidth
    minimumHeight: backend.minimumWindowHeight
    color: Theme.background
    title: qsTr("Stream & Chat Recorder %1").arg(backend.version)
    font.family: Theme.bodyFont
    font.pixelSize: 14
    palette.window: Theme.background
    palette.windowText: Theme.text
    palette.base: Theme.surface
    palette.text: Theme.text
    palette.button: Theme.raised
    palette.buttonText: Theme.text
    palette.highlight: Theme.accentFill
    palette.highlightedText: Theme.text
    palette.toolTipBase: Theme.raised
    palette.toolTipText: Theme.text

    property bool closeAllowed: false
    property bool noticeVisible: false
    property size pendingWindowSize: Qt.size(0, 0)
    readonly property bool compactHeight: height < 540
    readonly property bool scrollSetup: height < 370
    readonly property bool compactHeader: compactHeight || width < 680
    readonly property int outerMargin: width < 640 ? 12 : width < 760 ? 18 : 28

    function openLog(login) {
        backend.showLog(login)
        logDialog.open()
    }

    function addChannel() {
        const value = channelInput.text.trim()
        if (value.length) {
            backend.addChannel(value)
            channelInput.clear()
        }
    }

    function requestStop(entry) {
        stopDialog.login = entry.login
        if (!entry.hasMedia) {
            stopDialog.title = qsTr("Отменить ожидание?")
            stopDialog.message = qsTr("Stream & Chat Recorder прекратит ожидание эфира %1.").arg(entry.displayName || entry.login)
            stopDialog.actionText = qsTr("Отменить ожидание")
        } else if (entry.stage === "reconnecting") {
            stopDialog.title = qsTr("Обработать записанные части?")
            stopDialog.message = qsTr("Stream & Chat Recorder прекратит ждать перезапуск эфира %1 и начнёт обработку записанных частей.").arg(entry.displayName || entry.login)
            stopDialog.actionText = qsTr("Обработать")
        } else {
            stopDialog.title = qsTr("Остановить запись?")
            stopDialog.message = qsTr("Stream & Chat Recorder завершит запись %1 и обработает сохранённые части.").arg(entry.displayName || entry.login)
            stopDialog.actionText = qsTr("Остановить запись")
        }
        stopDialog.open()
    }

    function requestOfflineRecord(entry) {
        offlineRecordDialog.login = entry.login
        offlineRecordDialog.displayName = entry.displayName || entry.login
        offlineRecordDialog.open()
    }

    function requestDisableGlobalChat() {
        disableChatDialog.mode = "global"
        disableChatDialog.login = ""
        disableChatDialog.message = qsTr("Новые записи всех стримеров будут сохраняться без чата и без наложения чата на видео. Отключить запись чата?")
        disableChatDialog.open()
    }

    function requestDisableChannelChat(entry) {
        disableChatDialog.mode = "channel"
        disableChatDialog.login = entry.login
        disableChatDialog.message = qsTr("Новые записи для %1 будут сохраняться без чата и без наложения чата на видео. Отключить запись чата для этого стримера?").arg(entry.displayName || entry.login)
        disableChatDialog.open()
    }

    function queueWindowSize() {
        if (window.visibility !== Window.Windowed || width < minimumWidth || height < minimumHeight)
            return
        window.pendingWindowSize = Qt.size(width, height)
        windowSizeSaveTimer.restart()
    }

    function flushWindowSize() {
        if (window.pendingWindowSize.width === 0)
            return
        windowSizeSaveTimer.stop()
        backend.saveWindowSize(window.pendingWindowSize.width, window.pendingWindowSize.height)
        window.pendingWindowSize = Qt.size(0, 0)
    }

    onWidthChanged: window.queueWindowSize()
    onHeightChanged: window.queueWindowSize()
    onScrollSetupChanged: {
        if (scrollSetup && channelList)
            Qt.callLater(channelList.showSetup)
    }
    onClosing: event => {
        window.flushWindowSize()
        if (!closeAllowed) {
            event.accepted = false
            backend.requestClose()
        }
    }
    onVisibilityChanged: {
        if (visibility === Window.Minimized && backend.settings.hide_to_tray)
            backend.requestTray()
        if (visibility !== Window.Hidden && visibility !== Window.Minimized && backend.checkToolSetup)
            backend.checkToolSetup()
    }

    Connections {
        target: backend

        function onShowWindow() {
            window.showNormal()
            window.raise()
            window.requestActivate()
        }

        function onHideWindow() {
            window.flushWindowSize()
            window.hide()
        }

        function onAllowClose() {
            window.flushWindowSize()
            window.closeAllowed = true
            Qt.callLater(window.close)
        }

        function onConfirmExitRequested(message) {
            if (window.visibility === Window.Hidden)
                window.showNormal()
            exitDialog.message = message
            exitDialog.open()
        }

        function onNoticeChanged() {
            window.noticeVisible = backend.notice.length > 0
            noticeTimer.restart()
        }
    }

    Connections {
        target: backend
        ignoreUnknownSignals: true
        function onToolSetupRequested() { toolSetupDialog.open() }
    }

    Timer {
        id: noticeTimer
        interval: 8500
        onTriggered: window.noticeVisible = false
    }

    Timer {
        id: windowSizeSaveTimer
        interval: 350
        onTriggered: window.flushWindowSize()
    }

    Shortcut {
        sequence: "Ctrl+L"
        onActivated: {
            if (window.scrollSetup)
                channelList.showSetup()
            channelInput.forceActiveFocus()
        }
    }
    Shortcut {
        sequence: "Ctrl+R"
        enabled: !backend.refreshing
        onActivated: backend.refresh()
    }
    Shortcut {
        sequence: "Ctrl+J"
        onActivated: sessionsDialog.open()
    }

    header: Rectangle {
        implicitHeight: Math.max(window.compactHeader ? 0 : 79,
                                 headerLayout.implicitHeight + headerLayout.verticalPadding * 2)
        color: Theme.header

        Rectangle {
            anchors.bottom: parent.bottom
            width: parent.width
            height: 1
            color: Theme.border
        }

        GridLayout {
            id: headerLayout
            anchors.fill: parent
            anchors.leftMargin: window.outerMargin
            anchors.rightMargin: window.outerMargin
            anchors.topMargin: verticalPadding
            anchors.bottomMargin: verticalPadding
            columns: brand.implicitWidth + headerActions.implicitWidth + columnSpacing <= width ? 2 : 1
            readonly property int verticalPadding: window.compactHeader || columns === 1 ? 8 : 0
            columnSpacing: 11
            rowSpacing: 6

            RowLayout {
                id: brand
                Layout.fillWidth: true
                spacing: window.compactHeader ? 8 : 11

                Image {
                    Layout.preferredWidth: window.compactHeader ? 32 : 38
                    Layout.preferredHeight: Layout.preferredWidth
                    source: "../assets/icon.png"
                    sourceSize.width: 76
                    sourceSize.height: 76
                    fillMode: Image.PreserveAspectFit
                    Accessible.ignored: true
                }

                Label {
                    text: "Stream & Chat Recorder"
                    textFormat: Text.PlainText
                    Layout.minimumWidth: 0
                    elide: Text.ElideRight
                    font.family: Theme.bodyFont
                    font.pixelSize: window.compactHeader ? 20 : 22
                    font.weight: Font.DemiBold
                    color: Theme.text
                }

                ActionButton {
                    text: qsTr("v%1").arg(backend.version)
                    compact: true
                    hint: qsTr("История версий")
                    spokenName: qsTr("Версия %1. Открыть историю версий").arg(backend.version)
                    onClicked: changelogDialog.open()
                }

                Item { Layout.fillWidth: true }
            }

            RowLayout {
                id: headerActions
                Layout.alignment: Qt.AlignRight
                spacing: window.compactHeader ? 6 : 11

                ActionButton {
                    compact: window.compactHeader
                    text: qsTr("Папка")
                    hint: backend.downloadDirectory
                    onClicked: backend.openFolder("")
                }

                ActionButton {
                    objectName: "changeGlobalDirectoryButton"
                    compact: window.compactHeader
                    text: qsTr("Сменить…")
                    hint: qsTr("Выбрать другую общую папку для записей")
                    onClicked: backend.chooseGlobalDirectory()
                }

                ActionButton {
                    compact: window.compactHeader
                    text: backend.refreshing ? qsTr("Обновляем…") : qsTr("Обновить")
                    Layout.preferredWidth: window.compactHeader ? 103 : 111
                    enabled: !backend.refreshing
                    hint: qsTr("Проверить статусы стримеров · Ctrl+R")
                    onClicked: backend.refresh()
                }

                ActionButton {
                    objectName: "settingsButton"
                    compact: window.compactHeader
                    Layout.preferredWidth: window.compactHeader ? 36 : 42
                    spokenName: qsTr("Настройки")
                    hint: qsTr("Настройки")
                    onClicked: settingsDialog.open()

                    contentItem: Item {
                        Item {
                            anchors.centerIn: parent
                            width: 16
                            height: 16

                            Rectangle {
                                anchors.centerIn: parent
                                width: 11
                                height: 11
                                radius: 5.5
                                color: "transparent"
                                border.color: Theme.text
                                border.width: 2
                            }

                            Repeater {
                                model: 8

                                delegate: Item {
                                    required property int index
                                    anchors.fill: parent
                                    rotation: index * 45

                                    Rectangle {
                                        anchors.horizontalCenter: parent.horizontalCenter
                                        width: 2
                                        height: 4
                                        radius: 1
                                        color: Theme.text
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.leftMargin: window.outerMargin
        anchors.rightMargin: window.outerMargin
        anchors.topMargin: window.compactHeight ? 9 : 20
        anchors.bottomMargin: window.compactHeight ? 7 : 14
        spacing: window.compactHeight ? 7 : 13

        Item {
            id: setupSlot
            Layout.fillWidth: true
            Layout.preferredHeight: setup.implicitHeight
            visible: !window.scrollSetup
        }

        ColumnLayout {
            id: setup
            parent: window.scrollSetup && channelList.headerItem ? channelList.headerItem.setupSlot : setupSlot
            width: parent ? parent.width : 0
            height: implicitHeight
            spacing: window.compactHeight ? 7 : 13

            Rectangle {
                Layout.fillWidth: true
                implicitHeight: addControls.implicitHeight + 2 * addControls.anchors.margins + 1
                color: Theme.surface
                border.color: Theme.border
                radius: 13

                ColumnLayout {
                    id: addControls
                    anchors.fill: parent
                    anchors.margins: window.compactHeight ? 9 : 13
                    spacing: window.compactHeight ? 5 : 7

                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8

                        InputField {
                            id: channelInput
                            objectName: "channelInput"
                            Layout.fillWidth: true
                            implicitHeight: window.compactHeight ? 34 : 42
                            placeholderText: qsTr("Имя стримера или ссылка на Twitch")
                            Accessible.name: qsTr("Имя стримера или ссылка на Twitch")
                            onAccepted: window.addChannel()
                        }

                        ActionButton {
                            Layout.preferredHeight: channelInput.implicitHeight
                            text: qsTr("Добавить")
                            primary: true
                            enabled: channelInput.text.trim().length > 0
                            onClicked: window.addChannel()
                        }
                    }

                    GridLayout {
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        columns: chatOption.implicitWidth + routeOptions.implicitWidth + columnSpacing <= addControls.width ? 2 : 1
                        columnSpacing: 14
                        rowSpacing: 6

                        RowLayout {
                            id: chatOption
                            Layout.fillWidth: true
                            spacing: 12

                            PreferenceCheck {
                                id: recordChatToggle
                                objectName: "recordChatToggle"
                                Layout.preferredHeight: qualityCombo.implicitHeight
                                text: qsTr("Записывать чат")
                                checked: !!backend.settings.record_chat
                                onToggled: {
                                    const wantChecked = checked
                                    checked = Qt.binding(() => !!backend.settings.record_chat)
                                    if (!wantChecked)
                                        window.requestDisableGlobalChat()
                                    else
                                        backend.setPreference("record_chat", true)
                                }
                            }

                            RowLayout {
                                spacing: 6

                                Label {
                                    objectName: "recordingQualityLabel"
                                    Layout.fillHeight: true
                                    text: qsTr("Качество")
                                    color: Theme.muted
                                    font: recordChatToggle.font
                                    verticalAlignment: Text.AlignVCenter
                                }

                                ComboBox {
                                    id: qualityCombo
                                    objectName: "recordingQualityCombo"
                                    implicitWidth: 126
                                    implicitHeight: 29
                                    padding: 8
                                    verticalPadding: 0
                                    font: recordChatToggle.font
                                    hoverEnabled: true
                                    palette.dark: Theme.muted
                                    palette.mid: Theme.strongBorder
                                    model: [
                                        { value: "auto", label: qsTr("Авто") },
                                        { value: "720", label: "720p" },
                                        { value: "1080", label: "1080p" },
                                        { value: "1440", label: "2K (1440p)" }
                                    ]
                                    textRole: "label"
                                    valueRole: "value"
                                    currentValue: backend.settings.recording_quality || "auto"
                                    onActivated: index => backend.setRecordingQuality(valueAt(index))

                                    Accessible.name: qsTr("Качество записи")
                                    ToolTip.text: qsTr("Применяется к новым записям и ожиданиям.\nЕсли нужного разрешения нет, выбирается доступное.")
                                    ToolTip.delay: 450
                                    ToolTip.visible: !popup.visible && (hovered || visualFocus)

                                    contentItem: Text {
                                        text: qualityCombo.displayText
                                        textFormat: Text.PlainText
                                        font: qualityCombo.font
                                        color: Theme.text
                                        verticalAlignment: Text.AlignVCenter
                                        elide: Text.ElideRight
                                    }

                                    background: Rectangle {
                                        radius: 9
                                        color: qualityCombo.hovered || qualityCombo.down ? Theme.hover : Theme.raised
                                        border.width: qualityCombo.visualFocus ? 2 : 1
                                        border.color: qualityCombo.visualFocus ? Theme.accent : Theme.border
                                    }
                                }
                            }

                            Item { Layout.fillWidth: true }
                        }

                        RowLayout {
                            id: routeOptions
                            readonly property bool direct: !!backend.settings.direct_recording
                            Layout.alignment: Qt.AlignRight
                            spacing: 4

                            Label {
                                Layout.rightMargin: 3
                                text: qsTr("Запись")
                                color: Theme.subtle
                                font.family: Theme.bodyFont
                                font.pixelSize: 12
                            }

                            ActionButton {
                                objectName: "proxyRecordingButton"
                                compact: true
                                Layout.preferredHeight: 29
                                primary: !routeOptions.direct
                                text: qsTr("Авто")
                                spokenName: qsTr("Автоматический маршрут записи")
                                Accessible.description: primary ? qsTr("Выбрано") : ""
                                onClicked: backend.setPreference("direct_recording", false)
                            }

                            ActionButton {
                                objectName: "directRecordingButton"
                                compact: true
                                Layout.preferredHeight: 29
                                primary: routeOptions.direct
                                text: qsTr("Напрямую")
                                spokenName: qsTr("Прямая запись")
                                Accessible.description: primary ? qsTr("Выбрано") : ""
                                onClicked: backend.setPreference("direct_recording", true)
                            }

                            ActionButton {
                                objectName: "recordingRouteHelpButton"
                                compact: true
                                Layout.preferredHeight: 29
                                text: "?"
                                hint: qsTr("Справка о маршруте записи")
                                spokenName: hint
                                onClicked: recordingRouteDialog.open()
                            }
                        }
                    }
                }
            }

            RowLayout {
                Layout.fillWidth: true
                Layout.topMargin: 3
                spacing: 10

                Label {
                    text: qsTr("Мои стримеры")
                    font.family: Theme.bodyFont
                    font.pixelSize: 18
                    font.weight: Font.DemiBold
                    color: Theme.text
                }

                Label {
                    Layout.fillWidth: true
                    text: backend.summary
                    textFormat: Text.PlainText
                    elide: Text.ElideRight
                    color: Theme.muted
                    font.family: Theme.bodyFont
                    font.pixelSize: 13
                }

                ActionButton {
                    compact: window.compactHeight
                    text: qsTr("Сессии")
                    hint: (backend.activeRecoveries || []).length > 0
                          ? qsTr("Идёт обработка сессий: %1 · Ctrl+J").arg(backend.activeRecoveries.length)
                          : qsTr("История записей · Ctrl+J")
                    onClicked: sessionsDialog.open()

                    Rectangle {
                        objectName: "sessionsActiveDot"
                        visible: (backend.activeRecoveries || []).length > 0
                        width: 7
                        height: 7
                        radius: 3.5
                        color: Theme.accent
                        anchors.top: parent.top
                        anchors.right: parent.right
                        anchors.margins: 5
                        Accessible.ignored: true
                    }
                }
            }
        }

        Item {
            Layout.fillHeight: true
            Layout.fillWidth: true

            ListView {
                id: channelList
                objectName: "channelList"
                anchors.fill: parent
                model: backend.channels
                spacing: 8
                boundsBehavior: Flickable.StopAtBounds
                clip: true
                reuseItems: true
                ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

                function showSetup() {
                    channelList.forceLayout()
                    channelList.positionViewAtBeginning()
                }

                Component.onCompleted: Qt.callLater(channelList.showSetup)

                header: Item {
                    property alias setupSlot: scrollSetupSlot

                    width: channelList.width - 8
                    height: scrollSetupSlot.height + (pinOfferBanner.visible ?
                        pinOfferBanner.height + (window.scrollSetup ? 8 : 0) : 0)
                        + (window.scrollSetup || pinOfferBanner.visible ? 8 : 0)

                    Item {
                        id: scrollSetupSlot
                        width: parent.width
                        height: window.scrollSetup ? setup.implicitHeight : 0
                    }

                    Rectangle {
                        id: pinOfferBanner
                        objectName: "pinOfferBanner"
                        width: parent.width
                        y: scrollSetupSlot.height + (window.scrollSetup && visible ? 8 : 0)
                        height: visible ? implicitHeight : 0
                        visible: !!backend.shouldOfferPinning
                        color: Theme.accentSoft
                        radius: 10
                        border.color: Theme.strongBorder
                        implicitHeight: pinOfferLayout.implicitHeight + 18

                        RowLayout {
                            id: pinOfferLayout
                            anchors.fill: parent
                            anchors.leftMargin: 14
                            anchors.rightMargin: 14
                            anchors.topMargin: 9
                            anchors.bottomMargin: 9
                            spacing: 12

                            Label {
                                Layout.fillWidth: true
                                text: qsTr("У вас больше 15 стримеров. Включить закрепление избранных вверху списка?")
                                wrapMode: Text.Wrap
                                color: Theme.text
                                font.family: Theme.bodyFont
                                font.pixelSize: 13
                            }

                            ActionButton {
                                objectName: "enablePinningButton"
                                text: qsTr("Включить")
                                primary: true
                                compact: true
                                onClicked: backend.acceptPinOffer()
                            }

                            ActionButton {
                                objectName: "dismissPinningButton"
                                text: qsTr("Не сейчас")
                                compact: true
                                onClicked: backend.dismissPinOffer()
                            }
                        }
                    }
                }

                delegate: ChannelCard {
                    width: ListView.view.width - 8
                    property bool pooled: false
                    playPetals: hasPetals && !pooled && window.visible && window.visibility !== Window.Minimized
                        && y + height > channelList.contentY && y < channelList.contentY + channelList.height
                    animateProgress: !pooled && window.visible && window.visibility !== Window.Minimized
                    ListView.onPooled: pooled = true
                    ListView.onReused: pooled = false
                    onLogRequested: login => window.openLog(login)
                    onStopRequested: row => window.requestStop(row)
                    onOfflineRecordRequested: row => window.requestOfflineRecord(row)
                    onDisableChannelChatRequested: row => window.requestDisableChannelChat(row)
                    onRemovalRequested: row => {
                        removalDialog.login = row.login
                        removalDialog.message = qsTr("Убрать %1 из списка стримеров? Сохранённые записи останутся в папке.").arg(row.displayName || row.login)
                        removalDialog.open()
                    }
                }
            }

            Label {
                anchors.centerIn: parent
                visible: channelList.count === 0 && !window.scrollSetup
                width: parent.width - 32
                text: qsTr("Добавь стримера по имени или ссылке на Twitch.")
                wrapMode: Text.Wrap
                horizontalAlignment: Text.AlignHCenter
                color: Theme.muted
                font.family: Theme.bodyFont
                font.pixelSize: 14
            }
        }

        Rectangle {
            id: activeRecoveryPanel
            objectName: "activeRecoveryPanel"
            Layout.fillWidth: true
            visible: (backend.activeRecoveries || []).length > 0
            color: Theme.surface
            radius: 10
            border.color: Theme.strongBorder
            implicitHeight: activeRecoveryColumn.implicitHeight + (window.compactHeight ? 10 : 14)

            ColumnLayout {
                id: activeRecoveryColumn
                anchors.fill: parent
                anchors.leftMargin: 12
                anchors.rightMargin: 12
                anchors.topMargin: window.compactHeight ? 5 : 7
                anchors.bottomMargin: window.compactHeight ? 5 : 7
                spacing: 6

                Repeater {
                    model: backend.activeRecoveries || []

                    delegate: Rectangle {
                        id: recoveryRowItem
                        objectName: "activeRecoveryRow"
                        required property var modelData
                        Layout.fillWidth: true
                        implicitHeight: recoveryRowLayout.implicitHeight + (window.compactHeight ? 4 : 8)
                        radius: 7
                        color: recoveryRowMouse.containsMouse ? Theme.raised : "transparent"

                        Rectangle {
                            anchors.left: parent.left
                            anchors.verticalCenter: parent.verticalCenter
                            width: 3
                            height: Math.max(12, parent.height - 8)
                            radius: 1.5
                            color: Theme.accent
                        }

                        MouseArea {
                            id: recoveryRowMouse
                            anchors.fill: parent
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: {
                                sessionsDialog.selectedId = recoveryRowItem.modelData.session_id
                                sessionsDialog.open()
                            }
                        }

                        RowLayout {
                            id: recoveryRowLayout
                            anchors.fill: parent
                            anchors.leftMargin: 9
                            anchors.rightMargin: 4
                            spacing: 10

                            ColumnLayout {
                                Layout.fillWidth: true
                                Layout.minimumWidth: 0
                                spacing: 2

                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 7

                                    Label {
                                        text: recoveryRowItem.modelData.displayName || recoveryRowItem.modelData.displayChannel || "—"
                                        textFormat: Text.PlainText
                                        color: Theme.text
                                        font.family: Theme.bodyFont
                                        font.pixelSize: 13
                                        font.weight: Font.DemiBold
                                        elide: Text.ElideRight
                                        Layout.maximumWidth: 180
                                    }

                                    StatusPill {
                                        objectName: "activeRecoveryStagePill"
                                        label: recoveryRowItem.modelData.stageLabel || qsTr("Обработка")
                                        ink: Theme.accent
                                        fill: Theme.accentSoft
                                    }

                                    Item { Layout.fillWidth: true }
                                }

                                Label {
                                    objectName: "activeRecoveryDetailLabel"
                                    Layout.fillWidth: true
                                    visible: !window.compactHeight && text.length > 0
                                    text: recoveryRowItem.modelData.stageDetail || ""
                                    textFormat: Text.PlainText
                                    color: Theme.muted
                                    font.family: Theme.bodyFont
                                    font.pixelSize: 12
                                    elide: Text.ElideRight

                                    HoverHandler { id: activeRecoveryDetailHover }
                                    ToolTip.text: text
                                    ToolTip.visible: activeRecoveryDetailHover.hovered && truncated
                                }
                            }

                            StageProgressBar {
                                Layout.alignment: Qt.AlignVCenter | Qt.AlignRight
                                barWidth: window.compactHeader ? 72 : 112
                                barHeight: 6
                                value: typeof recoveryRowItem.modelData.progress === "number" ? recoveryRowItem.modelData.progress : -1
                                percentText: recoveryRowItem.modelData.progressText || ""
                                labelObjectName: "activeRecoveryPercentLabel"
                                animate: window.visible && window.visibility !== Window.Minimized
                            }
                        }
                    }
                }
            }
        }

        Rectangle {
            Layout.fillWidth: true
            implicitHeight: noticeLabel.implicitHeight + 16
            visible: window.noticeVisible && backend.notice.length > 0
            color: Theme.accentSoft
            radius: 8
            border.color: Theme.strongBorder

            Label {
                id: noticeLabel
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.leftMargin: 10
                anchors.rightMargin: 10
                anchors.verticalCenter: parent.verticalCenter
                text: backend.notice
                textFormat: Text.PlainText
                wrapMode: Text.Wrap
                maximumLineCount: window.compactHeight ? 2 : 4
                elide: Text.ElideRight
                color: Theme.text
                font.family: Theme.bodyFont
                font.pixelSize: 13
                HoverHandler { id: noticeHover }
                ToolTip.text: noticeLabel.truncated ? noticeLabel.text : ""
                ToolTip.visible: noticeHover.hovered && noticeLabel.truncated
            }
        }

        Label {
            Layout.fillWidth: true
            visible: window.height >= 360
            text: qsTr("Папка записи   %1").arg(backend.downloadDirectory)
            textFormat: Text.PlainText
            elide: Text.ElideMiddle
            color: Theme.subtle
            font.family: Theme.bodyFont
            font.pixelSize: 12
        }
    }

    SettingsDialog {
        id: settingsDialog
        objectName: "settingsDialog"
        onCreditsRequested: creditsDialog.open()
    }
    ToolSetupDialog {
        id: toolSetupDialog
        setup: backend.toolSetup || ({})
        onInstallationRequested: backend.beginToolSetup()
        onCancellationRequested: backend.cancelToolSetup()
        onClosed: backend.dismissToolSetup()
    }
    CreditsDialog {
        id: creditsDialog
        objectName: "creditsDialog"
        allowDedication: backend.uiLanguage === "ru"
        showDedication: backend.hasAlinaDedication
    }
    SessionsDialog { id: sessionsDialog; objectName: "sessionsDialog" }
    LogDialog { id: logDialog; objectName: "logDialog" }
    ChangelogDialog { id: changelogDialog; objectName: "changelogDialog" }

    AppDialog {
        id: recordingRouteDialog
        objectName: "recordingRouteDialog"
        title: qsTr("Маршрут записи")
        preferredWidth: 500
        onAboutToShow: routeView.contentItem.contentY = 0

        contentItem: DialogScrollArea {
            id: routeView
            objectName: "recordingRouteScrollView"
            spacing: 10

            Repeater {
                model: [
                    {
                        title: qsTr("Авто"),
                        detail: qsTr("Проверяет настроенный прокси и PAC-скрипт. Если рабочий прокси не найден, проверяет включённое автообнаружение Windows и локальные HTTP/SOCKS-порты известных клиентов. Последний вариант — маршрут Windows, включая VPN и TUN.")
                    },
                    {
                        title: qsTr("Напрямую"),
                        detail: qsTr("Ожидание и запись сразу идут по маршруту Windows. Системный VPN и TUN продолжают действовать.")
                    },
                    {
                        title: qsTr("Смайлы 7TV"),
                        detail: qsTr("Картинки 7TV подгружает TwitchDownloader при обработке чата. Он может использовать тот же прокси из Windows или окружения, независимо от выбора маршрута записи.")
                    }
                ]

                delegate: ColumnLayout {
                    required property var modelData
                    Layout.fillWidth: true
                    spacing: 3

                    Label {
                        text: modelData.title
                        color: Theme.text
                        font.family: Theme.bodyFont
                        font.pixelSize: 14
                        font.weight: Font.DemiBold
                    }

                    Label {
                        Layout.fillWidth: true
                        text: modelData.detail
                        wrapMode: Text.Wrap
                        color: Theme.muted
                        font.family: Theme.bodyFont
                        font.pixelSize: 13
                    }
                }
            }

            Label {
                Layout.fillWidth: true
                text: qsTr("Чат Twitch использует маршрут записи. Выбор применяется к новым записям и ожиданиям.")
                wrapMode: Text.Wrap
                color: Theme.muted
                font.family: Theme.bodyFont
                font.pixelSize: 13
            }

        }

        footer: RowLayout {
            Item { Layout.fillWidth: true }

            ActionButton {
                objectName: "recordingRouteDoneButton"
                Layout.rightMargin: recordingRouteDialog.padding
                Layout.topMargin: 4
                Layout.bottomMargin: recordingRouteDialog.padding
                compact: recordingRouteDialog.compact
                primary: true
                text: qsTr("Понятно")
                onClicked: recordingRouteDialog.close()
            }
        }
    }

    ConfirmationDialog {
        id: stopDialog
        property string login: ""
        onAccepted: backend.stopRecording(login)
    }

    ConfirmationDialog {
        id: removalDialog
        property string login: ""
        title: qsTr("Удалить из списка?")
        actionText: qsTr("Удалить")
        danger: true
        onAccepted: backend.removeChannel(login)
    }

    ConfirmationDialog {
        id: exitDialog
        title: qsTr("Выход из Stream & Chat Recorder")
        actionText: qsTr("Подтвердить выход")
        onAccepted: backend.confirmExit()
    }

    ConfirmationDialog {
        id: disableChatDialog
        objectName: "disableChatDialog"
        property string mode: "global"
        property string login: ""
        title: qsTr("Отключить запись чата?")
        actionText: qsTr("Отключить чат")
        danger: true
        onAccepted: {
            if (mode === "global")
                backend.setPreference("record_chat", false)
            else if (login)
                backend.setChannelChatEnabled(login, false)
        }
    }

    AppDialog {
        id: offlineRecordDialog
        objectName: "offlineRecordDialog"
        property string login: ""
        property string displayName: ""
        title: qsTr("Стример не в эфире")
        preferredWidth: 480

        contentItem: ColumnLayout {
            spacing: 16

            Label {
                Layout.fillWidth: true
                text: qsTr("Стример %1 сейчас офлайн. Включить режим ожидания начала эфира или попробовать записать сейчас?").arg(offlineRecordDialog.displayName || offlineRecordDialog.login)
                textFormat: Text.PlainText
                wrapMode: Text.Wrap
                color: Theme.muted
                font.family: Theme.bodyFont
                font.pixelSize: 14
            }

            RowLayout {
                Layout.alignment: Qt.AlignRight
                spacing: 8

                ActionButton {
                    id: offlineCancelButton
                    compact: offlineRecordDialog.compact
                    text: qsTr("Отмена")
                    onClicked: offlineRecordDialog.close()
                }

                ActionButton {
                    objectName: "forceRecordButton"
                    compact: offlineRecordDialog.compact
                    text: qsTr("Всё равно записать")
                    hint: qsTr("Попробовать записать без ожидания")
                    onClicked: {
                        const target = offlineRecordDialog.login
                        offlineRecordDialog.close()
                        backend.startRecording(target, false)
                    }
                }

                ActionButton {
                    objectName: "waitForStreamButton"
                    compact: offlineRecordDialog.compact
                    primary: true
                    text: qsTr("Ждать эфир")
                    hint: qsTr("Автоматически начать запись, как только стример запустит трансляцию")
                    onClicked: {
                        const target = offlineRecordDialog.login
                        offlineRecordDialog.close()
                        backend.startRecording(target, true)
                    }
                }
            }
        }

        onOpened: offlineCancelButton.forceActiveFocus()
    }
}

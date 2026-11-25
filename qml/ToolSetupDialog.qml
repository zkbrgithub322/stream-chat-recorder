import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

AppDialog {
    id: dialog
    objectName: "toolSetupDialog"

    property var setup: ({})
    signal installationRequested()
    signal cancellationRequested()

    readonly property string stateName: setup.state || "checking"
    readonly property bool cancelling: setup.cancelling === true
    readonly property bool busy: stateName === "working" || cancelling
    readonly property bool canInstall: ["missing", "error", "cancelled"].indexOf(stateName) !== -1
    readonly property real progressTotal: Math.max(0, setup.total || 0)
    readonly property real progressReceived: Math.min(progressTotal, Math.max(0, setup.received || 0))
    readonly property bool hasProgress: busy && progressTotal > 0
        && (setup.phase === "downloading" || setup.phase === "installing")
    readonly property real progressFraction: hasProgress ? progressReceived / progressTotal : 0

    title: qsTr("Инструменты для записи")
    preferredWidth: 560
    closePolicy: busy ? Popup.NoAutoClose : Popup.CloseOnEscape
    onAboutToShow: setupView.contentItem.contentY = 0
    onOpened: laterButton.forceActiveFocus()

    function toolName(name) {
        switch (name.toLowerCase()) {
        case "ffmpeg": return "FFmpeg"
        case "ffprobe": return "FFprobe"
        case "twitchdownloadercli": return "TwitchDownloaderCLI"
        default: return name
        }
    }

    function toolDescription(name) {
        switch (name.toLowerCase()) {
        case "yt-dlp": return qsTr("Находит эфир Twitch и запускает захват.")
        case "ffmpeg": return qsTr("Записывает и обрабатывает видео, накладывает чат.")
        case "ffprobe": return qsTr("Определяет формат и длительность записи.")
        case "twitchdownloadercli": return qsTr("Преобразует сохранённый чат в слой для видео.")
        default: return ""
        }
    }

    function statusLabel(state) {
        switch (state) {
        case "ready": return qsTr("Готово")
        case "missing": return qsTr("Требуется")
        case "working": return qsTr("Установка")
        case "error": return qsTr("Ошибка")
        default: return qsTr("Проверка")
        }
    }

    function introText() {
        switch (stateName) {
        case "missing": return qsTr("Установить недостающие инструменты для записи и обработки чата?")
        case "ready": return qsTr("Инструменты готовы. Можно начинать запись.")
        case "error": return qsTr("Не удалось завершить установку. Можно повторить попытку.")
        case "cancelled": return qsTr("Установка отменена. Уже готовые инструменты сохранены.")
        case "unavailable": return qsTr("Автоматическая установка доступна в сборке для Windows.")
        case "working": return qsTr("Подготовка инструментов для записи и обработки чата.")
        default: return qsTr("Проверяем, какие инструменты уже доступны.")
        }
    }

    function phaseText() {
        if (cancelling)
            return qsTr("Отмена установки…")
        switch (setup.phase) {
        case "waiting": return qsTr("Ожидание")
        case "downloading": return qsTr("Загрузка")
        case "verifying": return qsTr("Проверка файла")
        case "installing": return qsTr("Установка")
        case "ready": return qsTr("Готово")
        default: return qsTr("Подготовка")
        }
    }

    contentItem: DialogScrollArea {
        id: setupView
        spacing: dialog.compact ? 8 : 11

        Label {
            Layout.fillWidth: true
            text: dialog.introText()
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
            color: Theme.text
            font.family: Theme.bodyFont
            font.pixelSize: 14
            font.weight: Font.DemiBold
        }

        Label {
            Layout.fillWidth: true
            visible: dialog.stateName === "missing"
            text: qsTr("Программа скачает их с GitHub и сохранит в вашем профиле Windows.")
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
            color: Theme.muted
            font.family: Theme.bodyFont
            font.pixelSize: 13
        }

        Label {
            objectName: "toolSetupError"
            Layout.fillWidth: true
            visible: dialog.stateName === "error" && text.length > 0
            text: dialog.setup.error || ""
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
            color: Theme.warning
            font.family: Theme.bodyFont
            font.pixelSize: 13
        }

        Repeater {
            model: dialog.setup.tools || []

            delegate: Rectangle {
                id: toolRow
                required property var modelData

                Layout.fillWidth: true
                implicitHeight: toolLayout.implicitHeight + 16
                color: modelData.state === "working" ? Theme.accentSoft : Theme.surface
                border.color: modelData.state === "working" ? Theme.accentFill : Theme.border
                radius: 8

                RowLayout {
                    id: toolLayout
                    anchors.fill: parent
                    anchors.margins: 8
                    spacing: 9

                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 2

                        Label {
                            Layout.fillWidth: true
                            text: dialog.toolName(toolRow.modelData.name)
                            textFormat: Text.PlainText
                            wrapMode: Text.Wrap
                            color: Theme.text
                            font.family: Theme.bodyFont
                            font.pixelSize: 13
                            font.weight: Font.DemiBold
                        }

                        Label {
                            Layout.fillWidth: true
                            text: dialog.toolDescription(toolRow.modelData.name)
                            textFormat: Text.PlainText
                            wrapMode: Text.Wrap
                            color: Theme.muted
                            font.family: Theme.bodyFont
                            font.pixelSize: 12
                        }
                    }

                    StatusPill {
                        Layout.alignment: Qt.AlignTop
                        label: dialog.statusLabel(toolRow.modelData.state)
                        ink: toolRow.modelData.state === "ready" ? Theme.success
                           : toolRow.modelData.state === "error" ? Theme.warning : Theme.muted
                        fill: toolRow.modelData.state === "ready" ? Theme.successSoft
                            : toolRow.modelData.state === "error" ? Theme.warningSoft : Theme.raised
                    }
                }
            }
        }
    }

    footer: ColumnLayout {
        spacing: 6

        ColumnLayout {
            Layout.fillWidth: true
            Layout.leftMargin: dialog.padding
            Layout.rightMargin: dialog.padding
            visible: dialog.busy
            spacing: 5

            RowLayout {
                Layout.fillWidth: true
                spacing: 7

                BusyIndicator {
                    visible: !dialog.hasProgress
                    running: visible && dialog.visible
                    Layout.preferredWidth: 22
                    Layout.preferredHeight: 22
                }

                Label {
                    objectName: "toolSetupPhase"
                    Layout.fillWidth: true
                    text: dialog.setup.current && !dialog.cancelling
                          ? qsTr("%1 · %2").arg(dialog.toolName(dialog.setup.current)).arg(dialog.phaseText())
                          : dialog.phaseText()
                    textFormat: Text.PlainText
                    wrapMode: Text.Wrap
                    color: Theme.text
                    font.family: Theme.bodyFont
                    font.pixelSize: 13
                    font.weight: Font.DemiBold
                }

                Label {
                    visible: dialog.hasProgress
                    text: qsTr("%1%").arg(Math.floor(dialog.progressFraction * 100))
                    color: Theme.accent
                    font.family: Theme.bodyFont
                    font.pixelSize: 12
                }
            }

            ProgressBar {
                id: progress
                objectName: "toolSetupProgressBar"
                Layout.fillWidth: true
                visible: dialog.hasProgress
                implicitHeight: 7
                value: dialog.progressFraction
                Accessible.name: qsTr("Прогресс установки")

                background: Rectangle {
                    radius: 3
                    color: Theme.surface
                }

                contentItem: Item {
                    Rectangle {
                        width: parent.width * progress.visualPosition
                        height: parent.height
                        radius: 3
                        color: Theme.accent
                    }
                }
            }

            Label {
                visible: dialog.hasProgress && dialog.setup.phase === "downloading"
                text: qsTr("%1 из %2 МБ").arg(Number(dialog.progressReceived / 1000000).toLocaleString(Qt.locale(), "f", 1))
                                      .arg(Number(dialog.progressTotal / 1000000).toLocaleString(Qt.locale(), "f", 1))
                color: Theme.muted
                font.family: Theme.bodyFont
                font.pixelSize: 12
            }
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: 8
            Item { Layout.fillWidth: true }

            ActionButton {
                id: laterButton
                objectName: "toolSetupLaterButton"
                Layout.rightMargin: dialog.canInstall ? 0 : dialog.padding
                Layout.topMargin: 3
                Layout.bottomMargin: dialog.padding
                compact: dialog.compact
                primary: dialog.stateName === "ready"
                enabled: !dialog.cancelling
                text: dialog.busy ? qsTr("Отменить") : dialog.canInstall ? qsTr("Позже") : qsTr("Готово")
                onClicked: {
                    if (dialog.busy)
                        dialog.cancellationRequested()
                    else
                        dialog.close()
                }
            }

            ActionButton {
                objectName: "toolSetupInstallButton"
                Layout.rightMargin: dialog.padding
                Layout.topMargin: 3
                Layout.bottomMargin: dialog.padding
                compact: dialog.compact
                primary: true
                visible: dialog.canInstall
                enabled: dialog.canInstall
                text: dialog.stateName === "missing" ? qsTr("Установить") : qsTr("Повторить")
                onClicked: dialog.installationRequested()
            }
        }
    }
}

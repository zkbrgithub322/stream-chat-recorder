import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

AppDialog {
    id: dialog

    signal creditsRequested()

    title: qsTr("Настройки")
    preferredWidth: 540
    onAboutToShow: settingsView.contentItem.contentY = 0
    onClosed: priorityStatus.text = ""

    header: RowLayout {
        spacing: 8

        Label {
            Layout.fillWidth: true
            Layout.leftMargin: 19
            Layout.topMargin: 13
            text: dialog.title
            color: Theme.text
            font.family: Theme.bodyFont
            font.pixelSize: 19
            font.weight: Font.DemiBold
        }

        ActionButton {
            objectName: "creditsButton"
            Layout.rightMargin: 19
            Layout.topMargin: 13
            compact: true
            text: qsTr("Благодарности")
            onClicked: dialog.creditsRequested()
        }
    }

    Connections {
        target: backend
        function onPriorityFeedback(message, failed) {
            priorityStatus.text = message
            priorityStatus.color = failed ? Theme.warning : Theme.muted
        }
    }

    contentItem: DialogScrollArea {
        id: settingsView
        objectName: "settingsScrollView"
        spacing: 12

        Label {
            text: qsTr("Папка записи")
            font.family: Theme.bodyFont
            font.pixelSize: 14
            font.weight: Font.DemiBold
            color: Theme.text
        }

        RowLayout {
            spacing: 8

            InputField {
                Layout.fillWidth: true
                readOnly: true
                text: backend.downloadDirectory
                Accessible.name: qsTr("Текущая папка записи")
            }

            ActionButton {
                text: qsTr("Сменить…")
                onClicked: backend.chooseGlobalDirectory()
            }
        }

        ActionButton {
            objectName: "settingsToolSetupButton"
            visible: !!backend.toolSetup && backend.toolSetup.state !== "unavailable"
            compact: dialog.compact
            text: qsTr("Инструменты для записи")
            onClicked: backend.openToolSetup()
        }

        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.border }

        Label {
            text: qsTr("Рендер и сведение чата")
            font.family: Theme.bodyFont
            font.pixelSize: 14
            font.weight: Font.DemiBold
            color: Theme.text
        }

        GridLayout {
            id: priorityControls
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            columns: priorityCaption.implicitWidth + priorityCombo.implicitWidth + applyPriority.implicitWidth
                     + 2 * columnSpacing <= settingsView.availableWidth ? 3 : 2
            columnSpacing: 8
            rowSpacing: 6

            ColumnLayout {
                id: priorityCaption
                Layout.fillWidth: true
                Layout.columnSpan: priorityControls.columns === 2 ? 2 : 1
                spacing: 2

                RowLayout {
                    spacing: 6

                    Label {
                        text: qsTr("Приоритет CPU")
                        font.family: Theme.bodyFont
                        font.pixelSize: 14
                        color: Theme.text
                    }

                    Rectangle {
                        implicitWidth: 16
                        implicitHeight: 16
                        radius: 8
                        color: priorityHelpArea.containsMouse ? Theme.accentFill : Theme.raised
                        border.color: priorityHelpArea.containsMouse ? Theme.accent : Theme.border
                        border.width: 1

                        Text {
                            anchors.centerIn: parent
                            text: "?"
                            font.family: Theme.bodyFont
                            font.pixelSize: 11
                            font.weight: Font.Bold
                            color: priorityHelpArea.containsMouse ? "#ffffff" : Theme.accent
                        }

                        MouseArea {
                            id: priorityHelpArea
                            anchors.fill: parent
                            hoverEnabled: true
                            ToolTip.text: qsTr("Приоритет процесса CPU в Windows при рендере чата (TwitchDownloader) и сведении видео (FFmpeg):\n\n• Низкий — при конкуренции за процессорное время даёт преимущество задачам с обычным приоритетом;\n• Обычный — стандартный приоритет Windows (рекомендуется);\n• Высокий / Очень высокий — при конкуренции за процессорное время даёт преимущество обработке. Прирост скорости зависит от нагрузки.")
                            ToolTip.visible: containsMouse
                            ToolTip.delay: 200
                        }
                    }
                }

                Label {
                    text: qsTr("Если свой приоритет не задан")
                    font.family: Theme.bodyFont
                    font.pixelSize: 12
                    color: Theme.muted
                }
            }

            ComboBox {
                id: priorityCombo
                objectName: "defaultPriorityCombo"
                Layout.fillWidth: priorityControls.columns === 2
                implicitHeight: 36
                implicitWidth: 150
                font.family: Theme.bodyFont
                font.pixelSize: 13
                model: [
                    { value: "Low", label: qsTr("Низкий") },
                    { value: "Normal", label: qsTr("Обычный") },
                    { value: "High", label: qsTr("Высокий") },
                    { value: "Extra High", label: qsTr("Очень высокий") }
                ]
                textRole: "label"
                valueRole: "value"
                currentIndex: {
                    const cur = backend.settings.default_priority || "Normal"
                    for (let i = 0; i < model.length; ++i) {
                        if (model[i].value === cur) return i
                    }
                    return 1
                }
                onActivated: function(index) {
                    backend.setDefaultPriority(model[index].value)
                }

                background: Rectangle {
                    implicitHeight: 36
                    color: priorityCombo.pressed ? Theme.hover : priorityCombo.hovered ? Theme.hover : Theme.raised
                    border.color: priorityCombo.visualFocus ? Theme.accent : Theme.border
                    border.width: priorityCombo.visualFocus ? 2 : 1
                    radius: 8
                }

                contentItem: Text {
                    leftPadding: 12
                    rightPadding: priorityCombo.indicator.width + 12
                    text: priorityCombo.displayText
                    font: priorityCombo.font
                    color: Theme.text
                    verticalAlignment: Text.AlignVCenter
                    elide: Text.ElideRight
                }

                indicator: Canvas {
                    id: arrowCanvas
                    x: priorityCombo.width - width - 12
                    y: (priorityCombo.height - height) / 2
                    width: 10
                    height: 6
                    contextType: "2d"

                    Connections {
                        target: priorityCombo
                        function onHoveredChanged() { arrowCanvas.requestPaint() }
                        function onVisualFocusChanged() { arrowCanvas.requestPaint() }
                    }

                    onPaint: {
                        const painter = getContext("2d")
                        if (!painter)
                            return
                        painter.reset()
                        painter.moveTo(0, 0)
                        painter.lineTo(width, 0)
                        painter.lineTo(width / 2, height)
                        painter.closePath()
                        painter.fillStyle = priorityCombo.hovered || priorityCombo.visualFocus ? Theme.accent : Theme.muted
                        painter.fill()
                    }
                }

                popup: Popup {
                    y: priorityCombo.height + 4
                    width: priorityCombo.width
                    implicitHeight: contentItem.implicitHeight + 12
                    height: Math.min(implicitHeight, dialog.height - 12)
                    padding: 6
                    margins: 6

                    contentItem: ListView {
                        clip: true
                        implicitHeight: contentHeight
                        model: priorityCombo.popup.visible ? priorityCombo.delegateModel : null
                        currentIndex: priorityCombo.highlightedIndex
                        ScrollIndicator.vertical: ScrollIndicator { }
                    }

                    background: Rectangle {
                        color: Theme.surface
                        border.color: Theme.strongBorder
                        border.width: 1
                        radius: 8
                    }
                }

                delegate: ItemDelegate {
                    width: priorityCombo.width - 12
                    implicitHeight: 32
                    highlighted: priorityCombo.highlightedIndex === index
                    hoverEnabled: true

                    contentItem: Text {
                        text: modelData.label
                        font: priorityCombo.font
                        color: highlighted ? Theme.accent : Theme.text
                        verticalAlignment: Text.AlignVCenter
                        elide: Text.ElideRight
                    }

                    background: Rectangle {
                        radius: 6
                        color: highlighted ? Theme.hover : "transparent"
                    }
                }
            }

            ActionButton {
                id: applyPriority
                objectName: "applyPriorityButton"
                text: qsTr("Применить ко всем")
                hint: qsTr("Установить выбранный приоритет во всех профилях стримеров")
                onClicked: backend.applyPriorityToAllStreamers()
            }
        }

        Label {
            id: priorityStatus
            objectName: "priorityStatus"
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            visible: text.length > 0
            wrapMode: Text.WordWrap
            textFormat: Text.PlainText
            font.family: Theme.bodyFont
            font.pixelSize: 12
        }

        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.border }

        Label {
            text: qsTr("Файлы после записи")
            font.family: Theme.bodyFont
            font.pixelSize: 14
            font.weight: Font.DemiBold
            color: Theme.text
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: 10

            ColumnLayout {
                Layout.fillWidth: true
                spacing: 2

                Label {
                    Layout.fillWidth: true
                    text: qsTr("Удалять исходное видео без чата")
                    textFormat: Text.PlainText
                    wrapMode: Text.Wrap
                    font.family: Theme.bodyFont
                    font.pixelSize: 14
                    color: Theme.text
                    Accessible.ignored: true
                }

                Label {
                    Layout.fillWidth: true
                    text: qsTr("Только после успешного создания и проверки видео с чатом")
                    textFormat: Text.PlainText
                    wrapMode: Text.Wrap
                    font.family: Theme.bodyFont
                    font.pixelSize: 12
                    color: Theme.muted
                    Accessible.ignored: true
                }
            }

            PreferenceSwitch {
                objectName: "delete_source_after_chatSwitch"
                checked: !!backend.settings.delete_source_after_chat
                Accessible.name: qsTr("Удалять исходное видео без чата")
                onToggled: backend.setPreference("delete_source_after_chat", checked)
            }
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: 10

            ColumnLayout {
                Layout.fillWidth: true
                spacing: 2

                Label {
                    Layout.fillWidth: true
                    text: qsTr("Удалять логи и временные файлы в папке записи")
                    textFormat: Text.PlainText
                    wrapMode: Text.Wrap
                    font.family: Theme.bodyFont
                    font.pixelSize: 14
                    color: Theme.text
                    Accessible.ignored: true
                }

                Label {
                    Layout.fillWidth: true
                    text: qsTr("Оставляет в папке только видео; архив чатов в профиле сохраняется")
                    textFormat: Text.PlainText
                    wrapMode: Text.Wrap
                    font.family: Theme.bodyFont
                    font.pixelSize: 12
                    color: Theme.muted
                    Accessible.ignored: true
                }
            }

            PreferenceSwitch {
                objectName: "cleanup_recording_artifactsSwitch"
                checked: !!backend.settings.cleanup_recording_artifacts
                Accessible.name: qsTr("Удалять логи и временные файлы в папке записи")
                onToggled: backend.setPreference("cleanup_recording_artifacts", checked)
            }
        }

        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.border }

        Label {
            text: qsTr("Список стримеров")
            font.family: Theme.bodyFont
            font.pixelSize: 14
            font.weight: Font.DemiBold
            color: Theme.text
        }

        RowLayout {
            Layout.fillWidth: true

            Label {
                Layout.fillWidth: true
                text: qsTr("Закрепление стримеров вверху списка")
                textFormat: Text.PlainText
                wrapMode: Text.Wrap
                font.family: Theme.bodyFont
                font.pixelSize: 14
                color: Theme.text
                Accessible.ignored: true
            }

            PreferenceSwitch {
                objectName: "pinStreamersSwitch"
                checked: !!backend.settings.pin_streamers
                Accessible.name: qsTr("Закрепление стримеров вверху списка")
                onToggled: backend.setPreference("pin_streamers", checked)
            }
        }

        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.border }

        Label {
            text: qsTr("Уведомления и запуск")
            font.family: Theme.bodyFont
            font.pixelSize: 14
            font.weight: Font.DemiBold
            color: Theme.text
        }

        Repeater {
            model: [
                { key: "live_notifications", label: qsTr("Уведомлять о начале эфира") },
                { key: "process_notifications", label: qsTr("Уведомлять о статусах записи и обработки") },
                { key: "live_sound", label: qsTr("Звук уведомлений") },
                { key: "hide_to_tray", label: qsTr("Сворачивать в трей") },
                { key: "autostart", label: qsTr("Запускать при входе в Windows") }
            ]

            delegate: RowLayout {
                required property var modelData
                Layout.fillWidth: true

                Label {
                    Layout.fillWidth: true
                    text: parent.modelData.label
                    textFormat: Text.PlainText
                    wrapMode: Text.Wrap
                    font.family: Theme.bodyFont
                    font.pixelSize: 14
                    color: Theme.text
                    Accessible.ignored: true
                }

                PreferenceSwitch {
                    objectName: parent.modelData.key + "Switch"
                    checked: !!backend.settings[parent.modelData.key]
                    enabled: parent.modelData.key !== "autostart" || backend.settings.autostart_available !== false
                    Accessible.name: parent.modelData.label
                    onToggled: backend.setPreference(parent.modelData.key, checked)
                }
            }
        }
    }

    footer: RowLayout {
        spacing: 8

        ActionButton {
            objectName: "testNotificationButton"
            compact: dialog.compact
            Layout.leftMargin: 18
            Layout.topMargin: 3
            Layout.bottomMargin: 18
            text: qsTr("Тест уведомления")
            enabled: !!backend.settings.live_notifications || !!backend.settings.process_notifications || !!backend.settings.live_sound
            onClicked: backend.testNotification()
        }

        Item { Layout.fillWidth: true }

        ActionButton {
            objectName: "settingsDoneButton"
            compact: dialog.compact
            Layout.rightMargin: 18
            Layout.topMargin: 3
            Layout.bottomMargin: 18
            text: qsTr("Готово")
            primary: true
            onClicked: dialog.close()
        }
    }
}

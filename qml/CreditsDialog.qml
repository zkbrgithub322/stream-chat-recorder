import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

AppDialog {
    id: dialog

    required property bool allowDedication
    required property bool showDedication
    property bool showingSupport: false
    readonly property bool hasDonatePay: SupportDetails.donatePayUrl.startsWith("https://")
    readonly property bool hasDonationAlerts: SupportDetails.donationAlertsUrl.startsWith("https://")

    title: showingSupport ? qsTr("Поддержать проект") : qsTr("Благодарности")
    preferredWidth: 500
    onAboutToShow: {
        showingSupport = false
        creditsView.contentItem.contentY = 0
    }
    onOpened: closeButton.forceActiveFocus()

    contentItem: DialogScrollArea {
        id: creditsView
        objectName: "creditsScrollView"
        spacing: 10

        Repeater {
            model: dialog.showingSupport ? [] : [
                {name: "Shishkebaboo", detail: qsTr("За оригинальный VodRecovery."),
                 url: "https://github.com/ArdianaLeek/VodRecovery"},
                {name: "MacielG1", detail: qsTr("За развитие версии, на которой вырос этот проект."),
                 url: "https://github.com/MacielG1/VodRecovery"},
                {name: "Codex", detail: qsTr("За работу над интерфейсом, исправления и тесты.")},
                {name: "Gemini", detail: qsTr("За идеи, доработки и помощь с выпусками.")}
            ]

            Rectangle {
                required property var modelData

                Layout.fillWidth: true
                implicitHeight: credit.implicitHeight + 18
                radius: 10
                color: Theme.surface
                border.color: Theme.border

                RowLayout {
                    id: credit
                    anchors.fill: parent
                    anchors.margins: 9
                    anchors.leftMargin: 13
                    spacing: 12

                    ColumnLayout {
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        spacing: 2

                        Label {
                            text: modelData.name
                            color: Theme.text
                            font.family: Theme.bodyFont
                            font.pixelSize: 14
                            font.weight: Font.DemiBold
                        }

                        Label {
                            Layout.fillWidth: true
                            Layout.minimumWidth: 0
                            text: modelData.detail
                            color: Theme.muted
                            font.family: Theme.bodyFont
                            font.pixelSize: 13
                            wrapMode: Text.WordWrap
                        }
                    }

                    ActionButton {
                        visible: !!modelData.url
                        compact: true
                        text: "GitHub"
                        spokenName: qsTr("Репозиторий %1 на GitHub").arg(modelData.name)
                        onClicked: Qt.openUrlExternally(modelData.url)
                    }
                }
            }
        }

        Loader {
            Layout.fillWidth: true
            active: dialog.allowDedication && !dialog.showingSupport
            visible: active
            sourceComponent: dedicationContent
        }

        ColumnLayout {
            Layout.fillWidth: true
            visible: dialog.showingSupport
            spacing: 10

            ActionButton {
                Layout.fillWidth: true
                compact: true
                visible: dialog.hasDonatePay
                text: "DonatePay"
                onClicked: Qt.openUrlExternally(SupportDetails.donatePayUrl)
            }

            ActionButton {
                Layout.fillWidth: true
                compact: true
                visible: dialog.hasDonationAlerts
                text: "DonationAlerts"
                onClicked: Qt.openUrlExternally(SupportDetails.donationAlertsUrl)
            }

            Repeater {
                model: dialog.showingSupport ? SupportDetails.wallets : []

                ColumnLayout {
                    required property var modelData
                    Layout.fillWidth: true
                    spacing: 4

                    Label {
                        Layout.fillWidth: true
                        text: modelData.network
                        textFormat: Text.PlainText
                        color: Theme.text
                        wrapMode: Text.WordWrap
                    }

                    Label {
                        Layout.fillWidth: true
                        text: modelData.address
                        textFormat: Text.PlainText
                        color: Theme.muted
                        wrapMode: Text.WrapAnywhere
                    }

                    ActionButton {
                        compact: true
                        text: qsTr("Скопировать адрес")
                        onClicked: {
                            if (backend.copyToClipboard(modelData.address))
                                text = qsTr("Скопировано")
                        }
                    }
                }
            }

            Label {
                Layout.fillWidth: true
                visible: !dialog.hasDonatePay && !dialog.hasDonationAlerts && !SupportDetails.wallets.length
                text: qsTr("Публичные реквизиты для поддержки пока не добавлены.")
                textFormat: Text.PlainText
                color: Theme.muted
                wrapMode: Text.WordWrap
            }
        }
    }

    Component {
        id: dedicationContent

        RowLayout {
            Layout.fillWidth: true
            spacing: 8

            Control {
                id: petal
                objectName: "dedicationPetal"
                implicitWidth: 30
                implicitHeight: 32
                activeFocusOnTab: true
                Accessible.role: Accessible.StaticText
                Accessible.name: qsTr("Особая благодарность")

                HoverHandler { id: petalHover }

                background: Rectangle {
                    radius: 8
                    color: petalHover.hovered || petal.activeFocus ? "#3d2b3b" : "transparent"
                }

                Rectangle {
                    anchors.centerIn: parent
                    width: 8
                    height: 12
                    radius: 4
                    rotation: 35
                    color: petalHover.hovered || petal.activeFocus || dialog.showDedication ? "#e29aaa" : "#8e6880"
                }
            }

            Item {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                implicitHeight: dedication.implicitHeight

                Label {
                    id: dedication
                    objectName: "alinaDedication"
                    anchors.fill: parent
                    visible: dialog.showDedication || petalHover.hovered || petal.activeFocus
                    text: "alinadef · Спасибо за эфиры, которые хочется сохранить."
                    textFormat: Text.PlainText
                    color: "#f2b3cd"
                    font.family: Theme.bodyFont
                    font.pixelSize: 13
                    wrapMode: Text.WordWrap
                }
            }
        }

    }

    footer: RowLayout {
        ActionButton {
            objectName: "supportProjectButton"
            Layout.leftMargin: dialog.padding
            Layout.topMargin: 4
            Layout.bottomMargin: dialog.padding
            compact: true
            text: dialog.showingSupport ? qsTr("К благодарностям") : qsTr("Поддержать проект")
            onClicked: {
                dialog.showingSupport = !dialog.showingSupport
                creditsView.contentItem.contentY = 0
            }
        }

        Item { Layout.fillWidth: true }

        ActionButton {
            id: closeButton
            objectName: "creditsDoneButton"
            Layout.rightMargin: dialog.padding
            Layout.topMargin: 4
            Layout.bottomMargin: dialog.padding
            compact: true
            primary: true
            text: qsTr("Закрыть")
            onClicked: dialog.close()
        }
    }
}

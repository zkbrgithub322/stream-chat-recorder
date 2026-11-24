import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

AppDialog {
    id: dialog
    objectName: "sessionCleanupDialog"

    property var plan: ({})
    property string selectionLabel: ""
    property bool submitted: false
    signal confirmed(string token)
    signal dismissed(string token)

    title: plan.includeFiles ? qsTr("Удаление с файлами") : qsTr("Очистка списка сессий")
    preferredWidth: 620

    onAboutToShow: contentView.contentItem.contentY = 0
    onOpened: cancelButton.forceActiveFocus()

    onClosed: {
        const token = plan.token
        if (token && !submitted)
            dismissed(token)
        plan = ({})
        submitted = false
    }

    contentItem: DialogScrollArea {
        id: contentView

        Label {
            Layout.fillWidth: true
            text: dialog.plan.all ? qsTr("Вся история, включая сессии вне результатов поиска.")
                                  : dialog.selectionLabel
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
            color: Theme.text
            font.family: Theme.bodyFont
            font.pixelSize: 14
            font.weight: Font.DemiBold
        }

        Label {
            Layout.fillWidth: true
            visible: dialog.plan.count > 0
            text: dialog.plan.includeFiles
                  ? qsTr("Из списка будет убрано сессий — %1. В корзину Windows будет перемещено файлов — %2.")
                      .arg(dialog.plan.count || 0).arg(dialog.plan.fileCount || 0)
                  : qsTr("Из списка будет убрано сессий — %1. Их журналы отправятся в корзину Windows. Видео и файлы чата останутся на месте.")
                      .arg(dialog.plan.count || 0)
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
            color: Theme.muted
            font.family: Theme.bodyFont
            font.pixelSize: 13
        }

        Label {
            Layout.fillWidth: true
            visible: dialog.plan.includeFiles === true
            text: qsTr("Постоянный архив исходных сообщений сохраняется. Рабочий файл исходных сообщений попадёт в корзину, только если в архиве есть его полная копия.")
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
            color: Theme.muted
            font.family: Theme.bodyFont
            font.pixelSize: 13
        }

        Label {
            Layout.fillWidth: true
            visible: !!dialog.plan.skipped
            text: qsTr("Будет пропущено сессий — %1.")
                .arg(dialog.plan.skipped || 0)
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
            color: Theme.warning
            font.family: Theme.bodyFont
            font.pixelSize: 13
        }

        Label {
            Layout.fillWidth: true
            visible: !!dialog.plan.token && !dialog.plan.count
            text: qsTr("Нет сессий, доступных для очистки.")
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
            color: Theme.warning
            font.family: Theme.bodyFont
            font.pixelSize: 13
        }

        Label {
            Layout.fillWidth: true
            visible: (dialog.plan.skippedDetails || []).length > 0
            text: (dialog.plan.skippedDetails || []).join("\n\n")
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
            color: Theme.muted
            font.family: Theme.bodyFont
            font.pixelSize: 12
        }

        TextEdit {
            objectName: "sessionCleanupFiles"
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            visible: dialog.plan.includeFiles === true && (dialog.plan.files || []).length > 0
            text: (dialog.plan.files || []).join("\n\n")
            textFormat: TextEdit.PlainText
            readOnly: true
            selectByMouse: true
            wrapMode: TextEdit.WrapAnywhere
            color: Theme.muted
            selectionColor: Theme.accentFill
            selectedTextColor: Theme.text
            font.family: Theme.monoFont
            font.pixelSize: 12
            Accessible.name: qsTr("Файлы для перемещения в корзину")
        }
    }

    footer: RowLayout {
        spacing: 8
        Item { Layout.fillWidth: true }

        ActionButton {
            id: cancelButton
            objectName: "sessionCleanupCancelButton"
            Layout.bottomMargin: dialog.padding
            Layout.topMargin: 3
            compact: dialog.compact
            text: qsTr("Отмена")
            onClicked: dialog.close()
        }

        ActionButton {
            objectName: "sessionCleanupConfirmButton"
            Layout.rightMargin: dialog.padding
            Layout.bottomMargin: dialog.padding
            Layout.topMargin: 3
            compact: dialog.compact
            destructive: dialog.plan.includeFiles === true
            text: dialog.plan.includeFiles ? qsTr("Переместить в корзину") : qsTr("Убрать из списка")
            enabled: !!dialog.plan.token && dialog.plan.count > 0 && !dialog.submitted
            onClicked: {
                dialog.submitted = true
                dialog.confirmed(dialog.plan.token)
                dialog.close()
            }
        }
    }
}

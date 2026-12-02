import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

AppDialog {
    id: dialog

    property string message: ""
    property string actionText: qsTr("Подтвердить")
    property bool danger: false

    contentItem: ColumnLayout {
        spacing: 18

        Label {
            Layout.fillWidth: true
            text: dialog.message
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
                id: cancel
                objectName: "confirmationCancelButton"
                text: qsTr("Отмена")
                onClicked: dialog.reject()
            }

            ActionButton {
                objectName: "confirmationAcceptButton"
                primary: !dialog.danger
                destructive: dialog.danger
                text: dialog.actionText
                onClicked: dialog.accept()
            }
        }
    }

    onOpened: cancel.forceActiveFocus()
}

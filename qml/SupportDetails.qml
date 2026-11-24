pragma Singleton

import QtQuick

QtObject {
    readonly property string donatePayUrl: ""
    readonly property string donationAlertsUrl: ""
    // Each wallet has a public network label and address.
    readonly property var wallets: []
}

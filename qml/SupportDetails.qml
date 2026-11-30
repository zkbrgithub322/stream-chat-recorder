pragma Singleton

import QtQuick

QtObject {
    readonly property string donatePayUrl: "https://www.donatepay.ru/don/1546110"
    readonly property string donationAlertsUrl: "https://dalink.to/zkbrgithub322"
    // Each wallet has a public network label and address.
    readonly property var wallets: [
        { network: "Bitcoin (BTC)", address: "bc1qak76e3002gefergddus7ldd44jl4nm50q8anp2" },
        { network: "Ethereum (ETH / ERC-20)", address: "0xEb6B64ecA23f1dA3D66D513ADC13116cAb428Fa8" },
        { network: "Tron (TRX / TRC-20)", address: "TCy6UC24iZYHvKtABffmDwsU5NWLg1ucys" }
    ]
}

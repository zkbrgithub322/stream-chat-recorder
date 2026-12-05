pragma Singleton
import QtQuick

QtObject {
    readonly property color background: "#141318"
    readonly property color header: "#1b1921"
    readonly property color surface: "#211e28"
    readonly property color raised: "#2a2533"
    readonly property color hover: "#332b40"
    readonly property color border: "#383140"
    readonly property color strongBorder: "#554667"
    readonly property color text: "#f5f1fa"
    readonly property color muted: "#bbb0c7"
    readonly property color subtle: "#a99db7"
    readonly property color accent: "#a674ff"
    readonly property color accentFill: "#6f3fc8"
    readonly property color accentHover: "#824cde"
    readonly property color accentSoft: "#392850"
    readonly property color live: "#ff929f"
    readonly property color liveSoft: "#40242f"
    readonly property color warning: "#fbbf77"
    readonly property color warningSoft: "#3c2e28"
    readonly property color success: "#88d9b5"
    readonly property color successSoft: "#243831"
    readonly property color mono: "#9acfed"
    readonly property string bodyFont: "Segoe UI"
    readonly property string monoFont: "Consolas"
    readonly property int quickMotion: 130

    function stageTone(stage, liveNow) {
        if (["network_error", "error", "incomplete"].indexOf(stage) !== -1 ||
                stage === "recording" || liveNow)
            return live
        if (["waiting", "reconnecting", "checking", "retrying", "stalled"].indexOf(stage) !== -1)
            return warning
        if (["done", "ended"].indexOf(stage) !== -1)
            return success
        if (["preparing", "rendering", "compositing", "finalizing", "stopping"].indexOf(stage) !== -1)
            return accent
        return muted
    }

    function stageFill(stage, liveNow) {
        const tone = stageTone(stage, liveNow)
        if (tone === live)
            return liveSoft
        if (tone === warning)
            return warningSoft
        if (tone === success)
            return successSoft
        if (tone === accent)
            return accentSoft
        return raised
    }
}

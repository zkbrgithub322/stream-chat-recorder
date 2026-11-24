import QtQuick

Canvas {
    id: petals

    objectName: "cardPetals"
    enabled: false
    property bool animate: false
    property real progress: 0

    readonly property var colors: ["#f2b3cd", "#d384a2", "#9b506d", "#e29aaa"]
    readonly property var lanes: [0.03, 0.11, 0.22, 0.30, 0.40, 0.49, 0.56,
                                  0.63, 0.71, 0.76, 0.83, 0.92, 0.97]

    onProgressChanged: requestPaint()
    onWidthChanged: requestPaint()
    onHeightChanged: requestPaint()
    onAvailableChanged: if (available) requestPaint()

    NumberAnimation on progress {
        running: petals.animate
        loops: Animation.Infinite
        from: 0
        to: 1
        duration: 7200
    }

    onPaint: {
        const ctx = getContext("2d")
        ctx.reset()
        ctx.clearRect(0, 0, width, height)
        const edgeMargin = 12
        for (let index = 0; index < lanes.length; index++) {
            // Each petal makes a whole number of passes so the timeline wraps seamlessly.
            const offset = ((index * 5) % lanes.length) / lanes.length
            const passes = 2 + index % 2
            const t = (progress * passes + offset) % 1
            const sway = Math.sin(t * 2 * Math.PI + index * 1.6) * (5 + index % 3 * 3)
            const size = 3.2 + index % 4 * 0.8
            const x = 5 + (width - 10) * lanes[index] + sway
            const y = -edgeMargin + (height + 2 * edgeMargin) * t
            const angle = index * 1.1 + t * (index % 2 ? 4 : -4)
            ctx.save()
            ctx.translate(x, y)
            ctx.rotate(angle)
            ctx.globalAlpha = 0.50 + index % 3 * 0.08
            ctx.fillStyle = colors[index % colors.length]
            ctx.beginPath()
            ctx.moveTo(0, -size * 1.3)
            ctx.bezierCurveTo(size * 1.5, -size, size * 0.9, size * 0.85, 0, size * 1.25)
            ctx.bezierCurveTo(-size, size * 0.6, -size * 0.85, -size * 0.35, 0, -size * 1.3)
            ctx.fill()
            ctx.restore()
        }
    }
}

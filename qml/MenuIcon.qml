import QtQuick

Canvas {
    id: icon

    property string iconName: ""
    property color iconColor: Theme.muted

    width: 16
    height: 16
    implicitWidth: 16
    implicitHeight: 16
    antialiasing: true
    contextType: "2d"

    onIconNameChanged: requestPaint()
    onIconColorChanged: requestPaint()
    onVisibleChanged: if (visible) requestPaint()
    Component.onCompleted: requestPaint()

    function roundedRectPath(ctx, x, y, w, h, r) {
        ctx.beginPath()
        ctx.moveTo(x + r, y)
        ctx.lineTo(x + w - r, y)
        ctx.quadraticCurveTo(x + w, y, x + w, y + r)
        ctx.lineTo(x + w, y + h - r)
        ctx.quadraticCurveTo(x + w, y + h, x + w - r, y + h)
        ctx.lineTo(x + r, y + h)
        ctx.quadraticCurveTo(x, y + h, x, y + h - r)
        ctx.lineTo(x, y + r)
        ctx.quadraticCurveTo(x, y, x + r, y)
        ctx.closePath()
    }

    function drawSlash(ctx) {
        ctx.save()
        ctx.globalCompositeOperation = "destination-out"
        ctx.lineWidth = 3.2
        ctx.beginPath()
        ctx.moveTo(2.4, 2.4)
        ctx.lineTo(13.6, 13.6)
        ctx.stroke()
        ctx.restore()

        ctx.beginPath()
        ctx.moveTo(2.4, 2.4)
        ctx.lineTo(13.6, 13.6)
        ctx.stroke()
    }

    onPaint: {
        if (!context || !iconName)
            return

        const ctx = context
        ctx.clearRect(0, 0, width, height)
        ctx.save()
        ctx.strokeStyle = iconColor
        ctx.fillStyle = iconColor
        ctx.lineWidth = 1.45
        ctx.lineCap = "round"
        ctx.lineJoin = "round"

        if (iconName === "pin" || iconName === "pin-off") {
            ctx.save()
            ctx.translate(8, 8)
            ctx.rotate(Math.PI / 4)
            ctx.beginPath()
            ctx.moveTo(-2.3, -4.6)
            ctx.lineTo(2.3, -4.6)
            ctx.moveTo(-1.6, -4.6)
            ctx.lineTo(-2.0, -1.0)
            ctx.lineTo(-3.3, 0.6)
            ctx.lineTo(3.3, 0.6)
            ctx.lineTo(2.0, -1.0)
            ctx.lineTo(1.6, -4.6)
            ctx.stroke()
            ctx.beginPath()
            ctx.moveTo(0, 0.6)
            ctx.lineTo(0, 4.9)
            ctx.stroke()
            ctx.restore()
            if (iconName === "pin-off")
                drawSlash(ctx)
        } else if (iconName === "auto-record" || iconName === "auto-record-off") {
            ctx.beginPath()
            ctx.arc(8, 8, 1.45, 0, Math.PI * 2)
            ctx.fill()

            ctx.beginPath()
            ctx.arc(8, 8, 3.6, -Math.PI * 0.28, Math.PI * 0.28)
            ctx.stroke()
            ctx.beginPath()
            ctx.arc(8, 8, 3.6, Math.PI * 0.72, Math.PI * 1.28)
            ctx.stroke()

            ctx.beginPath()
            ctx.arc(8, 8, 5.8, -Math.PI * 0.34, Math.PI * 0.34)
            ctx.stroke()
            ctx.beginPath()
            ctx.arc(8, 8, 5.8, Math.PI * 0.66, Math.PI * 1.34)
            ctx.stroke()

            if (iconName === "auto-record-off")
                drawSlash(ctx)
        } else if (iconName === "wait-clock") {
            ctx.beginPath()
            ctx.arc(8, 8, 5.6, 0, Math.PI * 2)
            ctx.stroke()
            ctx.beginPath()
            ctx.moveTo(8, 4.8)
            ctx.lineTo(8, 8)
            ctx.lineTo(10.4, 9.4)
            ctx.stroke()
        } else if (iconName === "chat" || iconName === "chat-off") {
            ctx.beginPath()
            ctx.moveTo(4.0, 2.7)
            ctx.lineTo(12.0, 2.7)
            ctx.quadraticCurveTo(13.6, 2.7, 13.6, 4.3)
            ctx.lineTo(13.6, 9.5)
            ctx.quadraticCurveTo(13.6, 11.1, 12.0, 11.1)
            ctx.lineTo(6.3, 11.1)
            ctx.lineTo(3.2, 13.5)
            ctx.lineTo(3.6, 10.9)
            ctx.quadraticCurveTo(2.4, 10.6, 2.4, 9.5)
            ctx.lineTo(2.4, 4.3)
            ctx.quadraticCurveTo(2.4, 2.7, 4.0, 2.7)
            ctx.stroke()

            ctx.beginPath()
            ctx.moveTo(5.2, 5.7)
            ctx.lineTo(10.8, 5.7)
            ctx.moveTo(5.2, 8.1)
            ctx.lineTo(8.9, 8.1)
            ctx.stroke()

            if (iconName === "chat-off")
                drawSlash(ctx)
        } else if (iconName === "folder-open") {
            ctx.beginPath()
            ctx.moveTo(2.2, 12.6)
            ctx.lineTo(2.2, 4.3)
            ctx.quadraticCurveTo(2.2, 3.2, 3.3, 3.2)
            ctx.lineTo(6.0, 3.2)
            ctx.lineTo(7.3, 4.7)
            ctx.lineTo(12.2, 4.7)
            ctx.quadraticCurveTo(13.2, 4.7, 13.2, 5.7)
            ctx.lineTo(13.2, 6.6)
            ctx.stroke()

            ctx.beginPath()
            ctx.moveTo(2.2, 12.6)
            ctx.lineTo(3.9, 7.2)
            ctx.quadraticCurveTo(4.1, 6.6, 4.8, 6.6)
            ctx.lineTo(13.6, 6.6)
            ctx.quadraticCurveTo(14.2, 6.6, 14.0, 7.3)
            ctx.lineTo(12.4, 12.6)
            ctx.lineTo(2.2, 12.6)
            ctx.closePath()
            ctx.stroke()
        } else if (iconName === "folder-edit") {
            ctx.beginPath()
            ctx.moveTo(2.3, 4.3)
            ctx.quadraticCurveTo(2.3, 3.2, 3.4, 3.2)
            ctx.lineTo(6.1, 3.2)
            ctx.lineTo(7.4, 4.7)
            ctx.lineTo(12.6, 4.7)
            ctx.quadraticCurveTo(13.7, 4.7, 13.7, 5.8)
            ctx.lineTo(13.7, 11.7)
            ctx.quadraticCurveTo(13.7, 12.8, 12.6, 12.8)
            ctx.lineTo(3.4, 12.8)
            ctx.quadraticCurveTo(2.3, 12.8, 2.3, 11.7)
            ctx.closePath()
            ctx.stroke()

            ctx.save()
            ctx.globalCompositeOperation = "destination-out"
            ctx.beginPath()
            ctx.moveTo(7.6, 14.0)
            ctx.lineTo(8.2, 11.0)
            ctx.lineTo(12.7, 6.5)
            ctx.lineTo(15.0, 8.8)
            ctx.lineTo(10.5, 13.3)
            ctx.closePath()
            ctx.fill()
            ctx.restore()

            ctx.beginPath()
            ctx.moveTo(8.5, 13.6)
            ctx.lineTo(8.9, 11.6)
            ctx.lineTo(12.7, 7.8)
            ctx.lineTo(14.2, 9.3)
            ctx.lineTo(10.4, 13.1)
            ctx.closePath()
            ctx.stroke()
        } else if (iconName === "folder-reset") {
            ctx.beginPath()
            ctx.arc(8.1, 8.2, 5.1, -Math.PI * 0.72, Math.PI * 0.78, false)
            ctx.stroke()

            ctx.beginPath()
            ctx.moveTo(4.4, 2.3)
            ctx.lineTo(4.6, 4.4)
            ctx.lineTo(6.7, 4.4)
            ctx.stroke()
        } else if (iconName === "video-play") {
            roundedRectPath(ctx, 2.1, 2.9, 11.8, 10.2, 2.3)
            ctx.stroke()

            ctx.beginPath()
            ctx.moveTo(6.7, 5.5)
            ctx.lineTo(10.8, 8.0)
            ctx.lineTo(6.7, 10.5)
            ctx.closePath()
            ctx.stroke()
        } else if (iconName === "log-file") {
            ctx.beginPath()
            ctx.moveTo(4.2, 2.3)
            ctx.lineTo(9.8, 2.3)
            ctx.lineTo(12.8, 5.3)
            ctx.lineTo(12.8, 12.6)
            ctx.quadraticCurveTo(12.8, 13.7, 11.7, 13.7)
            ctx.lineTo(4.3, 13.7)
            ctx.quadraticCurveTo(3.2, 13.7, 3.2, 12.6)
            ctx.lineTo(3.2, 3.4)
            ctx.quadraticCurveTo(3.2, 2.3, 4.3, 2.3)
            ctx.stroke()

            ctx.beginPath()
            ctx.moveTo(9.6, 2.4)
            ctx.lineTo(9.6, 5.5)
            ctx.lineTo(12.7, 5.5)
            ctx.stroke()

            ctx.beginPath()
            ctx.moveTo(5.3, 8.2)
            ctx.lineTo(10.6, 8.2)
            ctx.moveTo(5.3, 10.7)
            ctx.lineTo(9.0, 10.7)
            ctx.stroke()
        } else if (iconName === "trash" || iconName === "trash-all") {
            ctx.beginPath()
            ctx.moveTo(6.2, 3.4)
            ctx.lineTo(6.2, 2.4)
            ctx.lineTo(9.8, 2.4)
            ctx.lineTo(9.8, 3.4)
            ctx.moveTo(2.7, 3.6)
            ctx.lineTo(13.3, 3.6)
            ctx.stroke()

            ctx.beginPath()
            ctx.moveTo(4.0, 3.6)
            ctx.lineTo(4.7, 12.6)
            ctx.quadraticCurveTo(4.8, 13.6, 5.8, 13.6)
            ctx.lineTo(10.2, 13.6)
            ctx.quadraticCurveTo(11.2, 13.6, 11.3, 12.6)
            ctx.lineTo(12.0, 3.6)
            ctx.stroke()

            ctx.beginPath()
            if (iconName === "trash-all") {
                ctx.moveTo(6.4, 6.9)
                ctx.lineTo(9.6, 10.1)
                ctx.moveTo(9.6, 6.9)
                ctx.lineTo(6.4, 10.1)
            } else {
                ctx.moveTo(6.6, 6.2)
                ctx.lineTo(6.8, 11.1)
                ctx.moveTo(9.4, 6.2)
                ctx.lineTo(9.2, 11.1)
            }
            ctx.stroke()
        } else if (iconName === "list-remove") {
            ctx.beginPath()
            ctx.moveTo(2.5, 4.1)
            ctx.lineTo(13.3, 4.1)
            ctx.moveTo(2.5, 7.6)
            ctx.lineTo(13.3, 7.6)
            ctx.moveTo(2.5, 11.1)
            ctx.lineTo(8.0, 11.1)
            ctx.stroke()

            ctx.beginPath()
            ctx.moveTo(10.0, 9.8)
            ctx.lineTo(13.2, 13.0)
            ctx.moveTo(13.2, 9.8)
            ctx.lineTo(10.0, 13.0)
            ctx.stroke()
        } else if (iconName === "list-clear") {
            ctx.beginPath()
            ctx.moveTo(5.0, 4.3)
            ctx.lineTo(13.6, 4.3)
            ctx.moveTo(3.7, 8.0)
            ctx.lineTo(12.3, 8.0)
            ctx.moveTo(2.4, 11.7)
            ctx.lineTo(11.0, 11.7)
            ctx.stroke()
        }

        ctx.restore()
    }
}

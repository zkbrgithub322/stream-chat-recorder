import QtQuick

Image {
    id: icon

    property string iconName: ""
    property color iconColor: Theme.muted

    width: 16
    height: 16
    sourceSize.width: 48
    sourceSize.height: 48
    fillMode: Image.PreserveAspectFit
    smooth: true
    mipmap: true
    asynchronous: false
    cache: true
    source: iconName.length > 0 ? buildSvgUri(iconName, iconColor) : ""

    function hexColor(colorValue) {
        const s = String(colorValue)
        if (s.length === 9 && s.charAt(0) === "#")
            return "#" + s.slice(3)
        return s
    }

    function buildSvgUri(name, colorValue) {
        const c = hexColor(colorValue)
        let defs = ""
        let body = ""
        const masked = (name === "pin-off" || name === "auto-record-off" || name === "chat-off")
        if (masked) {
            defs = '<defs><mask id="s"><rect width="16" height="16" fill="white"/>' +
                '<line x1="2.4" y1="2.4" x2="13.6" y2="13.6" stroke="black" stroke-width="3.2" stroke-linecap="round"/></mask></defs>'
        }

        if (name === "pin" || name === "pin-off") {
            body = '<g transform="translate(8 8) rotate(45)">' +
                '<line x1="-2.3" y1="-4.6" x2="2.3" y2="-4.6"/>' +
                '<path d="M-1.6 -4.6 L-2.0 -1.0 L-3.3 0.6 L3.3 0.6 L2.0 -1.0 L1.6 -4.6"/>' +
                '<line x1="0" y1="0.6" x2="0" y2="4.9"/></g>'
        } else if (name === "auto-record" || name === "auto-record-off") {
            body = '<circle cx="8" cy="8" r="1.45" fill="' + c + '" stroke="none"/>' +
                '<path d="M10.29 5.23 A3.6 3.6 0 0 1 10.29 10.77"/>' +
                '<path d="M5.71 10.77 A3.6 3.6 0 0 1 5.71 5.23"/>' +
                '<path d="M10.79 2.92 A5.8 5.8 0 0 1 10.79 13.08"/>' +
                '<path d="M5.21 13.08 A5.8 5.8 0 0 1 5.21 2.92"/>'
        } else if (name === "wait-clock") {
            body = '<circle cx="8" cy="8" r="5.6"/>' +
                '<path d="M8 4.8 L8 8 L10.4 9.4"/>'
        } else if (name === "chat" || name === "chat-off") {
            body = '<path d="M4.0 2.7 L12.0 2.7 Q13.6 2.7 13.6 4.3 L13.6 9.5 Q13.6 11.1 12.0 11.1 ' +
                'L6.3 11.1 L3.2 13.5 L3.6 10.9 Q2.4 10.6 2.4 9.5 L2.4 4.3 Q2.4 2.7 4.0 2.7 Z"/>' +
                '<line x1="5.2" y1="5.7" x2="10.8" y2="5.7"/>' +
                '<line x1="5.2" y1="8.1" x2="8.9" y2="8.1"/>'
        } else if (name === "folder-open") {
            body = '<path d="M2.2 12.6 L2.2 4.3 Q2.2 3.2 3.3 3.2 L6.0 3.2 L7.3 4.7 L12.2 4.7 Q13.2 4.7 13.2 5.7 L13.2 6.6"/>' +
                '<path d="M2.2 12.6 L3.9 7.2 Q4.1 6.6 4.8 6.6 L13.6 6.6 Q14.2 6.6 14.0 7.3 L12.4 12.6 Z"/>'
        } else if (name === "folder-edit") {
            defs = '<defs><mask id="pe"><rect width="16" height="16" fill="white"/>' +
                '<polygon points="7.6,14.0 8.2,11.0 12.7,6.5 15.0,8.8 10.5,13.3" fill="black"/></mask></defs>'
            body = '<path mask="url(#pe)" d="M2.3 4.3 Q2.3 3.2 3.4 3.2 L6.1 3.2 L7.4 4.7 L12.6 4.7 Q13.7 4.7 13.7 5.8 ' +
                'L13.7 11.7 Q13.7 12.8 12.6 12.8 L3.4 12.8 Q2.3 12.8 2.3 11.7 Z"/>' +
                '<polygon points="8.5,13.6 8.9,11.6 12.7,7.8 14.2,9.3 10.4,13.1"/>'
        } else if (name === "folder-reset") {
            body = '<path d="M4.85 4.27 A5.1 5.1 0 1 1 4.17 11.45"/>' +
                '<path d="M4.4 2.3 L4.6 4.4 L6.7 4.4"/>'
        } else if (name === "video-play") {
            body = '<rect x="2.1" y="2.9" width="11.8" height="10.2" rx="2.3"/>' +
                '<polygon points="6.7,5.5 10.8,8.0 6.7,10.5"/>'
        } else if (name === "log-file") {
            body = '<path d="M4.2 2.3 L9.8 2.3 L12.8 5.3 L12.8 12.6 Q12.8 13.7 11.7 13.7 L4.3 13.7 ' +
                'Q3.2 13.7 3.2 12.6 L3.2 3.4 Q3.2 2.3 4.3 2.3"/>' +
                '<path d="M9.6 2.4 L9.6 5.5 L12.7 5.5"/>' +
                '<line x1="5.3" y1="8.2" x2="10.6" y2="8.2"/>' +
                '<line x1="5.3" y1="10.7" x2="9.0" y2="10.7"/>'
        } else if (name === "trash" || name === "trash-all") {
            body = '<path d="M6.2 3.4 L6.2 2.4 L9.8 2.4 L9.8 3.4"/>' +
                '<line x1="2.7" y1="3.6" x2="13.3" y2="3.6"/>' +
                '<path d="M4.0 3.6 L4.7 12.6 Q4.8 13.6 5.8 13.6 L10.2 13.6 Q11.2 13.6 11.3 12.6 L12.0 3.6"/>'
            if (name === "trash-all") {
                body += '<line x1="6.4" y1="6.9" x2="9.6" y2="10.1"/>' +
                    '<line x1="9.6" y1="6.9" x2="6.4" y2="10.1"/>'
            } else {
                body += '<line x1="6.6" y1="6.2" x2="6.8" y2="11.1"/>' +
                    '<line x1="9.4" y1="6.2" x2="9.2" y2="11.1"/>'
            }
        } else if (name === "list-remove") {
            body = '<line x1="2.5" y1="4.1" x2="13.3" y2="4.1"/>' +
                '<line x1="2.5" y1="7.6" x2="13.3" y2="7.6"/>' +
                '<line x1="2.5" y1="11.1" x2="8.0" y2="11.1"/>' +
                '<line x1="10.0" y1="9.8" x2="13.2" y2="13.0"/>' +
                '<line x1="13.2" y1="9.8" x2="10.0" y2="13.0"/>'
        } else if (name === "list-clear") {
            body = '<line x1="5.0" y1="4.3" x2="13.6" y2="4.3"/>' +
                '<line x1="3.7" y1="8.0" x2="12.3" y2="8.0"/>' +
                '<line x1="2.4" y1="11.7" x2="11.0" y2="11.7"/>'
        }

        if (!body)
            return ""

        const wrapped = masked
            ? '<g mask="url(#s)">' + body + '</g><line x1="2.4" y1="2.4" x2="13.6" y2="13.6"/>'
            : body
        const svg = '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 16 16" ' +
            'fill="none" stroke="' + c + '" stroke-width="1.45" stroke-linecap="round" stroke-linejoin="round">' +
            defs + wrapped + '</svg>'
        return "data:image/svg+xml;utf8," + encodeURIComponent(svg)
    }
}

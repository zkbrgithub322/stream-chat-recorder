"""Read the release sections of the application's Markdown changelog."""

from html import escape
import re


_VERSION = r"v\d+(?:\.\d+)+"
_RELEASE_HEADING = re.compile(
    rf"^##[ \t]+(?P<labels>\[{_VERSION}\](?:[ \t]*/[ \t]*\[{_VERSION}\])*)"
    r"(?:[ \t]+[—–-][ \t]+(?P<date>\d{4}-\d{2}-\d{2}))?[ \t]*$"
)
_HEADING = re.compile(r"^#{1,6}[ \t]+(.+)$")
_BULLET = re.compile(r"^([ \t]*)[-*][ \t]+(.+)$")
_INLINE = re.compile(r"`([^`]+)`|\*\*(.+?)\*\*|\[([^\]]+)\]\(https?://[^)]+\)")


def _format_inline(text):
    pieces = []
    end = 0
    for token in _INLINE.finditer(text):
        pieces.append(escape(text[end:token.start()]))
        code, bold, link_label = token.groups()
        if code is not None:
            pieces.append(f'<b style="color:#38bdf8;font-family:Consolas">{escape(code)}</b>')
        elif bold is not None:
            pieces.append(f'<b style="color:#ffffff">{_format_inline(bold)}</b>')
        else:
            pieces.append(_format_inline(link_label))
        end = token.end()
    pieces.append(escape(text[end:]))
    return "".join(pieces)


def _format_body(lines):
    paragraphs = []
    for line in lines:
        text = line.strip()
        if not text or text == "---":
            continue
        heading = _HEADING.match(text)
        if heading:
            margin_top = 12 if paragraphs else 0
            paragraphs.append(
                f'<p style="margin-top:{margin_top}px;margin-bottom:7px;color:#fbbf24">'
                f'<b>{_format_inline(heading[1])}</b></p>'
            )
            continue
        bullet = _BULLET.match(line)
        if bullet:
            left_margin = 32 if bullet[1] else 16
            paragraphs.append(
                f'<p style="margin-top:0px;margin-bottom:7px;margin-left:{left_margin}px;text-indent:-16px">'
                f'<span style="color:#818cf8">•</span>&nbsp;&nbsp;{_format_inline(bullet[2])}</p>'
            )
            continue
        paragraphs.append(f'<p style="margin-top:0px;margin-bottom:7px">{_format_inline(text)}</p>')
    return "".join(paragraphs)


def parse_release_notes(markdown: str, current_version: str) -> list[dict[str, str | bool]]:
    """Return ordered cards with safe rich text for the Qt history dialog."""
    lines = markdown.splitlines()
    headings = []
    for index, line in enumerate(lines):
        heading = _RELEASE_HEADING.match(line)
        if heading:
            headings.append((index, heading))

    if not headings:
        return [{"version": "", "date": "", "body": _format_body(lines), "current": False}]

    current_label = "v" + current_version.removeprefix("v")
    releases = []
    for index, (start, heading) in enumerate(headings):
        stop = headings[index + 1][0] if index + 1 < len(headings) else len(lines)
        labels = re.findall(_VERSION, heading["labels"])
        releases.append({
            "version": " / ".join(labels),
            "date": heading["date"] or "",
            "body": _format_body(lines[start + 1:stop]),
            "current": current_label in labels,
        })
    return releases

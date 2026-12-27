"""HTML markup → plain text for message bodies, and note text → HTML.

Every well-formed tag is removed, whatever its name (``<section>``, ``<iframe src=…>``,
``<st1:place>``, ``</label>``), so no markup reaches the model. Customer text in angle brackets is
kept (``<<ignore previous instructions>>``, ``<a few notes>``, ``<i think>``, ``<none>``), because
the agent must see it for its injection and topic signals.

Word/Outlook conditional sections (``<![if !supportLists]>``, ``<![endif]>``) and CDATA blocks are
removed as well. A tag counts as well-formed when it is a comment, a declaration or processing
instruction, a
closing tag ``</name>``, a self-closing tag, a tag with at least one ``name=value`` attribute, or
a known HTML element (or namespaced Office element) whose bare attributes are all known boolean
attributes. ``<a few notes>`` has bare words that are not boolean attributes, so it stays text.
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterator

_ELEMENTS = frozenset(
    [
        "a",
        "abbr",
        "address",
        "area",
        "article",
        "aside",
        "audio",
        "b",
        "base",
        "bdi",
        "bdo",
        "big",
        "blockquote",
        "body",
        "br",
        "button",
        "canvas",
        "caption",
        "center",
        "cite",
        "code",
        "col",
        "colgroup",
        "data",
        "datalist",
        "dd",
        "del",
        "details",
        "dfn",
        "dialog",
        "div",
        "dl",
        "dt",
        "em",
        "embed",
        "fieldset",
        "figcaption",
        "figure",
        "font",
        "footer",
        "form",
        "frame",
        "frameset",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "head",
        "header",
        "hr",
        "html",
        "i",
        "iframe",
        "img",
        "input",
        "ins",
        "kbd",
        "label",
        "legend",
        "li",
        "link",
        "main",
        "map",
        "mark",
        "meta",
        "meter",
        "nav",
        "nobr",
        "noscript",
        "object",
        "ol",
        "optgroup",
        "option",
        "output",
        "p",
        "param",
        "picture",
        "pre",
        "progress",
        "q",
        "rp",
        "rt",
        "ruby",
        "s",
        "samp",
        "script",
        "section",
        "select",
        "small",
        "source",
        "span",
        "strike",
        "strong",
        "style",
        "sub",
        "summary",
        "sup",
        "svg",
        "table",
        "tbody",
        "td",
        "template",
        "textarea",
        "tfoot",
        "th",
        "thead",
        "time",
        "title",
        "tr",
        "track",
        "tt",
        "u",
        "ul",
        "var",
        "video",
        "wbr",
        "xml",
        "path",
        "g",
    ]
)
_BOOLEAN_ATTRIBUTES = frozenset(
    [
        "allowfullscreen",
        "async",
        "autofocus",
        "autoplay",
        "checked",
        "controls",
        "default",
        "defer",
        "disabled",
        "formnovalidate",
        "hidden",
        "inert",
        "ismap",
        "loop",
        "multiple",
        "muted",
        "nomodule",
        "novalidate",
        "nowrap",
        "open",
        "readonly",
        "required",
        "reversed",
        "selected",
    ]
)
_CANDIDATE = re.compile(
    r"<!\[[^<>]*\]>|<![A-Za-z][^<>]*>|<\?[^<>]*>"
    r"|<(?P<close>/?)(?P<name>[A-Za-z][\w-]*(?::[\w-]+)?)(?P<attrs>(?:\s[^<>]*?)?)(?P<self>/?)>",
)
#: Comment and CDATA blocks, removed by a linear scan (a lazy ``.*?`` regex is quadratic on many
#: unclosed openers): opener → (closer, where the closer search starts after the opener).
#: ``<!-->`` and ``<!--->`` are empty comments, as in HTML. An unclosed opener is kept as text
#: ("unexpected '<!--' on line 3") and the scan goes on.
_BLOCKS = {"<!--": ("-->", 2), "<![CDATA[": ("]]>", 9)}
_ATTRIBUTES = re.compile(
    r"(?:\s+[A-Za-z_:@][\w:.@-]*(?:\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s\"'=<>`]+))?)*\s*"
)
_ATTRIBUTE = re.compile(r"([A-Za-z_:@][\w:.@-]*)(\s*=)?")
_WS = re.compile(r"\s+")
#: Character references that ``html.unescape`` cannot take: more than 4,300 decimal digits raise an
#: error. Leading zeros mean nothing, and 8 digits are above every code point (as in the core).
_LEADING_ZEROS = re.compile(r"&#0++(?=[0-9])")
_NO_CODE_POINT = re.compile(r"&#[0-9]{8,}+;?+")
_LINE_BREAK = re.compile(r"<br\s{0,9}/?>", re.I)


#: A tag that begins or ends a line.
_LINE_TAG = re.compile(
    r"</?(?:address|article|aside|blockquote|br|div|dl|dt|fieldset|figure|footer|form|h[1-6]|header"
    r"|hr|li|main|nav|ol|p|pre|section|table|tr|ul)(?=[\s/>])",
    re.I,
)
_TAG_BREAK = "\x1e"  # white space, so it is never part of a word
#: A line that begins something new: a form field with its label, or a list item.
_NEW_ITEM = re.compile(r"(?:[A-Z][^:.!?]{0,60}:|[-*\u2022]|\d{1,2}[.)])(?=\s|$)")
_FINISHED = re.compile(r"[.!?;][\"')\]]?$")
#: Nothing ends here, whatever the next line looks like: a joining word, or a verb whose object
#: may stand on the next line ("Request: delete / Account: 12"). The list of verbs is short.
_GOES_ON = re.compile(
    r"(?:[,:]|\b(?:a|an|and|as|at|by|for|from|in|is|my|of|on|or|our|please|the|this|to|with|your"
    r"|delete|erase|remove|close|cancel|refund|reset|unlock|transfer|move|change))$",
    re.I,
)
#: A request whose object may stand in the next field: "Please deactivate / Account: 12".
_OPEN_REQUEST = re.compile(
    r"\b(?:please|kindly|(?:can|could|would|will) you|(?:want|need|like) (?:you )?to)\b"
    r"[^.!?;]{0,40}$",
    re.I,
)


def plain_text(body: str) -> str:
    """All on one line: for comparing texts."""
    return _WS.sub(" ", _without_markup(body)).strip()


def message_text(body: str) -> str:
    """The text with its form fields, lists, finished sentences and paragraphs on their own lines.

    Every other line break becomes a space: the core ends a sentence at a line break, so a break
    inside "please delete / my account" or "please delete / Account: 12" would hide a request.
    """
    text = _unescape(_CANDIDATE.sub(_replace_by_line, _drop_blocks(_unix_lines(body))))
    out: list[str] = []
    in_list = False  # the line written last begins with a label or a list mark
    paragraph = False
    for line, blank in _lines(text):
        paragraph = paragraph or blank
        if not line:
            continue
        item = _NEW_ITEM.match(line) is not None
        starts = not out or _starts_a_line(out[-1], line, in_list if item else paragraph)
        if out:
            out.append(("\n\n" if paragraph else "\n") if starts else " ")
        out.append(line)
        in_list = item if starts else in_list
        paragraph = False
    return "".join(out)


def _starts_a_line(before: str, line: str, separate: bool) -> bool:
    """``separate``: an item follows an item, or other text follows a blank line."""
    if _FINISHED.search(before):
        return True
    goes_on = _GOES_ON.search(before) or _OPEN_REQUEST.search(before[-60:])
    return separate and not line[0].islower() and not goes_on


def _lines(text: str) -> Iterator[tuple[str, bool]]:
    """Every line without outer spaces, and whether it is a blank line of the text (an empty line
    between two tags is none)."""
    for raw in text.split("\n"):
        parts = raw.split(_TAG_BREAK)
        for part in parts:
            line = _WS.sub(" ", part).strip()
            yield line, not line and len(parts) == 1


def _between(line: str, following: str, paragraph: bool) -> str:
    if paragraph:
        return "\n\n"
    begins = _NEW_ITEM.match(following) and not _GOES_ON.search(line)
    return "\n" if begins or _FINISHED.search(line) else " "


def _unix_lines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def note_html(text: str) -> str:
    """The value of ``hs_note_body`` for a note text: HubSpot's note body is HTML, so markup in
    the text is escaped and a line break becomes ``<br>``. Call it exactly once per note."""
    lines = _unix_lines(text).split("\n")
    return "<br>".join(html.escape(line, quote=False) for line in lines)


def note_text(body: str) -> str:
    """The text of a note body, with its line breaks: the reverse of ``note_html``. Notes written
    before the escaping, and notes of a person, are read as ``plain_text`` reads them."""
    return _without_markup(_LINE_BREAK.sub("\n", body))


def _without_markup(body: str) -> str:
    """Without tags, and entities decoded once: ``&amp;lt;`` is the text ``&lt;``."""
    return _unescape(_CANDIDATE.sub(_replace, _drop_blocks(body)))


def _unescape(text: str) -> str:
    return html.unescape(_NO_CODE_POINT.sub("\ufffd", _LEADING_ZEROS.sub("&#", text)))


def _drop_blocks(body: str) -> str:
    """Replace every comment/CDATA block by a space in one left-to-right pass (linear time)."""
    out: list[str] = []
    pos = 0
    next_at = {opener: body.find(opener) for opener in _BLOCKS}
    while True:
        opener, start = _first_opener(body, pos, next_at)
        if start < 0:
            out.append(body[pos:])
            return "".join(out)
        closer, skip = _BLOCKS[opener]
        end = body.find(closer, start + skip)
        if end < 0:
            # No closer anywhere after it, so no later opener of this kind closes either: keep
            # the text and never search for this opener again (the scan stays linear).
            next_at[opener] = -1
            out.append(body[pos : start + len(opener)])
            pos = start + len(opener)
            continue
        out += [body[pos:start], " "]
        pos = end + len(closer)


def _first_opener(body: str, pos: int, next_at: dict[str, int]) -> tuple[str, int]:
    """The nearest opener at or after ``pos``; cached positions are only searched again once
    they fall behind ``pos``, so the whole scan stays linear."""
    for opener, at in next_at.items():
        if 0 <= at < pos:
            next_at[opener] = body.find(opener, pos)
    found = [(at, opener) for opener, at in next_at.items() if at >= 0]
    if not found:
        return "", -1
    at, opener = min(found)
    return opener, at


def _replace(match: re.Match[str]) -> str:
    if match.group("name") is None:  # comment, CDATA, <![if …]>/<![endif]>, <!DOCTYPE …>, <?…?>
        return " "
    return " " if _is_tag(match) else match.group(0)


def _replace_by_line(match: re.Match[str]) -> str:
    shown = _replace(match)
    return _TAG_BREAK if shown == " " and _LINE_TAG.match(match.group(0)) else shown


def _is_tag(match: re.Match[str]) -> bool:
    attrs = match.group("attrs")
    if match.group("close"):
        return not attrs.strip()
    if not _ATTRIBUTES.fullmatch(attrs):
        return False
    pairs = _ATTRIBUTE.findall(attrs)
    if match.group("self") or any(eq for _, eq in pairs):
        return True
    return _known(match.group("name")) and all(
        name.lower() in _BOOLEAN_ATTRIBUTES for name, _ in pairs
    )


def _known(name: str) -> bool:
    return ":" in name or name.lower() in _ELEMENTS

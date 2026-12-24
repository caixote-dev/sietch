"""A small, dependency-free Markdown renderer that builds GTK widgets.

Supports: ATX/setext headings, paragraphs, emphasis, strong, strike, inline
code, links, autolinks, local images, fenced/indented code, block quotes,
ordered/unordered/task lists (nested), horizontal rules and pipe tables.
GitHub-style callouts (> [!NOTE], [!TIP], [!IMPORTANT], [!WARNING], [!CAUTION]).
Raw HTML is stripped (except <br>).
"""

import html
import os
import re

from gi.repository import Gio, GLib, Graphene, Gtk, Pango

MARKDOWN_EXTS = (".md", ".markdown", ".mdown", ".mkd", ".mkdn")


def is_markdown_name(name):
    return bool(name) and name.lower().endswith(MARKDOWN_EXTS)


def slugify(text):
    """GitHub-style heading anchor: lower case, punctuation dropped, spaces to dashes."""
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(re.sub(r"[`*~]", "", text)).strip().lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")

_FENCE = re.compile(r"^ {0,3}(```+|~~~+)\s*([\w+-]*)")
_HEADING = re.compile(r"^ {0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_HR = re.compile(r"^ {0,3}([-*_])(\s*\1){2,}\s*$")
_LIST = re.compile(r"^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$")
_QUOTE = re.compile(r"^ {0,3}>\s?(.*)$")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
_IMAGE_ONLY = re.compile(r"^\s*!\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)\s*$")
_CALLOUT = re.compile(r"^\s*\[!(\w+)\][+-]?\s*(.*)$")
# GitHub's five alert types (plus common Obsidian aliases): css class, icon, default title
CALLOUTS = {
    "note": ("note", "dialog-information-symbolic", "Note"),
    "tip": ("tip", "starred-symbolic", "Tip"),
    "important": ("important", "emblem-important-symbolic", "Important"),
    "warning": ("warning", "dialog-warning-symbolic", "Warning"),
    "caution": ("caution", "dialog-error-symbolic", "Caution"),
}
_CALLOUT_ALIASES = {"info": "note", "hint": "tip", "success": "tip", "attention": "warning",
                    "danger": "caution", "error": "caution", "bug": "caution"}
_SETEXT = re.compile(r"^ {0,3}(=+|-+)\s*$")


# ---------------------------------------------------------------- block parse

def parse_blocks(text):
    lines = text.replace("\r\n", "\n").replace("\t", "    ").split("\n")
    blocks = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        m = _FENCE.match(line)
        if m:
            fence = m.group(1)
            lang = m.group(2)
            body = []
            i += 1
            while i < n and not lines[i].strip().startswith(fence[0] * len(fence)):
                body.append(lines[i])
                i += 1
            i += 1
            blocks.append(("code", "\n".join(body), lang))
            continue
        m = _HEADING.match(line)
        if m:
            blocks.append(("heading", len(m.group(1)), m.group(2)))
            i += 1
            continue
        if _HR.match(line):
            blocks.append(("hr",))
            i += 1
            continue
        if line.startswith("    "):
            body = []
            while i < n and (lines[i].startswith("    ") or not lines[i].strip()):
                body.append(lines[i][4:])
                i += 1
            blocks.append(("code", "\n".join(body).rstrip("\n"), ""))
            continue
        if _QUOTE.match(line):
            body = []
            while i < n and lines[i].strip():
                qm = _QUOTE.match(lines[i])
                body.append(qm.group(1) if qm else lines[i])
                i += 1
            cm = _CALLOUT.match(body[0])
            kind = cm and _CALLOUT_ALIASES.get(cm.group(1).lower(), cm.group(1).lower())
            if kind in CALLOUTS:
                # > [!WARNING] Optional custom title
                blocks.append(("callout", kind, cm.group(2).strip(), parse_blocks("\n".join(body[1:]))))
            else:
                blocks.append(("quote", parse_blocks("\n".join(body))))
            continue
        if _LIST.match(line):
            items, i = _parse_list(lines, i)
            blocks.append(("list", items))
            continue
        if "|" in line and i + 1 < n and _TABLE_SEP.match(lines[i + 1]):
            header = _split_row(line)
            aligns = [_align(c) for c in _split_row(lines[i + 1])]
            rows = []
            i += 2
            while i < n and "|" in lines[i] and lines[i].strip():
                rows.append(_split_row(lines[i]))
                i += 1
            blocks.append(("table", header, rows, aligns))
            continue
        # paragraph (possibly setext heading)
        para = [line.strip()]
        i += 1
        while i < n and lines[i].strip():
            sm = _SETEXT.match(lines[i])
            if sm and len(para) >= 1:
                level = 1 if sm.group(1)[0] == "=" else 2
                blocks.append(("heading", level, " ".join(para)))
                para = None
                i += 1
                break
            if (_HEADING.match(lines[i]) or _FENCE.match(lines[i]) or _QUOTE.match(lines[i])
                    or _HR.match(lines[i]) or _LIST.match(lines[i])):
                break
            para.append(lines[i].strip())
            i += 1
        if para:
            text_ = "\n".join(para)
            im = _IMAGE_ONLY.match(text_)
            if im:
                blocks.append(("image", im.group(2), im.group(1)))
            else:
                blocks.append(("para", text_))
    return blocks


def _parse_list(lines, i):
    """Parse a (possibly nested) list starting at lines[i]."""
    items = []  # (ordered, number, checked, text, children_blocks)
    base = len(_LIST.match(lines[i]).group(1))
    n = len(lines)
    while i < n:
        m = _LIST.match(lines[i])
        if not m or len(m.group(1)) < base:
            if not lines[i].strip():
                # blank line: continue list only if next line is a list item at our level
                if i + 1 < n and _LIST.match(lines[i + 1]) and len(_LIST.match(lines[i + 1]).group(1)) >= base:
                    i += 1
                    continue
            break
        indent = len(m.group(1))
        if indent > base:
            # nested list belongs to previous item
            sub, i = _parse_list(lines, i)
            if items:
                items[-1][4].append(("list", sub))
            continue
        marker = m.group(2)
        ordered = marker[0].isdigit()
        number = int(marker[:-1]) if ordered else 0
        text = m.group(3)
        checked = None
        tm = re.match(r"^\[([ xX])\]\s+(.*)$", text)
        if tm:
            checked = tm.group(1) != " "
            text = tm.group(2)
        i += 1
        # lazy continuation lines
        while i < n and lines[i].strip() and not _LIST.match(lines[i]) and lines[i].startswith(" " * (indent + 2)):
            text += " " + lines[i].strip()
            i += 1
        items.append((ordered, number, checked, text, []))
    return items, i


def _split_row(line):
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|") and not line.endswith("\\|"):
        line = line[:-1]
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", line)]


def _align(cell):
    cell = cell.strip()
    if cell.startswith(":") and cell.endswith(":"):
        return 0.5
    if cell.endswith(":"):
        return 1.0
    return 0.0


# ---------------------------------------------------------------- inline

_INLINE = re.compile(
    r"(?P<code>`+)(?P<codetext>.+?)(?P=code)"
    r"|!\[(?P<imgalt>[^\]]*)\]\((?P<imgsrc>[^)\s]+)(?:\s+\"[^\"]*\")?\)"
    r"|\[(?P<ltext>[^\]]+)\]\((?P<lhref>[^)\s]+)(?:\s+\"[^\"]*\")?\)"
    r"|<(?P<auto>(?:https?|ftp|mailto):[^>\s]+)>"
    r"|(?P<bare>https?://[^\s<>()]+[^\s<>().,;:!?'\"])"
    r"|(?P<strong>\*\*|__)(?P<strongtext>.+?)(?P=strong)"
    r"|(?<![\w*])(?P<em>[*_])(?P<emtext>[^\s*_](?:.*?[^\s])?)(?P=em)(?![\w*])"
    r"|~~(?P<strike>.+?)~~"
    r"|<br\s*/?>"
    r"|<[^>]+>"
)


def inline_markup(text):
    """Convert inline markdown to Pango markup."""
    out = []
    pos = 0
    for m in _INLINE.finditer(text):
        out.append(_esc(text[pos:m.start()]))
        pos = m.end()
        g = m.groupdict()
        if g["code"]:
            out.append(f"<tt><span background='#8882'> {_esc(g['codetext'])} </span></tt>")
        elif g["imgsrc"] is not None:
            alt = g["imgalt"] or os.path.basename(g["imgsrc"])
            out.append(f"<a href='{_attr(g['imgsrc'])}'>[{_esc(alt)}]</a>")
        elif g["ltext"] is not None:
            out.append(f"<a href='{_attr(g['lhref'])}'>{inline_markup(g['ltext'])}</a>")
        elif g["auto"]:
            out.append(f"<a href='{_attr(g['auto'])}'>{_esc(g['auto'])}</a>")
        elif g["bare"]:
            out.append(f"<a href='{_attr(g['bare'])}'>{_esc(g['bare'])}</a>")
        elif g["strong"]:
            out.append(f"<b>{inline_markup(g['strongtext'])}</b>")
        elif g["em"]:
            out.append(f"<i>{inline_markup(g['emtext'])}</i>")
        elif g["strike"] is not None:
            out.append(f"<s>{inline_markup(g['strike'])}</s>")
        elif m.group(0).lower().startswith("<br"):
            out.append("\n")
        else:
            pass  # strip other raw HTML tags
    out.append(_esc(text[pos:]))
    return "".join(out)


def _esc(s):
    s = re.sub(r"\\([\\`*_{}\[\]()#+\-.!|~>])", r"\1", s)
    return GLib.markup_escape_text(html.unescape(s))


def _attr(s):
    return GLib.markup_escape_text(s).replace("'", "&apos;")


# ---------------------------------------------------------------- widgets

class MarkdownView(Gtk.Box):
    """Renders markdown text. `base_dir` is a Gio.File used for relative links/images.

    on_link(uri_or_gfile) is called when a link is clicked; the "#section" part of a
    local link, if any, is in MarkdownView.last_fragment while it runs.
    """

    last_fragment = None

    def __init__(self, on_link=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.add_css_class("markdown")
        self.on_link = on_link
        self.base_dir = None
        self._anchors = {}

    def set_markdown(self, text, base_dir=None):
        self.base_dir = base_dir
        self._anchors = {}
        child = self.get_first_child()
        while child:
            nxt = child.get_next_sibling()
            self.remove(child)
            child = nxt
        try:
            blocks = parse_blocks(text)
        except Exception:  # never let a bad readme break the listing
            blocks = [("code", text, "")]
        for block in blocks:
            w = self._render(block)
            if w is not None:
                self.append(w)

    # -- block renderers
    def _render(self, block, depth=0):
        kind = block[0]
        if kind == "heading":
            lbl = self._label(inline_markup(block[2]))
            lbl.add_css_class({1: "title-1", 2: "title-2", 3: "title-3", 4: "title-4"}.get(block[1], "heading"))
            lbl.add_css_class("md-heading")
            slug = base = slugify(block[2])
            n = 1
            while slug in self._anchors:  # duplicates get -1, -2… like GitHub
                slug = f"{base}-{n}"
                n += 1
            self._anchors[slug] = lbl
            if block[1] <= 2:
                box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
                box.append(lbl)
                box.append(Gtk.Separator())
                return box
            return lbl
        if kind == "para":
            return self._label(inline_markup(block[1]))
        if kind == "hr":
            sep = Gtk.Separator()
            sep.set_margin_top(4)
            sep.set_margin_bottom(4)
            return sep
        if kind == "code":
            lbl = Gtk.Label(label=block[1], xalign=0, selectable=True)
            lbl.add_css_class("monospace")
            sw = Gtk.ScrolledWindow(vscrollbar_policy=Gtk.PolicyType.NEVER,
                                    hscrollbar_policy=Gtk.PolicyType.AUTOMATIC)
            sw.set_propagate_natural_height(True)
            sw.set_child(lbl)
            sw.add_css_class("md-code")
            return sw
        if kind == "quote":
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            box.add_css_class("md-quote")
            for b in block[1]:
                w = self._render(b, depth)
                if w is not None:
                    box.append(w)
            return box
        if kind == "callout":
            css, icon, default_title = CALLOUTS[block[1]]
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            box.add_css_class("md-callout")
            box.add_css_class(f"md-callout-{css}")
            head = Gtk.Box(spacing=6)
            head.add_css_class("md-callout-title")
            head.append(Gtk.Image(icon_name=icon))
            title = self._label(f"<b>{inline_markup(block[2]) if block[2] else default_title}</b>")
            title.set_hexpand(True)
            head.append(title)
            box.append(head)
            for b in block[3]:
                w = self._render(b, depth)
                if w is not None:
                    box.append(w)
            return box
        if kind == "list":
            return self._render_list(block[1], depth)
        if kind == "table":
            return self._render_table(*block[1:])
        if kind == "image":
            return self._render_image(block[1], block[2])
        return None

    def _render_list(self, items, depth):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        box.set_margin_start(6 if depth == 0 else 18)
        counter = None
        for ordered, number, checked, text, children in items:
            row = Gtk.Box(spacing=6)
            if checked is not None:
                bullet = Gtk.Label(label="☑" if checked else "☐")
            elif ordered:
                counter = number if counter is None else counter + 1
                bullet = Gtk.Label(label=f"{counter}.")
            else:
                bullet = Gtk.Label(label=("•", "◦", "▪")[depth % 3])
            bullet.set_valign(Gtk.Align.START)
            bullet.add_css_class("dim-label")
            row.append(bullet)
            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, hexpand=True)
            col.append(self._label(inline_markup(text)))
            for child in children:
                w = self._render(child, depth + 1)
                if w is not None:
                    col.append(w)
            row.append(col)
            box.append(row)
        return box

    def _render_table(self, header, rows, aligns):
        grid = Gtk.Grid(column_spacing=18, row_spacing=4)
        grid.add_css_class("md-table")
        for c, cell in enumerate(header):
            lbl = self._label(f"<b>{inline_markup(cell)}</b>")
            lbl.set_wrap(False)  # the table scrolls sideways; wrapped cells are measured far too tall
            lbl.set_xalign(aligns[c] if c < len(aligns) else 0)
            grid.attach(lbl, c, 0, 1, 1)
        grid.attach(Gtk.Separator(), 0, 1, max(1, len(header)), 1)
        for r, row in enumerate(rows):
            for c, cell in enumerate(row[: len(header)]):
                lbl = self._label(inline_markup(cell))
                lbl.set_wrap(False)
                lbl.set_xalign(aligns[c] if c < len(aligns) else 0)
                grid.attach(lbl, c, r + 2, 1, 1)
        sw = Gtk.ScrolledWindow(vscrollbar_policy=Gtk.PolicyType.NEVER)
        sw.set_propagate_natural_height(True)
        sw.set_child(grid)
        return sw

    def _render_image(self, src, alt):
        gfile = self._resolve(src)
        if gfile is None or gfile.get_uri_scheme() in ("http", "https"):
            # remote images are not fetched (privacy); show as a link
            return self._label(f"<a href='{_attr(src)}'>[{_esc(alt or src)}]</a>")
        pic = Gtk.Picture()
        pic.set_can_shrink(True)
        pic.set_content_fit(Gtk.ContentFit.SCALE_DOWN)
        pic.set_halign(Gtk.Align.START)
        pic.set_alternative_text(alt)
        try:
            from gi.repository import Gdk
            tex = Gdk.Texture.new_from_file(gfile)
            pic.set_paintable(tex)
            h = min(tex.get_height(), 360)
            pic.set_size_request(-1, h)
        except GLib.Error:
            return self._label(f"<i>[{_esc(alt or src)}]</i>")
        return pic

    # -- helpers
    def _label(self, markup):
        lbl = Gtk.Label(xalign=0, wrap=True, selectable=True)
        lbl.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        try:
            lbl.set_markup(markup)
        except Exception:
            lbl.set_text(re.sub(r"<[^>]+>", "", markup))
        lbl.connect("activate-link", self._on_activate_link)
        return lbl

    def _resolve(self, href):
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", href):
            return Gio.File.new_for_uri(href)
        href = href.split("#", 1)[0]
        if not href:
            return None
        href = GLib.uri_unescape_string(href, None) or href
        if href.startswith("/") or self.base_dir is None:
            return Gio.File.new_for_path(href)
        return self.base_dir.resolve_relative_path(href)

    def scroll_to_anchor(self, fragment):
        """Scroll the enclosing ScrolledWindow so the heading `fragment` is at the top."""
        widget = self._anchors.get(GLib.uri_unescape_string(fragment, None) or fragment) \
            or self._anchors.get(slugify(fragment))
        sw = self.get_ancestor(Gtk.ScrolledWindow)
        if widget is None or sw is None:
            return False
        ok, pt = widget.compute_point(sw.get_child(), Graphene.Point())
        if ok:
            sw.get_vadjustment().set_value(max(0, pt.y - 8))
        return ok

    def _on_activate_link(self, label, uri):
        if uri.startswith("#"):
            self.scroll_to_anchor(uri[1:])
            return True
        if self.on_link is None:
            return False
        MarkdownView.last_fragment = uri.split("#", 1)[1] if "#" in uri and "://" not in uri else None
        if uri.startswith(("http://", "https://", "mailto:", "ftp://")):
            self.on_link(uri)
            return True
        target = self._resolve(uri)
        if target is not None:
            self.on_link(target)
        return True

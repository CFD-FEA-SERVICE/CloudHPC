"""
accordion.py  —  type="accordion"

One collapsible section per item of a list; every section shows the same
fields, declared as children of the accordion element in the GUIsetup file.

    <patch type="accordion" list="attachments">
        <type type="dropdown">wall<option type="string">wall</option>
                                  <option type="string">patch</option></type>
        <refLevel type="int">2</refLevel>
    </patch>

list="attachments": one section per file selected in the type="file" fields
(file name without extension), refreshed whenever files are added/removed.

Data (data_instance.all_data[...]["data"][<accordion name>]):
    {"__accordion__": True, "items": {<item>: {<field>: <value as text>}}}

Export (one element per item, like a multiple; <accordion> instead of <multi>):
    <inlet>
      <accordion>patch</accordion>
      <type>patch</type>
      <refLevel>2</refLevel>
    </inlet>

Reopen: elements that contain an <accordion> child are read back into the
accordion named by that child.
"""

import os, re
from collections import OrderedDict

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QGridLayout, QLabel, QLineEdit, QComboBox,
    QPushButton, QFrame,
)
from PySide6.QtCore import Qt

from data_singleton import DataSingleton

data_instance = DataSingleton.get_instance()

ACCORDION_KEY = "__accordion__"
SUPPORTED_LISTS = ("attachments",)
SUPPORTED_FIELD_TYPES = ("int", "float", "string", "dropdown")

# accordion name -> {"list": str, "fields": [field dict], "path": (tab, sub or None)}
_meta = OrderedDict()
# accordion name -> function that redraws the widget from the data
_refreshers = OrderedDict()

_VALID_TAG = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\-]*$")


# ── Setup file ────────────────────────────────────────────────────────────────
def parse_accordion_fields(XML_representation, index):
    """Fields declared under the accordion at XML_representation[index].
    Returns (fields, first index after the accordion block)."""
    acc_indent = XML_representation[index]["indent"]
    fields = []
    j = index + 1
    while j < len(XML_representation) and XML_representation[j]["indent"] > acc_indent:
        el = XML_representation[j]
        if el["indent"] == acc_indent + 1 and el["name"] != "option":
            if el["type"] not in SUPPORTED_FIELD_TYPES:
                print(f"accordion {XML_representation[index]['name']}: field "
                      f"{el['name']} of type {el['type']} not supported, skipped")
            else:
                f = {"name": el["name"], "type": el["type"],
                     "default": "" if el["default"] is None else str(el["default"]).strip(),
                     "options": []}
                k = j + 1
                while (k < len(XML_representation)
                       and XML_representation[k]["indent"] > el["indent"]):
                    if XML_representation[k]["name"] == "option":
                        f["options"].append(str(XML_representation[k]["default"]).strip())
                    k += 1
                fields.append(f)
        j += 1
    return fields, j


# ── List sources ──────────────────────────────────────────────────────────────
def _walk_frames(frames):
    for frame_val in frames.values():
        if isinstance(frame_val, dict):
            yield frame_val
            yield from _walk_frames(frame_val.get("sub_frames", {}))


def list_items(source, all_data=None):
    """Current items of a list source, in order, without duplicates."""
    all_data = data_instance.all_data if all_data is None else all_data
    names = []
    if source == "attachments":
        for frame_val in _walk_frames(all_data):
            files = frame_val.get("data", {}).get("file")
            if isinstance(files, dict):
                for fp in files:
                    stem = os.path.splitext(os.path.basename(str(fp)))[0]
                    if stem and stem not in names:
                        names.append(stem)
    return names


# ── Data access ───────────────────────────────────────────────────────────────
def _frame_data(path, all_data=None):
    all_data = data_instance.all_data if all_data is None else all_data
    tab, sub = path
    node = all_data.setdefault(tab, {"sub_frames": {}, "data": {}})
    if sub:
        node = node.setdefault("sub_frames", {}).setdefault(sub, {"sub_frames": {}, "data": {}})
    return node.setdefault("data", {})


def _store(name):
    data = _frame_data(_meta[name]["path"])
    st = data.get(name)
    if not isinstance(st, dict) or not st.get(ACCORDION_KEY):
        st = {ACCORDION_KEY: True, "items": OrderedDict()}
        data[name] = st
    st.setdefault("items", OrderedDict())
    return st


def sync_items(name):
    """Items follow the list source: new items get the defaults, removed
    items are dropped, values of the others are kept."""
    meta = _meta[name]
    st = _store(name)
    old = st["items"]
    new = OrderedDict()
    for item in list_items(meta["list"]):
        vals = OrderedDict((f["name"], f["default"]) for f in meta["fields"])
        if isinstance(old.get(item), dict):
            for k, v in old[item].items():
                if k in vals and v is not None:
                    vals[k] = str(v)
        new[item] = vals
    st["items"] = new
    return new


def _value_ok(ftype, text):
    try:
        if ftype == "int":
            int(text)
        elif ftype == "float":
            float(text)
    except (TypeError, ValueError):
        return False
    return True


# ── Widget ────────────────────────────────────────────────────────────────────
def handle_accordion(frame, sub_frame, element, fields, row_num):
    name = element["name"]
    source = element.get("list") or "attachments"
    if source not in SUPPORTED_LISTS:
        print(f"accordion {name}: list='{source}' not supported, using attachments")
        source = "attachments"
    path = (frame.frame_name, sub_frame.frame_name if sub_frame else None)
    _meta[name] = {"list": source, "fields": fields, "path": path}
    _store(name)

    active = sub_frame if sub_frame else frame
    box = QFrame()
    box.setObjectName("accordionBox")
    box.setStyleSheet("#accordionBox { border: 1px solid #5588cc; }")
    outer = QVBoxLayout(box)
    outer.setContentsMargins(4, 4, 4, 4)
    outer.setSpacing(2)
    title = QLabel(f"<b>{name}</b>  —  one entry per {'imported file' if source == 'attachments' else 'item'}")
    outer.addWidget(title)
    body = QWidget()
    body_l = QVBoxLayout(body)
    body_l.setContentsMargins(0, 0, 0, 0)
    body_l.setSpacing(2)
    outer.addWidget(body)
    active.grid_layout().addWidget(box, row_num, 0, 1, 4)

    expanded = {}   # item -> bool, kept across refreshes

    def _clear():
        while body_l.count():
            it = body_l.takeAt(0)
            w = it.widget()
            if w:
                w.setParent(None)
                w.deleteLater()

    def refresh():
        _clear()
        items = sync_items(name)
        if not items:
            hint = QLabel("No files imported yet." if source == "attachments" else "Empty list.")
            hint.setStyleSheet("color: gray;")
            body_l.addWidget(hint)
            return
        for item, vals in items.items():
            header = QPushButton()
            header.setCheckable(True)
            header.setChecked(expanded.get(item, False))
            header.setStyleSheet("text-align: left; padding: 3px;")
            bad_name = not _VALID_TAG.match(item)

            def _header_text(it=item, open_=None, bad=bad_name):
                o = expanded.get(it, False) if open_ is None else open_
                t = ("▼ " if o else "▶ ") + it
                return t + ("   (name not valid as XML tag: rename the file)" if bad else "")
            header.setText(_header_text())
            if bad_name:
                header.setStyleSheet("text-align: left; padding: 3px; color: red;")

            content = QWidget()
            grid = QGridLayout(content)
            grid.setContentsMargins(18, 2, 2, 6)
            for r, f in enumerate(_meta[name]["fields"]):
                grid.addWidget(QLabel(f["name"]), r, 0)
                cur = vals.get(f["name"], f["default"])
                if f["type"] == "dropdown":
                    w = QComboBox()
                    opts = list(f["options"]) or [f["default"]]
                    if cur not in opts:
                        opts.append(cur)
                    w.addItems(opts)
                    w.setCurrentText(cur)

                    def _dd(text, it=item, fn=f["name"]):
                        _store(name)["items"][it][fn] = text
                    w.currentTextChanged.connect(_dd)
                else:
                    w = QLineEdit(cur)

                    def _le(text, it=item, fn=f["name"], ft=f["type"], le=w):
                        _store(name)["items"][it][fn] = text
                        le.setStyleSheet("" if _value_ok(ft, text) else "background:#ffd0d0;")
                    w.textChanged.connect(_le)
                    if not _value_ok(f["type"], cur):
                        w.setStyleSheet("background:#ffd0d0;")
                grid.addWidget(w, r, 1)
            content.setVisible(expanded.get(item, False))

            def _toggle(checked, it=item, c=content, h=header, ht=_header_text):
                expanded[it] = checked
                c.setVisible(checked)
                h.setText(ht(it, checked))
            header.toggled.connect(_toggle)

            body_l.addWidget(header)
            body_l.addWidget(content)

    _refreshers[name] = refresh
    element["widget"] = {"field": box, "label": title}
    refresh()
    return row_num


def refresh_all():
    for fn in list(_refreshers.values()):
        try:
            fn()
        except Exception as e:
            print(f"accordion refresh error: {e}")


# ── Checks / export / reopen ──────────────────────────────────────────────────
def export_violations():
    """Problems that would make the exported XML invalid."""
    out = []
    for name, meta in _meta.items():
        for item in list_items(meta["list"]):
            if not _VALID_TAG.match(item):
                out.append(f"{name}: '{item}' is not a valid XML tag name "
                           f"(use letters, digits, '_', '-', '.'; no spaces; "
                           f"not starting with a digit)")
    return out


def expand_for_export(frames):
    """In a deep copy of all_data: replace each accordion entry with one
    element per item: <item><accordion>name</accordion><field>..</field></item>."""
    for frame_val in _walk_frames(frames):
        data = frame_val.get("data")
        if not isinstance(data, dict):
            continue
        for key in [k for k, v in data.items() if isinstance(v, dict) and v.get(ACCORDION_KEY)]:
            st = data.pop(key)
            meta = _meta.get(key)
            stored = st.get("items", {})
            items = list_items(meta["list"]) if meta else list(stored.keys())
            for item in items:
                el = OrderedDict([("accordion", key)])
                if meta:
                    for f in meta["fields"]:
                        el[f["name"]] = f["default"]
                for k, v in (stored.get(item) or {}).items():
                    if meta is None or k in el:
                        el[k] = v
                data[item] = el
    return frames


def is_accordion_element(node):
    return any(c.nodeType == 1 and c.nodeName == "accordion" for c in node.childNodes)


def read_accordion_element(node, sub_data_data):
    """Put a reopened <item><accordion>name</accordion>...</item> element
    back into sub_data_data[name]["items"][item]."""
    acc_name, vals = None, OrderedDict()
    for c in node.childNodes:
        if c.nodeType != 1:
            continue
        text = c.firstChild.nodeValue.strip() if (c.firstChild and c.firstChild.nodeValue) else ""
        if c.nodeName == "accordion":
            acc_name = text
        else:
            vals[c.nodeName] = text
    if not acc_name:
        return
    st = sub_data_data.setdefault(acc_name, {ACCORDION_KEY: True, "items": OrderedDict()})
    st["items"][node.nodeName] = vals

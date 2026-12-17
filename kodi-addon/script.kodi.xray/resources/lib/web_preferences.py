"""Kodi settings exposed by the service. All writes are explicitly allowlisted."""
import secrets
from xml.etree import ElementTree

# A newly introduced Kodi setting must never automatically gain a web write path.
PREFERENCES = set("""
    auto_pause pause_debounce_ms frame_source shortcut_keys info_first person_page person_page_local
    panel_style panel_opacity colours show_character show_portrait show_crew show_score
    match_details_show match_score face_outlines show_unknown
""".split())
LABELS = {"key_name", "style_button_name", "score_button_name"}
PRIVATE = {"tmdb_token", "engine_path", "backend_url"}
LOCAL = {"assign_key", "assign_style_button", "assign_score_button"}
RESTRICTED = set("""
    timeout engine_port debug_logging auto_update_engine cache_device_mb cache_server_mb engine_mode
    clear_data download_engine remove_engine diagnostics test_connection manage_servers
""".split())


# Owner 2026-12-17: the Web UI is turned on and off only in Kodi, so a phone can't lock itself out.
KODI_ONLY = {"web_ui"}


class Conflict(Exception):
    pass


def parse_schema(path):
    fields = {}
    for section in ElementTree.parse(path).iter("category"):
        for element in section.iter("setting"):
            key = element.get("id")
            if int(element.findtext("level", "0")) >= 4 or key in KODI_ONLY:
                continue
            roles = [name for name, group in (
                ("preference", PREFERENCES), ("label", LABELS), ("private", PRIVATE),
                ("local", LOCAL), ("restricted", RESTRICTED)) if key in group]
            if len(roles) != 1 or key in fields:
                raise ValueError("Missing or ambiguous policy")
            deps = element.findall("./dependencies/dependency")
            if any(d.get("type") != "visible" for d in deps):
                raise ValueError("Unsupported dependency")
            fields[key] = {
                "section": section.get("id"), "label": int(element.get("label")),
                "role": roles[0], "type": element.get("type"),
                "when": {d.get("setting"): d.text for d in deps},
                "options": {opt.text: int(opt.get("label")) for opt in element.findall("./constraints/options/option")},
                "min": int(element.findtext("./constraints/minimum", "0")),
                "max": int(element.findtext("./constraints/maximum", "2147483647")),
                "step": int(element.findtext("./constraints/step", "1")),
                # 1.4.3 (review D-15): Kodi's Advanced settings level, shown as such in the Web UI.
                "advanced": int(element.findtext("level", "0")) >= 2,
            }
    return fields


def valid(field, value):
    if type(value) is not str:
        return False
    if field["type"] == "boolean":
        return value in ("true", "false")
    if field["type"] == "integer":
        if not 1 <= len(value) <= 10 or not value.isascii() or not value.isdecimal():
            return False
        n = int(value)
        return (str(n) == value and field["min"] <= n <= field["max"]
                and (n - field["min"]) % field["step"] == 0)
    return field["type"] == "string" and value in field["options"]


class Preferences:
    """Only called by the serialized service loop. Revision is a concurrency check, not authorization."""

    def __init__(self, schema, addon):
        self.fields = schema
        self.addon = addon
        self._last = None
        self.revision = None

    def read(self):
        addon = self.addon()
        current = {k: addon.getSetting(k) for k, v in self.fields.items() if v["type"] != "action"}
        if current != self._last:
            self._last = current
            self.revision = secrets.token_hex(16)
        rows = {}
        for key, field in self.fields.items():
            row = dict(field, visible=all(current.get(k) == v for k, v in field["when"].items()))
            value = current.get(key)
            if field["role"] == "private":
                row["configured"] = bool(value and value != "__not_configured__")
            elif field["role"] == "label" or valid(field, value):
                row["value"] = value
            rows[key] = row
        return {"revision": self.revision, "controls": rows}

    def save_one(self, revision, key, value):
        snapshot = self.read()
        if revision != snapshot["revision"]:
            raise Conflict()
        field = snapshot["controls"].get(key)
        if not field or field["role"] != "preference" or not field["visible"] or not valid(field, value):
            raise ValueError("Denied setting")
        if field.get("value") == value:
            return snapshot
        self.addon().setSetting(key, value)
        committed = self.read()
        if committed["controls"][key].get("value") != value:
            raise IOError("Setting not saved")
        return committed

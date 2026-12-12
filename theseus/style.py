"""theseus's look ("Workshop"), shared by every page it makes: the drop page (`theseus app`), the
report, and the 3D view. Light drafting paper, ink-navy text, one orange accent, and numbers and
file names in a monospace font, so it reads as a precise engineering tool.

Each page puts BASE_CSS in its <style> and LOGO_SVG/HEADER in its top bar; colours used in
code (three.js) come from COLOURS, so nothing drifts apart.
"""

from __future__ import annotations

import base64

COLOURS = {
    "paper": "#F6F4EE",      # page background
    "sheet": "#FFFDF8",      # cards, panels, drop zones
    "grid": "#E8E4D8",       # the faint drafting grid
    "ink": "#1B2433",        # text, primary buttons
    "muted": "#5E6675",      # supporting text
    "line": "#D9D4C6",       # borders
    "accent": "#E8762C",     # the one orange: the new version, focus, progress
    "accent_ink": "#8A3B0E",  # text on accent_bg
    "accent_bg": "#FBE3D0",
    "link": "#1F5FBF",
}

DARK = {
    "paper": "#14171C", "sheet": "#1B1F26", "grid": "#1E232B", "ink": "#E6E8EC", "muted": "#9AA3B0",
    "line": "#2E343E", "accent": "#F0883E", "accent_ink": "#F7C59F", "accent_bg": "#3A2414", "link": "#86B4FF",
}

# The two overlapping blocks: the old version (ink) and the new one (orange). Colours come from the
# page's theme; the favicon (no page around it) uses the light ones.
_LOGO = ('<svg {attrs} viewBox="0 0 32 32" width="{size}" height="{size}" aria-hidden="true">'
         '<rect x="2" y="2" width="20" height="20" rx="4" {old}/>'
         '<rect x="11" y="11" width="19" height="19" rx="4" {new} stroke-width="2"/></svg>')
LOGO_SVG = _LOGO.format(attrs='class="logo"', size=24, old='style="fill:var(--logo-old)"',
                        new='style="fill:var(--accent);stroke:var(--paper)"')

FAVICON = ('<link rel="icon" href="data:image/svg+xml;base64,'
           + base64.b64encode(_LOGO.format(
               attrs='xmlns="http://www.w3.org/2000/svg"', size=32, old=f'fill="{COLOURS["ink"]}"',
               new=f'fill="{COLOURS["accent"]}" stroke="{COLOURS["paper"]}"').encode()).decode()
           + '">')

MONO = 'ui-monospace, "Cascadia Mono", "SF Mono", Menlo, Consolas, monospace'
SANS = 'system-ui, -apple-system, "Segoe UI", Roboto, sans-serif'


def _vars(c: dict, logo_old: str, btn_hover: str, sheet2: str, over: str, dash: str) -> str:
    return (f"--paper:{c['paper']}; --sheet:{c['sheet']}; --grid:{c['grid']}; --ink:{c['ink']}; --muted:{c['muted']}; "
            f"--line:{c['line']}; --accent:{c['accent']}; --accent-ink:{c['accent_ink']}; --accent-bg:{c['accent_bg']}; "
            f"--link:{c['link']}; --logo-old:{logo_old}; --btn-hover:{btn_hover}; --sheet2:{sheet2}; "
            f"--drop-over:{over}; --dash:{dash};")


# The cutting-mat grid: hairlines every 20 px, a slightly stronger line every 5th (100 px).
_LIGHT_VARS = (_vars(COLOURS, COLOURS["ink"], "#2B3850", "#FBF9F3", "#FFF6EE", "#A9B0BC")
               + " --grid-minor:rgba(27,36,51,0.055); --grid-major:rgba(27,36,51,0.11); color-scheme: light;")
_DARK_VARS = (_vars(DARK, "#8792A3", "#FFFFFF", "#20252D", "#2A2118", "#4A525E")
              + " --grid-minor:rgba(255,255,255,0.045); --grid-major:rgba(255,255,255,0.10); color-scheme: dark;")

MAT = ("background-color:var(--paper);"
       "background-image:linear-gradient(var(--grid-major) 1px, transparent 1px),"
       "linear-gradient(90deg, var(--grid-major) 1px, transparent 1px),"
       "linear-gradient(var(--grid-minor) 1px, transparent 1px),"
       "linear-gradient(90deg, var(--grid-minor) 1px, transparent 1px);"
       "background-size:100px 100px, 100px 100px, 20px 20px, 20px 20px;"
       "background-position:-1px -1px, -1px -1px, -1px -1px, -1px -1px;")

BASE_CSS = f"""
:root {{ {_LIGHT_VARS} --mono:{MONO};
  --changed:#B4540E; --moved:#6D3FC0; --new:#2F7A3B; --deleted:#B3261E; --micro:#1F5FBF; --same:#6B7280; }}
:root[data-theme="dark"] {{ {_DARK_VARS} }}
@media (prefers-color-scheme: dark) {{ :root:not([data-theme="light"]) {{ {_DARK_VARS} }} }}
* {{ box-sizing:border-box; }}
body {{ margin:0; color:var(--ink); font:15px/1.55 {SANS}; {MAT} background-attachment:fixed; }}
.mat {{ {MAT} }}
a {{ color:var(--link); }}
code, .mono {{ font-family:var(--mono); font-size:0.92em; }}
.topbar {{ display:flex; align-items:center; gap:12px; padding:12px 0 18px; }}
.topbar .meta {{ margin-left:auto; color:var(--muted); font:12px var(--mono); }}
.brand {{ display:inline-flex; flex-direction:column; align-items:center; gap:3px; color:var(--ink); text-decoration:none; }}
/* the logo sits on a white tile in both themes; inside it the blocks keep their light colours */
.brand .tile {{ display:inline-flex; align-items:center; justify-content:center; width:38px; height:38px;
  background:#FFFFFF; border:1px solid var(--line); border-radius:9px; box-shadow:0 1px 2px rgba(0,0,0,0.12);
  --logo-old:{COLOURS["ink"]}; --paper:#FFFFFF; --accent:{COLOURS["accent"]}; }}
.brand .logo {{ width:26px; height:26px; }}
.brand .word {{ font:500 12px/1 {SANS}; letter-spacing:0.3px; }}
.brand.small .tile {{ width:28px; height:28px; border-radius:7px; }} .brand.small .logo {{ width:19px; height:19px; }} .brand.small .word {{ font-size:10px; }}
.logo {{ flex:none; display:block; }}
.theme {{ flex:none; width:32px; height:32px; display:grid; place-items:center; border-radius:8px; cursor:pointer;
  border:1px solid var(--line); background:var(--sheet); color:var(--ink); padding:0; }}
.theme:hover {{ border-color:var(--ink); }}
.btn {{ display:inline-block; font:inherit; font-weight:600; padding:9px 18px; border-radius:8px; border:1px solid var(--ink);
  background:var(--ink); color:var(--sheet); text-decoration:none; cursor:pointer; }}
.btn:hover {{ background:var(--btn-hover); }}
.btn.ghost {{ background:var(--sheet); color:var(--ink); border-color:var(--line); }}
.btn.ghost:hover {{ border-color:var(--ink); }}
.btn:disabled {{ opacity:.4; cursor:default; }}
.chip {{ display:inline-block; font:600 12px/1.6 {SANS}; padding:1px 8px; border-radius:5px; color:#fff; background:var(--same);
  vertical-align:1px; white-space:nowrap; }}
.chip.changed, .chip.mirrored {{ background:var(--changed); }} .chip.moved {{ background:var(--moved); }}
.chip.new {{ background:var(--new); }} .chip.deleted {{ background:var(--deleted); }} .chip.micro {{ background:var(--micro); }}
.chip.count {{ background:var(--accent-bg); color:var(--accent-ink); }}
.card {{ background:var(--sheet); border:1px solid var(--line); border-radius:10px; }}
footer {{ color:var(--muted); font-size:13px; }}
"""

# In <head>, before the page draws: the theme chosen with the toggle (else the computer's setting).
THEME_SCRIPT = """<script>
(function () {
  try { var t = localStorage.getItem("theseus-theme"); if (t) document.documentElement.dataset.theme = t; } catch (e) {}
  window.theseusToggleTheme = function () {
    var root = document.documentElement, dark = root.dataset.theme ? root.dataset.theme === "dark"
      : matchMedia("(prefers-color-scheme: dark)").matches;
    root.dataset.theme = dark ? "light" : "dark";
    try { localStorage.setItem("theseus-theme", root.dataset.theme); } catch (e) {}
    window.dispatchEvent(new Event("theseus-theme"));
  };
})();
</script>"""

# A half-filled circle: the usual light/dark switch.
THEME_BUTTON = ('<button class="theme" type="button" onclick="theseusToggleTheme()" title="Light or dark" '
                'aria-label="Switch between light and dark">'
                '<svg viewBox="0 0 20 20" width="16" height="16" aria-hidden="true">'
                '<circle cx="10" cy="10" r="7.5" fill="none" stroke="currentColor" stroke-width="1.6"/>'
                '<path d="M10 2.5a7.5 7.5 0 0 1 0 15z" fill="currentColor"/></svg></button>')


def brand(small: bool = False) -> str:
    """The logo with the word Theseus under it."""
    return f'<span class="brand{" small" if small else ""}"><span class="tile">{LOGO_SVG}</span><span class="word">Theseus</span></span>'


def header(meta: str = "") -> str:
    """The top bar: the logo and name, a small monospace note (version, file), the theme switch."""
    return (f'<header class="topbar">{brand()}'
            + (f'<span class="meta">{meta}</span>' if meta else '<span class="meta"></span>')
            + THEME_BUTTON + "</header>")

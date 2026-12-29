"""Plain-English "Full report" for the Pixelation, Color and Fit to Template pages.

pixelation(info) / color(info) / fit(res) -> {summary, rows: [(label, value)], tables: [(title, headers, rows)]}
show(report, raw, key) draws it; the raw data stays behind a checkbox.
"""
import html


def _n(v, d=1):
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return str(v)
    t = f"{float(v):.{d}f}"
    return t.rstrip("0").rstrip(".") if "." in t else t


def _s(n, word):
    return f"{n:,} {word}{'' if n == 1 else 's'}"


def pixelation(info):
    f, sig, soft, t = info["findings"], info.get("signals"), info.get("softness"), info["thresholds"]
    warn, fail = _n(t["warn_ppi"]), _n(t["fail_ppi"])
    n = _s(len(f), "area")
    summary = {"OK": "Nothing low-res, blocky or blurry was found.",
               "REVIEW": f"{n} may be blocky or blurry. Someone should look at the crops and decide.",
               "WARN": f"{n} will print below {warn} ppi, so the art may look soft.",
               "FAIL": f"{n} will print too low-res. At least one is below {fail} ppi."}[info["result"]]
    rows = [("File type", {"layered-pdf": "Layered PDF. Each placed image was measured.",
                           "flattened-pdf": "Flattened PDF. The art is one image, so it was scanned for problems.",
                           "raster": "Image file. It was scanned for problems."}.get(info["mode"], info["mode"]))]
    if info.get("canvas_ppi"):
        rows.append(("Resolution at print size", f"{_n(info['canvas_ppi'])} ppi"))
    if sig:
        k = sig["block_areas"]
        rows.append(("Blocky pixels", f"{_s(k, 'area')} to look at" if k else "None found"))
    if soft:
        rows.append(("Overall sharpness", f"{'The art as a whole looks blurry' if soft['soft'] else 'Not blurry overall'} "
                                          f"({'under 1' if soft['share_soft'] < 0.01 else _n(soft['share_soft'] * 100, 0)}% of edges are soft)"))
    rows.append(("Limits used", f"Warn below {warn} ppi, fail below {fail} ppi"))
    why = {"block-scan": "Looks blocky", "softness": "Looks blurry", "placed-image": "Low-res image"}
    lvl = {"REVIEW": "Take a look", "WARN": "Low-res", "FAIL": "Too low-res"}
    tab = [(str(i), why.get(q["source"], q["source"]),
            f"about {_n(q['eff_ppi'])} ppi" if q.get("eff_ppi") and q["source"] != "placed-image" else
            f"{_n(q['eff_ppi'])} ppi" if q.get("eff_ppi") else f"edges {_n(q['edge_width_in'], 3)}\" wide" if q.get("edge_width_in") else "",
            f"{_n(q['w_in'])}\" x {_n(q['h_in'])}\"", f"{_n(q['x_in'])}\" from left, {_n(q['y_in'])}\" from top", lvl.get(q["level"], q["level"]))
           for i, q in enumerate(f, 1)]
    return dict(summary=summary, rows=rows,
                tables=[("Areas found", ("#", "Problem", "Looks like", "Area size", "Where", "What to do"), tab)] if tab else [])


def color(info):
    lv, bad = info["rgb_level"], info["pantone_issues"]
    summary = {"rgb": "This file uses RGB, so some colors will shift when printed.",
               "neutral_only": "Only black or gray text is RGB. It converts to black on its own.",
               "none": "No RGB colors were found."}[lv]
    if bad:
        summary += f" {_s(len(bad), 'Pantone color')} need{'s' if len(bad) == 1 else ''} a look."
    rows = [("Pages checked", _n(info["pages"])),
            ("Pages with RGB", ", ".join(map(str, info["pages_with_rgb"])) or "None"),
            ("RGB images", _n(info["rgb_images"]) if info["rgb_images"] else "None"),
            ("RGB colors in shapes and text", _n(info["rgb_nonneutral_ops"]) if info["rgb_nonneutral_ops"] else "None"),
            ("RGB gradients", _n(info["rgb_shadings"]) if info["rgb_shadings"] else "None")]
    st_ = {"ok": "Fine", "warn": "Needs a look", "info": "For your information"}
    cmyk = [s for s in info["spots"] if s["name"] in ("Cyan", "Magenta", "Yellow", "Black")]
    tab = [(s["name"], st_.get(s["status"], s["status"]), s["reason"]) for s in info["spots"] if s not in cmyk]
    return dict(summary=summary, rows=rows, tables=[("Spot colors", ("Color", "Result", "Why"), tab)] if tab else [])


def fit(res):
    pair = lambda p: f"{_n(p[0], 2)}\" x {_n(p[1], 2)}\""
    rows = []
    if res.get("src_in"):
        rows.append(("Customer's file", pair(res["src_in"])))
    if res.get("target_in"):
        rows.append(("Template", pair(res["target_in"])))
    if res.get("scale_pct") is not None:
        rows.append(("Scaling needed", f"+{_n(res['scale_pct'])}%"))
    if res.get("max_safe_pct") is not None:
        rows.append(("Most it can scale safely", f"+{_n(res['max_safe_pct'])}%"))
    if res.get("important_objects") is not None:
        rows.append(("Logos, text and images checked", _n(res["important_objects"])))
    if res.get("blocking_count"):
        rows.append(("Would leave the safe area", _s(res["blocking_count"], "object")))
    if res.get("crop_in") and max(res["crop_in"]) > 0.05:
        rows.append(("Trimmed off the edges", f"{_n(res['crop_in'][0], 2)}\" of width, {_n(res['crop_in'][1], 2)}\" of height"))
    if res.get("ppi_change_pct"):
        rows.append(("Image resolution", f"Drops about {_n(abs(res['ppi_change_pct']))}% when scaled up"))
    tab = [(str(b["kind"]).capitalize(), b.get("layer") or "", f"{_n(b['at_in'][0])}\" from left, {_n(b['at_in'][1])}\" from top")
           for b in res.get("blocking") or []]
    return dict(summary=res.get("reason", ""), rows=rows,
                tables=[("Objects in the way", ("Object", "Layer", "Where, after scaling"), tab)] if tab else [])


RICH = {"60% Cyan + 50% Magenta + 50% Yellow + 100% Black": "60/50/50/100", "75% Cyan + 75% Magenta + 75% Yellow + 100% Black": "75/75/75/100"}


def reprint(r, swaps=None):
    """Why a production file went wrong: {short, happened, looks, why, next} from reprint_check.check().

    swaps = the image-changing color swaps from the Callas profile (None = no profile given). Only what was
    measured is stated as fact; the cause stays "most likely" until the profile shows the same swap.
    """
    ev, rows = r.get("events") or [], r.get("rows") or []
    copied, empty = [e for e in ev if e["type"] == "copied"], [e for e in ev if e["type"] == "empty"]
    happened, looks, why = [], [], []
    if copied or empty:
        happened.append("These colors are inside a flattened image. Each ink in it is stored separately, like its own printing plate.")
    for e in copied:
        if e["sure"]:
            happened.append(f"In our production file, the {e['over']} plate was replaced with a copy of the {e['source']} plate. The original {e['over']} art is gone.")
            gone = any(e["over"] in x["Original"] and e["source"] not in x["Original"] and x["Production"] == "no ink" for x in rows)
            looks.append(f"Anything in {e['source']} now has {e['over']} printed on top of it, so the color comes out wrong.")
            looks.append(f"Anything in {e['over']} {'lost its ink and disappears' if gone else 'is missing or in the wrong place'}.")
        else:
            happened.append(f"In our production file, {e['source']} and {e['over']} became the same plate. They were different in the original.")
            looks.append(f"Anything using {e['source']} or {e['over']} prints in the wrong color or goes missing.")
    for e in empty:
        happened.append(f"The {e['ink']} plate has art in the original and is empty in our production file.")
        looks.append(f"Anything in {e['ink']} is missing.")
    black = next((RICH[x["Production"]] for x in rows if x["Original"] == "100% Black" and x["Production"] in RICH), None)
    if black:
        happened.append(f"Black inside the image was also changed to rich black ({black}).")
        seen = f"0/0/0/100 to {black}"
        hit = next((x for x in swaps or [] if x.endswith(seen)), None)
        if hit:
            why.append(f"Our rich black fix changed the image. It is meant for text and shapes only, but this profile has one swap ({seen}) that also runs on images. The same change is in this file.")
            why.append("When Callas rewrote the image for that swap, the Pantone plates came out wrong.")
        else:
            why.append("Most likely our rich black fix. It is meant for text and shapes only, but black inside this image changed too, so it ran on the image.")
            why.append("This profile has no swap that explains it, so check that it is the profile this job used." if swaps is not None
                       else "Add the Callas profile above and compare again to confirm which setting did it.")
    elif copied or empty:
        why.append("One of our color steps rewrote the image. " + (
            "These swaps in the profile also run on images: " + "; ".join(swaps) + "." if swaps else
            "This profile has no swap that explains it, so check that it is the profile this job used." if swaps is not None else
            "Add the Callas profile above and compare again to look for the setting."))
    if not happened:
        return None
    e = copied[0] if copied else None
    short = (f"Our process replaced {e['over']} with a copy of {e['source']}." if e and e["sure"] else
             f"Our process mixed up {e['source']} and {e['over']}." if e else
             f"Our process removed {empty[0]['ink']}.") + " The customer's original has the inks right."
    nxt = (["Make a fixed file below, and check it before it goes to print."] if r.get("fixable") else
           ["Run the customer's original through the process again, then compare it here."])
    nxt.append("Set that black swap to text and shapes only, so it can't happen again." if black else "Fix the color step before running other files with Pantones inside a flattened image.")
    return dict(short=short, happened=happened, looks=looks, why=why, next=nxt)


def reprint_html(x):
    e = html.escape
    out = []
    for title, key in (("What happened", "happened"), ("What it does to the print", "looks"), ("Why it happened", "why"), ("What to do", "next")):
        if x[key]:
            out.append(f'<p style="font-size:1.05rem;font-weight:600;color:#fff;margin:1.1rem 0 0.3rem;">{title}</p>'
                       + "".join(f'<p style="color:#e6e6e6;margin:0 0 0.45rem;line-height:1.5;max-width:900px;">{e(t)}</p>' for t in x[key]))
    return "".join(out)


def to_html(r):
    e = html.escape
    line = "border-bottom:1px solid #333;padding:9px 14px 9px 0;text-align:left;vertical-align:top;font-size:0.92rem;line-height:1.4;"
    out = [f'<p style="font-size:1.05rem;font-weight:600;color:#fff;margin:0.2rem 0 0.8rem;">{e(r["summary"])}</p>',
           '<table style="border-collapse:collapse;width:100%;border:0;margin:0 0 1.2rem;">']
    out += [f'<tr style="border:0;"><td style="{line}border-width:0 0 1px;width:34%;color:#b5b5b5;">{e(k)}</td>'
            f'<td style="{line}border-width:0 0 1px;color:#f2f2f2;">{e(v)}</td></tr>' for k, v in r["rows"]]
    out.append("</table>")
    for title, heads, rows in r["tables"]:
        out.append(f'<p style="font-weight:600;color:#fff;margin:0 0 0.3rem;">{e(title)}</p><div style="overflow-x:auto;">'
                   '<table style="border-collapse:collapse;width:100%;border:0;"><tr style="border:0;">'
                   + "".join(f'<th style="{line}border-width:0 0 1px;color:#b5b5b5;font-weight:600;">{e(h)}</th>' for h in heads) + "</tr>")
        out += ['<tr style="border:0;">' + "".join(f'<td style="{line}border-width:0 0 1px;color:#f2f2f2;">{e(str(c))}</td>' for c in row) + "</tr>"
                for row in rows]
        out.append("</table></div>")
    return "".join(out)


def show(report, raw, key):
    import streamlit as st
    st.markdown(to_html(report), unsafe_allow_html=True)
    if st.checkbox("Show the technical data", key="raw_" + key):
        st.json(raw)

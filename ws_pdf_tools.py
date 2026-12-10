"""
ws_pdf_tools.py
WS Display — PDF Processing Module
Replicates core Callas pdfToolbox operations used in our finishing,
preflight, and Switch profiles.

Dependencies:
    pip install pymupdf pypdf
    Poppler: C:/Tools/Poppler/Release-26.02.0-0/poppler-26.02.0/Library/bin/pdftocairo.exe

Usage:
    import ws_pdf_tools as ws
    ws.set_mediabox_to_origin("input.pdf", "output.pdf")
    ws.create_layer(doc, "artwork")
    ...
"""

# Path to Poppler bin folder
POPPLER_BIN = r"C:\Tools\Poppler\Release-26.02.0-0\poppler-26.02.0\Library\bin"

import fitz          # PyMuPDF
import pypdf
from pypdf import PdfWriter, PdfReader
from pypdf.generic import (
    ArrayObject, FloatObject, NameObject, NumberObject,
    DictionaryObject, BooleanObject, TextStringObject, RectangleObject
)
from pathlib import Path


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _pt(value_inch: float) -> float:
    """Convert inches to PDF points (1 inch = 72 pts)."""
    return value_inch * 72.0

def _mm_to_pt(value_mm: float) -> float:
    """Convert mm to PDF points."""
    return value_mm * 2.83465

def open_pdf(path: str) -> fitz.Document:
    return fitz.open(path)

def save_pdf(doc: fitz.Document, out_path: str, deflate: bool = True):
    doc.save(out_path, deflate=deflate, garbage=4, clean=True)
    print(f"  Saved: {out_path}")


def preview_impose_crops(input_path: str, panels: list, output_path: str,
                         max_px: int = 1600) -> str:
    """
    Render the source PDF with each panel's src_in region outlined in a
    distinct colour and labelled.  Saves a JPEG to output_path and returns it.

    Colours cycle through 6 values; labels are placed at the top-left corner
    of each crop rectangle.

    Parameters
    ----------
    input_path : path to source artwork PDF
    panels     : list of panel dicts (same format as impose_panels)
    output_path: where to write the annotated JPEG
    max_px     : cap the long edge at this many pixels (keeps file small)
    """
    COLORS = [
        (1.0, 0.0, 0.0),   # red
        (0.0, 0.7, 0.0),   # green
        (0.0, 0.4, 1.0),   # blue
        (1.0, 0.55, 0.0),  # orange
        (0.7, 0.0, 0.9),   # purple
        (0.0, 0.75, 0.75), # cyan
    ]

    doc  = fitz.open(input_path)
    page = doc[0]
    src_w = page.rect.width   # points
    src_h = page.rect.height

    # Compute scale so long edge ≤ max_px
    long_edge = max(src_w, src_h)
    scale = min(1.0, max_px / long_edge)

    # Draw annotations on a fresh Shape layer
    shape = page.new_shape()
    for i, panel in enumerate(panels):
        color  = COLORS[i % len(COLORS)]
        sx, sy, sw, sh = [v * 72 for v in panel.get("src_in", [0, 0, 10, 10])]

        # PDF y-up → PyMuPDF y-down
        y0 = max(src_h - (sy + sh), 0)
        y1 = min(src_h - sy, src_h)
        x0 = max(sx, 0)
        x1 = min(sx + sw, src_w)

        rect = fitz.Rect(x0, y0, x1, y1)
        shape.draw_rect(rect)
        shape.finish(color=color, fill=None, width=max(2, 4 / scale))

        # Label at top-left of crop region (with a small offset)
        label = panel.get("name", f"p{i}")
        font_size = max(8, int(14 / scale))
        shape.insert_text(
            fitz.Point(x0 + 4, y0 + font_size + 2),
            label,
            fontsize=font_size,
            color=color,
        )

    shape.commit()

    mat = fitz.Matrix(scale, scale)
    pix = page.get_pixmap(matrix=mat, alpha=False)
    pix.save(output_path)
    pix = None
    doc.close()
    return output_path


# ---------------------------------------------------------------------------
# PAGE GEOMETRY  (ffeat: SetMediaBoxTo00, SetPageBoxEx, SetTrimBox)
# ---------------------------------------------------------------------------

def set_mediabox_to_origin(input_path: str, output_path: str):
    """
    Replicates: SetMediaBoxTo00
    Moves the MediaBox so its lower-left corner is at (0, 0).
    All other page boxes are shifted to stay in register AND the content
    streams are wrapped with a CTM (q … cm … Q) so the visible content
    moves with the boxes.

    Without the CTM, shifting the boxes alone leaves the content anchored
    at its original coordinates — producing blank bleed on only two sides
    and no bleed on the other two (classic symptom after enlarge_page).

    Uses pypdf (not fitz) so that pages with CropBox outside MediaBox
    (a common state after enlarge_page bleed expansion) are handled
    without triggering PyMuPDF's CropBox-validation error.
    """
    from pypdf.generic import (
        DecodedStreamObject as _DSO, NameObject as _NO,
        ArrayObject as _AO, IndirectObject as _IO,
    )

    reader = PdfReader(input_path)
    writer = PdfWriter()
    writer.append(reader)   # copies ALL objects (fonts, XObjects, streams)

    for wp in writer.pages:
        mb = wp.mediabox
        dx = float(mb.left)    # x0 to subtract
        dy = float(mb.bottom)  # y0 to subtract
        if abs(dx) < 0.001 and abs(dy) < 0.001:
            continue            # already at origin — nothing to do

        def _shift(box):
            return RectangleObject([
                float(box.left)   - dx, float(box.bottom) - dy,
                float(box.right)  - dx, float(box.top)    - dy,
            ])

        wp.mediabox = _shift(mb)
        for pdf_key, attr in [
            ("/CropBox",  "cropbox"),
            ("/TrimBox",  "trimbox"),
            ("/BleedBox", "bleedbox"),
            ("/ArtBox",   "artbox"),
        ]:
            if pdf_key in wp:
                setattr(wp, attr, _shift(getattr(wp, attr)))

        # Shift CONTENT to stay in register with the shifted boxes.
        # We wrap existing content streams with:
        #   pre:  q  1 0 0 1 {-dx} {-dy} cm   ← translate by the shift amount
        #   post: Q                             ← restore graphics state
        # Using separate indirect stream objects (streams must be indirect in PDF).
        shift_x, shift_y = -dx, -dy

        pre_stm = _DSO()
        pre_stm.set_data(
            f"q\n1 0 0 1 {shift_x:.4f} {shift_y:.4f} cm\n".encode("latin-1")
        )
        pre_ref = writer._add_object(pre_stm)

        post_stm = _DSO()
        post_stm.set_data(b"Q\n")
        post_ref = writer._add_object(post_stm)

        existing = wp.get("/Contents")  # raw value — may be IndirectObject or Array
        if existing is None:
            wp[_NO("/Contents")] = _AO([pre_ref, post_ref])
        elif isinstance(existing, _IO):
            wp[_NO("/Contents")] = _AO([pre_ref, existing, post_ref])
        elif isinstance(existing, _AO):
            wp[_NO("/Contents")] = _AO([pre_ref] + list(existing) + [post_ref])
        else:
            # Direct stream (shouldn't happen after append) — register as indirect
            existing_ref = writer._add_object(existing)
            wp[_NO("/Contents")] = _AO([pre_ref, existing_ref, post_ref])

    with open(output_path, "wb") as fh:
        writer.write(fh)
    print(f"  set_mediabox_to_origin → {output_path}")


def set_page_box(input_path: str, output_path: str,
                 box_type: str = "MediaBox",
                 width_inch: float = None, height_inch: float = None,
                 width_mm: float = None, height_mm: float = None,
                 pages: str = "all"):
    """
    Replicates: SetPageBoxEx
    Sets the specified page box to a given size, centered on the current box.

    box_type: 'MediaBox' | 'TrimBox' | 'BleedBox' | 'CropBox' | 'ArtBox'
    pages: 'all' or 1-based page number (int) or list of ints
    """
    if width_inch is not None:
        w = _pt(width_inch)
        h = _pt(height_inch)
    elif width_mm is not None:
        w = _mm_to_pt(width_mm)
        h = _mm_to_pt(height_mm)
    else:
        raise ValueError("Provide width/height in inches or mm")

    doc = fitz.open(input_path)
    target_pages = range(len(doc)) if pages == "all" else (
        [pages - 1] if isinstance(pages, int) else [p - 1 for p in pages]
    )

    box_map = {
        "MediaBox": "mediabox", "TrimBox": "trimbox",
        "BleedBox": "bleedbox", "CropBox": "cropbox", "ArtBox": "artbox"
    }
    attr = box_map.get(box_type, "mediabox")

    for i in target_pages:
        page = doc[i]
        ref = page.mediabox
        cx, cy = (ref.x0 + ref.x1) / 2, (ref.y0 + ref.y1) / 2
        new_box = fitz.Rect(cx - w/2, cy - h/2, cx + w/2, cy + h/2)
        getattr(page, f"set_{attr}")(new_box)

    save_pdf(doc, output_path)
    doc.close()


def set_trimbox_all_pages(input_path: str, output_path: str,
                           width_inch: float = None, height_inch: float = None,
                           width_mm: float = None, height_mm: float = None):
    """
    Replicates: SetTrimBox (used in Switch profiles for table throws, canopies)
    Sets TrimBox on every page to the given size, centered on MediaBox.
    """
    set_page_box(input_path, output_path,
                 box_type="TrimBox",
                 width_inch=width_inch, height_inch=height_inch,
                 width_mm=width_mm, height_mm=height_mm)


# ---------------------------------------------------------------------------
# LAYERS  (ffeat: PutObjectsOnLayer)
# ---------------------------------------------------------------------------

def ensure_layer(doc: fitz.Document, layer_name: str) -> str:
    """
    Replicates: PutObjectsOnLayer (layer creation step)
    Creates an Optional Content Group (OCG) layer if it doesn't exist.
    Returns the layer xref string for use in content streams.
    """
    # Check if layer already exists
    ocgs = doc.get_ocgs()
    for xref, info in ocgs.items():
        if info.get("name") == layer_name:
            return xref

    # Create new OCG
    xref = doc.add_ocg(layer_name, on=True)
    return xref


def create_artwork_layer(input_path: str, output_path: str):
    """
    Replicates: Create artwork layer (PutObjectsOnLayer → 'artwork')
    Wraps all existing page content in an 'artwork' OCG layer.
    """
    doc = fitz.open(input_path)
    layer_xref = ensure_layer(doc, "artwork")

    for page in doc:
        # Merge any array of content streams into a single stream first
        page.clean_contents()

        contents_info = doc.xref_get_key(page.xref, "Contents")
        if contents_info[0] != "xref":
            continue  # no content stream to wrap
        c_xref   = int(contents_info[1].split()[0])
        existing = doc.xref_stream(c_xref)
        if not existing:
            continue

        # Resources may be direct or indirect — find the right xref to patch
        res_info = doc.xref_get_key(page.xref, "Resources")
        if res_info[0] == "xref":
            res_xref = int(res_info[1].split()[0])
            doc.xref_set_key(res_xref, "Properties/artwork", f"{layer_xref} 0 R")
        else:
            doc.xref_set_key(page.xref, "Resources/Properties/artwork",
                             f"{layer_xref} 0 R")

        # Wrap existing content with proper marked-content operators
        wrapped = b"/OC /artwork BDC\n" + existing + b"\nEMC\n"
        doc.update_stream(c_xref, wrapped)

    save_pdf(doc, output_path)
    doc.close()


def create_cutpath_layer(input_path: str, output_path: str):
    """
    Replicates: Create Cut path layer (PutObjectsOnLayer → 'cutpath')
    Creates an empty 'cutpath' OCG layer ready to receive cut path objects.
    Note: actual cut path content must be added separately (or via Callas WBApply).
    """
    doc = fitz.open(input_path)
    ensure_layer(doc, "cutpath")
    save_pdf(doc, output_path)
    doc.close()


# ---------------------------------------------------------------------------
# PAGE DUPLICATION  (ffeat: CreateIdenticalPages)
# ---------------------------------------------------------------------------

def create_identical_pages(input_path: str, output_path: str,
                            count: int = 5, source_page: int = 1):
    """
    Replicates: Create X identical pages
    Duplicates source_page (1-based) to fill the document with `count` copies.
    Used in 6ft-4-MULTI-5PC-BLEED profile.
    """
    reader = PdfReader(input_path)
    writer = PdfWriter()

    src = reader.pages[source_page - 1]
    for _ in range(count):
        writer.add_page(src)

    with open(output_path, "wb") as f:
        writer.write(f)
    print(f"  Saved: {output_path} ({count} pages)")


# ---------------------------------------------------------------------------
# BLEED / GEOMETRY  (ffeat: used in Remove bleed, FFF_Correctpagegeometry)
# ---------------------------------------------------------------------------

def remove_bleed(input_path: str, output_path: str):
    """
    Replicates: Remove bleed
    Sets CropBox = TrimBox on all pages, effectively hiding bleed area.
    """
    doc = fitz.open(input_path)
    for page in doc:
        tb = page.trimbox
        if tb:
            page.set_cropbox(tb)
    save_pdf(doc, output_path)
    doc.close()


def correct_page_geometry(input_path: str, output_path: str):
    """
    Replicates: FFF_Correctpagegeometryboxesifpossible
    Ensures all page boxes are contained within and consistent with MediaBox.
    Clamps TrimBox/BleedBox/CropBox to MediaBox boundaries.
    """
    doc = fitz.open(input_path)
    for page in doc:
        mb = page.mediabox
        for attr in ("trimbox", "bleedbox", "cropbox", "artbox"):
            box = getattr(page, attr, None)
            if box:
                clamped = mb & box  # intersection
                if not clamped.is_empty:
                    getattr(page, f"set_{attr}")(clamped)
    save_pdf(doc, output_path)
    doc.close()


def scale_pages(input_path: str, output_path: str, scale_percent: float = 200.0):
    """
    Replicates: ScalePagesEx — FitFromOutsideProp, percent unit.

    Sets the PDF UserUnit on each page so the physical dimensions grow
    proportionally without changing any coordinates. This keeps page box
    values within the PDF spec's 14400-pt (200") limit and matches what
    Callas does, so Acrobat opens the result at full size correctly.

    Used for artwork submitted at a reduced size due to Illustrator's 200" doc limit:
      scale_percent=200   → 2× (artwork at 1/2 size)
      scale_percent=400   → 4× (artwork at 1/4 size)
      scale_percent=1000  → 10× (artwork at 1/10 size)

    Best run LAST in a finishing pipeline (after preflight, overlay, cutpath).
    """
    factor = float(scale_percent) / 100.0
    doc = fitz.open(input_path)

    for page in doc:
        # Multiply any existing UserUnit by the new factor (default UserUnit = 1.0)
        existing = doc.xref_get_key(page.xref, "UserUnit")
        try:
            current_uu = float(existing[1]) if existing[0] not in ("null", "invalid", "") else 1.0
        except (ValueError, TypeError):
            current_uu = 1.0

        new_uu = current_uu * factor
        doc.xref_set_key(page.xref, "UserUnit", str(new_uu))
        # No coordinate or content-stream changes needed — UserUnit scales
        # the entire coordinate space uniformly.

    save_pdf(doc, output_path)
    doc.close()
    print(f"  scale_pages → {scale_percent}% ({factor:.1f}×) via UserUnit={new_uu}: {output_path}")


# ---------------------------------------------------------------------------
# PREFLIGHT — SPOT COLOR DETECTION  (used in WS_PREFLIGHT profiles)
# ---------------------------------------------------------------------------

TEMPLATE_SPOT_COLORS = {
    # Keyword → what we flag it as
    "white":       "Template White",
    "black":       "Template Black",
    "red":         "Template Red",
    "blue":        "Template Blue",
    "yellow":      "Template Yellow",
    "cutcontour":  "Cut Contour",
    "dieline":     "Cut Contour",
    "cut":         "Cut Contour",
}

def detect_spot_colors(input_path: str) -> dict:
    """
    Replicates: Template Spot Color Identified rules
    Scans all pages for spot colors and classifies them.

    Returns dict: { spot_name: classification_label }
    """
    reader = PdfReader(input_path)
    found = {}

    def scan_resources(resources):
        if resources is None:
            return
        cs = resources.get("/ColorSpace")
        if cs:
            for key in cs:
                cs_obj = cs[key]
                if hasattr(cs_obj, 'get_object'):
                    cs_obj = cs_obj.get_object()
                if isinstance(cs_obj, list) and len(cs_obj) > 1:
                    cs_type = str(cs_obj[0])
                    if cs_type == "/Separation":
                        name = str(cs_obj[1]).lstrip("/")
                        name_lower = name.lower()
                        label = None
                        for keyword, classification in TEMPLATE_SPOT_COLORS.items():
                            if keyword in name_lower:
                                label = classification
                                break
                        found[name] = label or "Unknown Spot"

    for page in reader.pages:
        scan_resources(page.get("/Resources"))

    return found


def find_template_spot_names(input_path: str, name_contains: str = "Template Layer") -> list:
    """
    Names of WS Display template spot colours ("Blue Template Layer", ...) present in
    the file.  Mirrors the production KFPX rule "File contains template elements"
    (spot colour name contains 'Template Layer').

    Scans every Separation / DeviceN colour space in the file (page resources,
    inherited resources and Form XObjects), so nothing hides in a nested object.
    Returns a sorted list of decoded names, empty if the file has none.
    """
    import re
    needle = name_contains.lower()
    names = set()

    def _decode(raw: str) -> str:
        return re.sub(r"#([0-9A-Fa-f]{2})", lambda m: chr(int(m.group(1), 16)), raw)

    doc = fitz.open(input_path)
    try:
        for xref in range(1, doc.xref_length()):
            try:
                obj = doc.xref_object(xref, compressed=True)
            except Exception:
                continue
            if "/Separation" not in obj and "/DeviceN" not in obj:
                continue
            cands = re.findall(r"/Separation\s*/([^\s/\[\]<>()]+)", obj)
            for group in re.findall(r"/DeviceN\s*\[([^\]]*)\]", obj):
                cands += re.findall(r"/([^\s/\[\]<>()]+)", group)
            for c in cands:
                n = _decode(c)
                if needle in n.lower():
                    names.add(n)
    finally:
        doc.close()
    return sorted(names)


def preflight_report(input_path: str) -> dict:
    """
    Runs all preflight checks and returns a structured report.
    """
    spots = detect_spot_colors(input_path)
    reader = PdfReader(input_path)

    issues = []
    warnings = []

    # Check spot colors
    for name, label in spots.items():
        if label == "Cut Contour":
            warnings.append(f"Cut contour spot color found: '{name}'")
        elif label and label.startswith("Template"):
            warnings.append(f"Template element found: '{name}' — this area will print. Remove template elements before uploading if unintended.")
        elif label == "Unknown Spot":
            warnings.append(f"Unknown spot color: '{name}'")

    # Check page count
    page_count = len(reader.pages)

    # Check for embedded fonts
    font_issues = []
    for i, page in enumerate(reader.pages):
        res = page.get("/Resources")
        if res:
            fonts = res.get("/Font")
            if fonts:
                for fname in fonts:
                    font_obj = fonts[fname]
                    if hasattr(font_obj, 'get_object'):
                        font_obj = font_obj.get_object()
                    embedded = font_obj.get("/FontDescriptor")
                    if not embedded:
                        font_issues.append(f"Page {i+1}: font '{fname}' may not be embedded")

    return {
        "file": input_path,
        "pages": page_count,
        "spot_colors": spots,
        "issues": issues,
        "warnings": warnings + font_issues,
        "pass": len(issues) == 0
    }


# ---------------------------------------------------------------------------
# SPOT COLOR REMAPPING  (used in WS_PREFLIGHT profiles)
# ---------------------------------------------------------------------------

def remap_spot_white_to_cmyk(input_path: str, output_path: str):
    """
    Replicates: Remap spot color using the word 'white' to CMYK white
    Converts any spot color whose name contains 'white' to CMYK (0,0,0,0).

    Note: Full color space remapping requires Ghostscript for complex cases.
    This handles the ColorSpace dictionary substitution in the PDF structure.
    """
    # This operation modifies the PDF's ColorSpace resources
    # Using pypdf for direct object manipulation
    reader = PdfReader(input_path)
    writer = PdfWriter()
    writer.append(reader)

    for page in writer.pages:
        res = page.get("/Resources")
        if res is None:
            continue
        cs_dict = res.get("/ColorSpace")
        if cs_dict is None:
            continue
        for key in list(cs_dict.keys()):
            cs_obj = cs_dict[key]
            if hasattr(cs_obj, 'get_object'):
                cs_obj = cs_obj.get_object()
            if isinstance(cs_obj, list) and len(cs_obj) > 1:
                if str(cs_obj[0]) == "/Separation":
                    name = str(cs_obj[1]).lstrip("/")
                    if "white" in name.lower():
                        # Replace with DeviceCMYK at 0,0,0,0
                        cs_dict[key] = ArrayObject([
                            NameObject("/Separation"),
                            NameObject(f"/{name}"),
                            NameObject("/DeviceCMYK"),
                            # Identity tint transform → maps to 0,0,0,0
                        ])
                        print(f"  Remapped spot '{name}' → CMYK white")

    with open(output_path, "wb") as f:
        writer.write(f)
    print(f"  Saved: {output_path}")


# ---------------------------------------------------------------------------
# FONT OUTLINING  (via Ghostscript — placeholder until outline-fonts KFPX read)
# ---------------------------------------------------------------------------

# Optional explicit path to Ghostscript (gswin64c.exe). Leave "" to auto-detect
# (PATH, then C:\Program Files\gs\gs*\bin).  Can also be set with the GS_BIN env var.
GS_BIN = ""


def _find_ghostscript():
    """Return the Ghostscript console executable, or None if not installed."""
    import glob, os, shutil
    for cand in (GS_BIN, os.environ.get("GS_BIN", "")):
        if cand and os.path.exists(cand):
            return cand
    for name in ("gswin64c", "gswin32c", "gs"):
        p = shutil.which(name)
        if p:
            return p
    for pat in (r"C:\Program Files\gs\gs*\bin\gswin64c.exe",
                r"C:\Program Files (x86)\gs\gs*\bin\gswin32c.exe",
                r"C:\Tools\gs\gs*\bin\gswin64c.exe"):
        hits = sorted(glob.glob(pat))
        if hits:
            return hits[-1]
    return None


def _gs_rewrite(input_path: str, output_path: str, outline_fonts: bool = False) -> None:
    """
    Re-write a PDF with Ghostscript's pdfwrite device WITHOUT touching colour:
    CMYK stays CMYK, spot colours (Separation) and overprint are preserved, page
    boxes and /UserUnit are kept, images are not downsampled.  With
    outline_fonts=True all text is converted to vector outlines.

    This replaces the old pdftocairo re-render, which converted every colour to
    RGB and did not actually outline fonts.
    Raises RuntimeError if Ghostscript is missing or fails.
    """
    import subprocess
    gs = _find_ghostscript()
    if not gs:
        raise RuntimeError("Ghostscript not found")
    cmd = [gs, "-q", "-dBATCH", "-dNOPAUSE", "-dSAFER",
           "-sDEVICE=pdfwrite", "-dCompatibilityLevel=1.6",
           "-sColorConversionStrategy=LeaveColorUnchanged",
           "-dPreserveOverprintSettings=true",
           "-dAutoRotatePages=/None",
           "-dDownsampleColorImages=false",
           "-dDownsampleGrayImages=false",
           "-dDownsampleMonoImages=false",
           "-dEmbedAllFonts=true", "-dSubsetFonts=true"]
    if outline_fonts:
        cmd.append("-dNoOutputFonts")
    cmd += ["-o", output_path, input_path]
    r = subprocess.run(cmd, capture_output=True, text=True)
    import os
    if r.returncode != 0 or not os.path.exists(output_path):
        raise RuntimeError(f"Ghostscript failed (rc={r.returncode}): {(r.stderr or r.stdout)[:400]}")


def convert_to_pdf(input_path: str, output_path: str) -> bool:
    """
    Make sure a customer upload is a real PDF before preflight (Callas cannot read
    EPS / legacy-AI and silently skips them).  Sniffs the file CONTENT, not the
    extension, because customers rename files freely:
      * starts with %PDF (incl. modern PDF-compatible .ai)  -> copied unchanged
      * PostScript / EPS / DOS-EPS-binary / legacy .ai       -> Ghostscript pdfwrite,
        -dEPSCrop so the page = the EPS BoundingBox, colour left unchanged
        (CMYK and spot colours survive)
    Returns True if a conversion was needed.  Raises RuntimeError if Ghostscript is
    missing or fails.
    """
    import shutil, subprocess, os
    with open(input_path, "rb") as fh:
        head = fh.read(1024)
    if head.lstrip(b"\x00\r\n\t ").startswith(b"%PDF") or b"%PDF-" in head[:1024]:
        if os.path.abspath(input_path) != os.path.abspath(output_path):
            shutil.copyfile(input_path, output_path)
        return False
    gs = _find_ghostscript()
    if not gs:
        raise RuntimeError("Ghostscript not found - needed to convert EPS/AI to PDF")
    cmd = [gs, "-q", "-dBATCH", "-dNOPAUSE", "-dSAFER", "-dEPSCrop",
           "-sDEVICE=pdfwrite", "-dCompatibilityLevel=1.6",
           "-sColorConversionStrategy=LeaveColorUnchanged",
           "-dPreserveOverprintSettings=true",
           "-dDownsampleColorImages=false", "-dDownsampleGrayImages=false",
           "-dDownsampleMonoImages=false",
           "-dEmbedAllFonts=true", "-dSubsetFonts=true",
           "-o", output_path, input_path]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or not os.path.exists(output_path) or os.path.getsize(output_path) == 0:
        raise RuntimeError(f"Could not convert to PDF (rc={r.returncode}): {(r.stderr or r.stdout)[:400]}")
    return True


def _renders_match(path_a: str, path_b: str, max_px: int = 3200, max_band_px: int = 25):
    """
    Render page 1 of two PDFs (greyscale, ~max_px on the long side) and check that
    nothing moved or was rescaled between them.  Returns (ok, band_px).

    Anti-aliasing noise only produces 1-2 px wide differences along edges; a real
    shift or rescale produces wider bands.  So differing pixels are eroded (a pixel
    survives only if its 4 neighbours differ too) and the survivors are counted.
    Used to verify that Ghostscript font outlining did not alter letterforms.
    """
    def _img(path):
        d = fitz.open(path)
        try:
            pg = d[0]
            long_side = max(pg.rect.width, pg.rect.height) or 1.0
            z = max_px / long_side
            pm = pg.get_pixmap(matrix=fitz.Matrix(z, z), colorspace=fitz.csGRAY, alpha=False)
            return pm.width, pm.height, pm.samples
        finally:
            d.close()
    try:
        wa, ha, a = _img(path_a)
        wb, hb, b = _img(path_b)
        if (wa, ha) != (wb, hb):
            return False, -1
        diff = {i for i, (x, y) in enumerate(zip(a, b)) if x - y > 48 or y - x > 48}
        band = sum(1 for i in diff
                   if (i - 1) in diff and (i + 1) in diff
                   and (i - wa) in diff and (i + wa) in diff)
        return band <= max_band_px, band
    except Exception as e:
        print(f"  [renders_match] comparison failed ({e}); assuming mismatch")
        return False, -1


def outline_fonts(input_path: str, output_path: str):
    """
    Replicates: OUTLINE-FONTS.kfpx → ffeat: ConvertFontsToOutlines (no params)

    Uses Ghostscript (-dNoOutputFonts) so text becomes real vector outlines and
    colours are left untouched (CMYK / spot colours preserved).

    Requires Ghostscript (https://ghostscript.com/releases/gsdnld.html) — either on
    PATH, installed in C:\\Program Files\\gs, or pointed at by GS_BIN above.
    If Ghostscript is NOT found, falls back to the old pdftocairo pass — which does
    NOT outline fonts and converts colours to RGB — and prints a loud warning.
    """
    import subprocess
    import os
    import shutil

    if _find_ghostscript():
        tmp_out = output_path + ".gsoutline.pdf"
        _gs_rewrite(input_path, tmp_out, outline_fonts=True)
        close, pct = _renders_match(input_path, tmp_out)
        if close:
            shutil.move(tmp_out, output_path)
            print(f"  Fonts outlined via Ghostscript: {output_path}")
        else:
            # Ghostscript can slightly rescale glyphs of some embedded CFF/Type1C fonts
            # (seen with Myriad Pro subsets).  Never ship altered letterforms: keep the
            # embedded (live) text instead — the RIP renders it correctly.
            try:
                os.remove(tmp_out)
            except OSError:
                pass
            print(f"  ⚠️ Ghostscript outlines do not match the original text "
                  f"({pct} px of shifted edges) — fonts left embedded (live) instead of outlined.")
            _gs_rewrite(input_path, output_path)
        return

    print("  ⚠️ Ghostscript not found — falling back to pdftocairo: fonts are NOT "
          "outlined and colours become RGB. Install Ghostscript for production use.")

    # Try pdftocairo.exe (Windows) then pdftocairo (Linux/Mac)
    pdftocairo = os.path.join(POPPLER_BIN, "pdftocairo.exe")
    if not os.path.exists(pdftocairo):
        pdftocairo = os.path.join(POPPLER_BIN, "pdftocairo")
    if not os.path.exists(pdftocairo):
        pdftocairo = shutil.which("pdftocairo")
    if not pdftocairo:
        raise RuntimeError(
            f"Neither Ghostscript nor pdftocairo found.\n"
            f"Checked: {os.path.join(POPPLER_BIN, 'pdftocairo.exe')}\n"
            f"Install Ghostscript, or make sure Poppler is installed and POPPLER_BIN is set correctly."
        )

    # pdftocairo -pdf writes output as "<stem>.pdf" — use a dedicated temp dir
    import tempfile
    tmp_dir = tempfile.mkdtemp()
    tmp_stem = os.path.join(tmp_dir, "out")

    # Add Poppler bin to PATH so its DLLs are found on Windows
    env = os.environ.copy()
    env["PATH"] = POPPLER_BIN + os.pathsep + env.get("PATH", "")

    try:
        result = subprocess.run(
            [pdftocairo, "-pdf", input_path, tmp_stem],
            capture_output=True, text=True, env=env
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"pdftocairo failed (code {result.returncode}):\n"
                f"stdout: {result.stdout}\nstderr: {result.stderr}"
            )
        # Find whatever pdftocairo actually created (Windows omits .pdf extension)
        created = os.listdir(tmp_dir)
        if not created:
            raise RuntimeError(
                f"pdftocairo ran but produced no output.\n"
                f"Temp dir contents: {created}\n"
                f"stdout: {result.stdout}\nstderr: {result.stderr}"
            )
        shutil.copy2(os.path.join(tmp_dir, created[0]), output_path)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    print(f"  Fonts re-rendered via pdftocairo (NOT outlined): {output_path}")


def remove_template_objects(input_path: str, output_path: str,
                            name_contains: str = "Template Layer"):
    """
    Replicates: REMOVE TEMPLATE → ffeat: RemoveObjects (rule "File contains template
    elements": spot colour name contains 'Template Layer' AND the object is not on an
    optional-content layer).

    Deletes every path / text object painted in a Separation (or DeviceN) colour
    whose name contains `name_contains` (e.g. 'Blue Template Layer').  Clipping
    paths are kept; text is hidden (render mode 3) so following text keeps its
    position.  Recurses into Form XObjects.  Everything else is left untouched.
    """
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import ContentStream, ArrayObject

    reader = PdfReader(input_path)
    writer = PdfWriter(clone_from=reader)
    needle = name_contains.lower()
    removed = [0]
    seen_forms = set()

    def _res(o):
        return o.get_object() if hasattr(o, "get_object") else o

    def _name_hit(n):
        return needle in str(_res(n)).replace("#20", " ").lower()

    def _cs_is_tpl(cs):
        cs = _res(cs)
        if isinstance(cs, ArrayObject) and len(cs) >= 2:
            kind = str(_res(cs[0]))
            if kind == "/Separation":
                return _name_hit(cs[1])
            if kind == "/DeviceN":
                names = _res(cs[1])
                return any(_name_hit(n) for n in names)
            if kind == "/Indexed":
                return _cs_is_tpl(cs[1])
        return False

    PATH_OPS = {b"m", b"l", b"c", b"v", b"y", b"h", b"re"}
    CLIP_OPS = {b"W", b"W*"}
    FILL_ONLY = {b"f", b"F", b"f*"}
    STROKE_ONLY = {b"S", b"s"}
    BOTH = {b"B", b"B*", b"b", b"b*"}
    TEXT_SHOW = {b"Tj", b"TJ", b"'", b'"'}

    def _process(content, resources):
        """Filter one content stream in place. Returns True if anything was removed."""
        resources = _res(resources) if resources is not None else {}
        csres = _res(resources.get("/ColorSpace", {})) if resources else {}
        xobjs = _res(resources.get("/XObject", {})) if resources else {}
        tpl_cs = {k: _cs_is_tpl(v) for k, v in csres.items()}

        out, pending, stack, mc = [], [], [], []
        fill = stroke = False
        tr = 0
        changed = False

        def _flush():
            nonlocal pending
            out.extend(pending)
            pending = []

        for operands, op in content.operations:
            in_oc = any(mc)
            if op in PATH_OPS or op in CLIP_OPS:
                pending.append((operands, op))
                continue
            if op == b"n":
                _flush()
                out.append((operands, op))
                continue
            if op in FILL_ONLY or op in STROKE_ONLY or op in BOTH:
                kf = (op in FILL_ONLY or op in BOTH) and fill and not in_oc
                ks = (op in STROKE_ONLY or op in BOTH) and stroke and not in_oc
                filled = op in FILL_ONLY or op in BOTH
                stroked = op in STROKE_ONLY or op in BOTH
                drop = (kf if not stroked else (ks if not filled else (kf and ks)))
                if drop:
                    changed = True
                    removed[0] += 1
                    if any(o == b"W" or o == b"W*" for _, o in pending):
                        _flush()                      # keep the clip path
                        out.append(([], b"n"))
                    else:
                        pending = []
                    continue
                if filled and stroked and (kf or ks):
                    # only one half is template: keep the other half
                    changed = True
                    removed[0] += 1
                    new_op = (b"S" if kf else (b"f*" if op in (b"B*", b"b*") else b"f"))
                    if op in (b"b", b"b*") and kf:
                        new_op = b"s"
                    _flush()
                    out.append(([], new_op))
                    continue
                _flush()
                out.append((operands, op))
                continue
            if pending:
                _flush()
            if op == b"q":
                stack.append((fill, stroke, tr))
            elif op == b"Q":
                if stack:
                    fill, stroke, tr = stack.pop()
            elif op == b"cs":
                fill = tpl_cs.get(operands[0], False)
            elif op == b"CS":
                stroke = tpl_cs.get(operands[0], False)
            elif op in (b"g", b"rg", b"k"):
                fill = False
            elif op in (b"G", b"RG", b"K"):
                stroke = False
            elif op == b"Tr":
                try:
                    tr = int(operands[0])
                except Exception:
                    tr = 0
            elif op == b"BDC":
                mc.append(bool(operands) and str(operands[0]) == "/OC")
            elif op == b"BMC":
                mc.append(False)
            elif op == b"EMC":
                if mc:
                    mc.pop()
            elif op in TEXT_SHOW:
                kill = (not in_oc) and (
                    (tr == 0 and fill) or (tr == 1 and stroke) or (tr == 2 and fill and stroke))
                if kill:
                    out.append(([_num(3)], b"Tr"))
                    out.append((operands, op))
                    out.append(([_num(tr)], b"Tr"))
                    changed = True
                    removed[0] += 1
                    continue
            elif op == b"Do" and operands:
                xo = _res(xobjs.get(operands[0])) if xobjs else None
                if xo is not None and str(_res(xo.get("/Subtype", ""))) == "/Form":
                    key = id(xo)
                    if key not in seen_forms:
                        seen_forms.add(key)
                        fcs = ContentStream(xo, reader)
                        if _process(fcs, xo.get("/Resources", resources)):
                            xo.set_data(fcs.get_data())
            out.append((operands, op))
        _flush()
        if changed:
            content.operations = out
        return changed

    from pypdf.generic import NumberObject as _num

    for page in writer.pages:
        content = page.get_contents()
        if content is None:
            continue
        if _process(content, page.get("/Resources")):
            page.replace_contents(content)

    with open(output_path, "wb") as fh:
        writer.write(fh)
    print(f"  Template objects removed ({removed[0]}): {output_path}")


def remove_private_data(input_path: str, output_path: str):
    """
    Replicates: OUTLINE-FONTS.kfpx → ffeat: DscrdPrvtDtOfOthrApps (no params)
    Removes XMP metadata, document info dict, and private application data.
    """
    reader = PdfReader(input_path)
    writer = PdfWriter()
    writer.append(reader)

    # Clear document info
    writer.add_metadata({
        "/Title": "",
        "/Author": "",
        "/Subject": "",
        "/Keywords": "",
        "/Creator": "",
        "/Producer": "WS Display PDF Tools",
    })

    # Remove XMP metadata stream if present
    if "/Metadata" in writer._root_object:
        del writer._root_object["/Metadata"]

    with open(output_path, "wb") as f:
        writer.write(f)
    print(f"  Private data removed: {output_path}")


# ---------------------------------------------------------------------------
# SLD FINISHING OPERATIONS  (ffeat: EnlargePage, OutlinePBox, SetPageBoxEx)
# ---------------------------------------------------------------------------

def enlarge_page(input_path: str, output_path: str,
                 top_inch: float = 0.0, bottom_inch: float = 0.0,
                 left_inch: float = 0.0, right_inch: float = 0.0,
                 update_trimbox: bool = True):
    """
    Replicates: EnlargePage
    Expands the MediaBox by the given amounts on each side.
    Content remains at its original position; blank space is added outside.

    update_trimbox=True (default): TrimBox and BleedBox are updated to match
      the new MediaBox — use this when adding canvas that is part of the
      finished print size (pole pockets, top/bottom canvas, etc.).
    update_trimbox=False: TrimBox stays at its original position — use when
      adding bleed outside an existing TrimBox.
    """
    top_pt    = top_inch    * 72.0
    bottom_pt = bottom_inch * 72.0
    left_pt   = left_inch   * 72.0
    right_pt  = right_inch  * 72.0

    reader = PdfReader(input_path)
    writer = PdfWriter()
    for page in reader.pages:
        mb = page.mediabox            # PDF coords: bottom-left origin, y↑
        # Save old MediaBox BEFORE modifying — needed for TrimBox fallback below
        old_mb = RectangleObject([
            float(mb.left), float(mb.bottom),
            float(mb.right), float(mb.top),
        ])
        x0 = float(mb.left)   - left_pt
        y0 = float(mb.bottom) - bottom_pt  # expand downward in PDF space
        x1 = float(mb.right)  + right_pt
        y1 = float(mb.top)    + top_pt     # expand upward in PDF space
        new_rect = RectangleObject([x0, y0, x1, y1])
        page.mediabox = new_rect
        page.cropbox  = new_rect       # Always match MediaBox — fitz validates CropBox ⊆ MediaBox
        if update_trimbox:
            page.trimbox  = new_rect
            page.bleedbox = new_rect
        else:
            # Preserve bleed intent: TrimBox marks the trim boundary (old MediaBox).
            # If TrimBox already exists, leave it; if not, set it to the pre-expand MB.
            if "/TrimBox" not in page:
                page.trimbox = old_mb
            # BleedBox = full new page (the outer bleed boundary)
            if "/BleedBox" not in page:
                page.bleedbox = new_rect
        writer.add_page(page)
    with open(output_path, "wb") as f:
        writer.write(f)
    print(f"  Page enlarged ±{top_inch}/{bottom_inch}\" top/bottom: {output_path}")


def add_trimbox_stroke(input_path: str, output_path: str,
                       stroke_width_pt: float = 0.25):
    """
    Replicates: OutlinePBox on TrimBox, CMYK 0,0,0,1 (100K black), 0.25pt
    Draws a hairline black stroke along the TrimBox border.
    ffeat: OutlinePBox
    """
    doc = fitz.open(input_path)
    for page in doc:
        trim = page.trimbox
        if trim is None or trim.is_empty:
            trim = page.mediabox
        page.draw_rect(trim, color=(0, 0, 0, 1), fill=None, width=stroke_width_pt)
    doc.save(output_path, deflate=True, garbage=4, clean=True)
    doc.close()
    print(f"  TrimBox stroke added (100K, {stroke_width_pt}pt): {output_path}")


def set_bleedbox_from_cropbox(input_path: str, output_path: str):
    """
    Replicates: SetPageBoxEx BleedBox = CropBox
    Sets the BleedBox equal to the CropBox on every page.
    ffeat: SetPageBoxEx
    """
    reader = PdfReader(input_path)
    writer = PdfWriter()
    for page in reader.pages:
        crop = page.cropbox if "/CropBox" in page else page.mediabox
        page.bleedbox = crop
        writer.add_page(page)
    with open(output_path, "wb") as f:
        writer.write(f)
    print(f"  BleedBox set from CropBox: {output_path}")


def add_thrucut_spot(input_path: str, output_path: str,
                     stroke_width_pt: float = 0.25):
    """
    Replicates: OutlinePBox on BleedBox with 'thru-cut' Separation spot color.
    Injects a spot color stroke rectangle at the BleedBox boundary so RIPs
    and cutters recognise it as a through-cut path.
    ffeat: OutlinePBox

    Implemented with pypdf to avoid PyMuPDF's get_new_xref/update_object
    limitations ("object is no PDF dict") that occur when creating new
    indirect objects in certain PDF structures.
    """
    from pypdf.generic import (
        ArrayObject as _AO, DictionaryObject as _DO, NameObject as _NO,
        FloatObject as _FO, NumberObject as _NumO, DecodedStreamObject as _DSO,
        IndirectObject as _IO,
    )

    reader = PdfReader(input_path)
    writer = PdfWriter()
    # append() walks and copies ALL indirect objects (fonts, XObjects, streams)
    # into the writer.  add_page() alone only copies the page dict shell and
    # leaves dangling references to reader objects that don't appear in output.
    writer.append(reader)

    res_key = "/CSThrCut"

    def _resolve(obj):
        return obj.get_object() if isinstance(obj, _IO) else obj

    for page_idx, wp in enumerate(writer.pages):
        # ── BleedBox coords (pypdf: bottom-left origin, y↑) ───────────────────
        bleed = wp.bleedbox if "/BleedBox" in wp else wp.mediabox
        x0 = float(bleed.left)
        y0 = float(bleed.bottom)
        x1 = float(bleed.right)
        y1 = float(bleed.top)

        # ── Tint function: Type 2, maps [0..1] → CMYK [0,0,0,t] ──────────────
        fn = _DO({
            _NO("/FunctionType"): _NumO(2),
            _NO("/Domain"):  _AO([_FO(0.0), _FO(1.0)]),
            _NO("/C0"):      _AO([_FO(0.0)] * 4),
            _NO("/C1"):      _AO([_FO(0.0), _FO(1.0), _FO(0.0), _FO(0.0)]),  # 100% Magenta
            _NO("/N"):       _FO(1.0),
        })
        # Separation colorspace array (inline function — avoids extra indirect)
        cs_array = _AO([
            _NO("/Separation"),
            _NO("/thru-cut"),
            _NO("/DeviceCMYK"),
            fn,
        ])

        # ── Content stream ─────────────────────────────────────────────────────
        content_bytes = (
            f"q\n"
            f"{res_key} CS\n"          # set stroking colorspace — name includes leading /
            f"1.0 SCN\n"               # tint = 100%
            f"{stroke_width_pt} w\n"
            f"{x0:.4f} {y0:.4f} m\n"
            f"{x1:.4f} {y0:.4f} l\n"
            f"{x1:.4f} {y1:.4f} l\n"
            f"{x0:.4f} {y1:.4f} l\n"
            f"h S\n"
            f"Q\n"
        ).encode("latin-1")
        new_stm = _DSO()
        new_stm.set_data(content_bytes)
        # CRITICAL: stream objects must be indirect in PDF (never direct/inline).
        # Register the new stream in the writer's xref table first, then use
        # the returned IndirectObject reference everywhere — never the raw object.
        stm_ref = writer._add_object(new_stm)

        # ── Inject colorspace into page Resources ──────────────────────────────
        # After writer.append(), /Resources is an IndirectObject in the writer.
        # Resolve it to modify in-place; do NOT reassign wp["/Resources"] unless
        # it is genuinely absent.
        if "/Resources" not in wp:
            new_res = _DO()
            new_res[_NO("/ColorSpace")] = _DO({_NO(res_key): cs_array})
            wp[_NO("/Resources")] = new_res
        else:
            res_raw = wp["/Resources"]
            res_obj = res_raw.get_object() if isinstance(res_raw, _IO) else res_raw
            if "/ColorSpace" not in res_obj:
                res_obj[_NO("/ColorSpace")] = _DO()
            cs_raw = res_obj["/ColorSpace"]
            cs_dict = cs_raw.get_object() if isinstance(cs_raw, _IO) else cs_raw
            cs_dict[_NO(res_key)] = cs_array

        # ── Append content stream to Contents ─────────────────────────────────
        # DON'T resolve the existing Contents — keep the IndirectObject reference
        # so it stays as an xref pointer in the array, not an inline stream.
        if "/Contents" not in wp:
            wp[_NO("/Contents")] = stm_ref
        else:
            existing_raw = wp["/Contents"]  # IndirectObject or ArrayObject — not resolved
            if isinstance(existing_raw, _IO):
                # Single indirect stream ref → wrap in array with new ref
                wp[_NO("/Contents")] = _AO([existing_raw, stm_ref])
            elif isinstance(existing_raw, _AO):
                # Already an array → append new indirect ref
                existing_raw.append(stm_ref)
            else:
                # Direct stream object (shouldn't happen after append) → register it
                existing_ref = writer._add_object(existing_raw)
                wp[_NO("/Contents")] = _AO([existing_ref, stm_ref])

    with open(output_path, "wb") as fh:
        writer.write(fh)
    print(f"  Thru-cut spot stroke added at BleedBox: {output_path}")


def add_cropbox_stroke(input_path: str, output_path: str,
                       stroke_width_pt: float = 2.0, spot_name: str = "CropBox",
                       rects: list = None):
    """
    Replicates (production H&G KFPX):
      OutlinePBox(CropBox, 2pt, CMYK 0/0/0/100) — drawn as a 'CropBox' Separation
      spot (alternate = 100K), stroke overprint on, projecting-square caps.
    This is the 2pt black line around the outer edge of the finished H&G file.
    ffeat: OutlinePBox
    """
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import (
        ArrayObject as _AO, DictionaryObject as _DO, NameObject as _NO,
        FloatObject as _FO, NumberObject as _NumO, DecodedStreamObject as _DSO,
        BooleanObject as _BO, IndirectObject as _IO,
    )

    reader = PdfReader(input_path)
    writer = PdfWriter()
    writer.append(reader)
    cs_key, gs_key = "/CSCropBox", "/GSCropBox"

    for _pi, wp in enumerate(writer.pages):
        box = wp.cropbox if "/CropBox" in wp else wp.mediabox
        x0, y0, x1, y1 = (float(box.left), float(box.bottom),
                          float(box.right), float(box.top))
        if rects and _pi < len(rects) and rects[_pi]:
            # explicit stroke rectangle (PDF points, lower-left origin)
            x0, y0, x1, y1 = [float(v) for v in rects[_pi]]

        fn = _DO({
            _NO("/FunctionType"): _NumO(2),
            _NO("/Domain"): _AO([_FO(0.0), _FO(1.0)]),
            _NO("/C0"):     _AO([_FO(0.0)] * 4),
            _NO("/C1"):     (_AO([_FO(0.0), _FO(1.0), _FO(0.0), _FO(0.0)]) if spot_name.lower() == "thru-cut"
                             else _AO([_FO(0.0), _FO(0.0), _FO(0.0), _FO(1.0)])),   # thru-cut=100M else 100K
            _NO("/N"):      _FO(1.0),
        })
        cs_array = _AO([_NO("/Separation"), _NO("/" + spot_name.replace(" ", "#20")),
                        _NO("/DeviceCMYK"), fn])
        gs_dict = _DO({_NO("/Type"): _NO("/ExtGState"),
                       _NO("/OP"): _BO(True)})

        content_bytes = (
            f"q\n{gs_key} gs\n{cs_key} CS\n1.0 SCN\n{stroke_width_pt} w\n2 J\n"
            f"{x0:.4f} {y0:.4f} m\n{x0:.4f} {y1:.4f} l\n{x1:.4f} {y1:.4f} l\n"
            f"{x1:.4f} {y0:.4f} l\n{x0:.4f} {y0:.4f} l\nS\nQ\n"
        ).encode("latin-1")
        stm = _DSO()
        stm.set_data(content_bytes)
        stm_ref = writer._add_object(stm)

        if "/Resources" not in wp:
            wp[_NO("/Resources")] = _DO()
        res_raw = wp["/Resources"]
        res_obj = res_raw.get_object() if isinstance(res_raw, _IO) else res_raw
        for sect, key, val in (("/ColorSpace", cs_key, cs_array),
                               ("/ExtGState", gs_key, gs_dict)):
            if sect not in res_obj:
                res_obj[_NO(sect)] = _DO()
            sraw = res_obj[sect]
            sdict = sraw.get_object() if isinstance(sraw, _IO) else sraw
            sdict[_NO(key)] = val

        if "/Contents" not in wp:
            wp[_NO("/Contents")] = stm_ref
        else:
            ex = wp["/Contents"]
            if isinstance(ex, _IO):
                wp[_NO("/Contents")] = _AO([ex, stm_ref])
            elif isinstance(ex, _AO):
                ex.append(stm_ref)
            else:
                wp[_NO("/Contents")] = _AO([writer._add_object(ex), stm_ref])

    with open(output_path, "wb") as fh:
        writer.write(fh)
    print(f"  CropBox spot stroke added ({stroke_width_pt}pt, '{spot_name}'): {output_path}")


# ---------------------------------------------------------------------------
# PIPELINE HELPER — chain multiple operations
# ---------------------------------------------------------------------------

def run_pipeline(input_path: str, output_path: str, steps: list):
    """
    Run a sequence of operations on a PDF, writing a final output.

    steps: list of callables that each accept (input_path, output_path)

    Example:
        run_pipeline("art.pdf", "finished.pdf", [
            set_mediabox_to_origin,
            lambda i, o: set_page_box(i, o, "TrimBox", width_inch=118, height_inch=86.25),
            lambda i, o: outline_fonts_gs(i, o, remove_metadata=True),
        ])
    """
    import tempfile, os, shutil

    current = input_path
    tmp_files = []

    try:
        for i, step in enumerate(steps):
            is_last = (i == len(steps) - 1)
            if is_last:
                next_path = output_path
            else:
                tmp = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False)
                tmp.close()
                next_path = tmp.name
                tmp_files.append(next_path)

            _sname = step.__name__ if hasattr(step, "__name__") else "lambda"
            print(f"  Step {i+1}/{len(steps)}: {_sname}")
            try:
                step(current, next_path)
            except Exception as _pe:
                raise RuntimeError(
                    f"DIAG-PIPE step {i+1}/{len(steps)} ({_sname}): "
                    f"{type(_pe).__name__}: {_pe}"
                ) from None
            current = next_path

    finally:
        for f in tmp_files:
            try:
                os.unlink(f)
            except Exception:
                pass

    print(f"\nPipeline complete → {output_path}")


# ---------------------------------------------------------------------------
# PROFILE PRESETS  (mirrors your actual KFPX profiles)
# ---------------------------------------------------------------------------

def profile_10ft_tent(input_path: str, output_path: str):
    """
    Mirrors: 10FT_TENT_FINISH_NB_V2_mask-and-bleed.kfpx
    1. Set MediaBox to origin
    2. Create artwork layer
    3. Create cutpath layer
    4. Set page to 118" x 86.25" (10ft tent final crop)
    Note: WBShape/WBApply clipping mask step still requires Callas
    """
    run_pipeline(input_path, output_path, [
        set_mediabox_to_origin,
        create_artwork_layer,
        create_cutpath_layer,
        lambda i, o: set_page_box(i, o, "MediaBox",
                                   width_inch=118, height_inch=86.25),
    ])


def profile_preflight(input_path: str,
                       black_target: str = "100k") -> dict:
    """
    Mirrors: WS_PREFLIGHT_1_INCH_T_100k / WS_PREFLIGHT_1_INCH_T_75x3
    Runs preflight checks and returns report dict.
    black_target: '100k' or '75x3' (affects which black fixup would apply)
    """
    report = preflight_report(input_path)
    print(f"\nPreflight Report — {Path(input_path).name}")
    print(f"  Pages: {report['pages']}")
    print(f"  Spot colors found: {list(report['spot_colors'].keys()) or 'None'}")
    if report["issues"]:
        print("  ISSUES:")
        for issue in report["issues"]:
            print(f"    ✗ {issue}")
    if report["warnings"]:
        print("  WARNINGS:")
        for w in report["warnings"]:
            print(f"    ⚠ {w}")
    print(f"  Result: {'PASS' if report['pass'] else 'FAIL'}")
    return report


def profile_6ft_multipage(input_path: str, output_path: str,
                            page_count: int = 5):
    """
    Mirrors: 6ft-4-MULTI-5PC-BLEED-V1-.kfpx
    1. Duplicate to N identical pages
    2. Correct page geometry boxes
    """
    run_pipeline(input_path, output_path, [
        lambda i, o: create_identical_pages(i, o, count=page_count),
        correct_page_geometry,
    ])


def profile_outline_and_clean(input_path: str, output_path: str):
    """
    Mirrors: OUTLINE-FONTS.kfpx
    1. Outline all fonts via pdftocairo (ffeat: ConvertFontsToOutlines)
    2. Remove private/metadata (ffeat: DscrdPrvtDtOfOthrApps)
    """
    run_pipeline(input_path, output_path, [
        outline_fonts,
        remove_private_data,
    ])


def profile_sld_top_bttm(input_path: str, output_path: str):
    """
    Mirrors: SLD_4_2_TOP_BTTM_FINISH_.kfpx
    Full SLD 4.2 Top/Bottom finishing pipeline:
    1. Set MediaBox to origin          (ffeat: SetMediaBoxTo00)
    2. Stroke TrimBox in 100K black    (ffeat: OutlinePBox)
    3. Enlarge page +4.5\" top/bottom  (ffeat: EnlargePage)
    4. Set BleedBox = CropBox          (ffeat: SetPageBoxEx)
    5. Add 'thru-cut' spot at BleedBox (ffeat: OutlinePBox w/ spot color)
    """
    run_pipeline(input_path, output_path, [
        set_mediabox_to_origin,
        add_trimbox_stroke,
        lambda i, o: enlarge_page(i, o, top_inch=4.5, bottom_inch=4.5),
        set_bleedbox_from_cropbox,
        add_thrucut_spot,
    ])


# ---------------------------------------------------------------------------
# OPERATION CATALOG  — metadata for Profile Builder UI
# ---------------------------------------------------------------------------

AVAILABLE_OPS = {
    "set_mediabox_to_origin": {
        "label": "Set MediaBox to Origin",
        "category": "Page Geometry",
        "ffeat": "SetMediaBoxTo00",
        "description": "Moves MediaBox so lower-left corner is at (0,0). Required before most finishing steps.",
        "params": [],
    },
    "set_page_box": {
        "label": "Set Page Box",
        "category": "Page Geometry",
        "ffeat": "SetPageBoxEx",
        "description": "Sets any page box (TrimBox, BleedBox, etc.) to specific dimensions, centered on the page.",
        "params": [
            {"name": "box_type", "type": "select", "label": "Box Type",
             "options": ["TrimBox", "MediaBox", "BleedBox", "CropBox", "ArtBox"], "default": "TrimBox"},
            {"name": "width_inch",  "type": "float", "label": "Width (in)",  "default": 118.0,  "step": 0.25},
            {"name": "height_inch", "type": "float", "label": "Height (in)", "default": 86.25, "step": 0.25},
        ],
    },
    "enlarge_page": {
        "label": "Enlarge Page",
        "category": "Page Geometry",
        "ffeat": "EnlargePage",
        "description": "Expands the MediaBox by adding blank space on any side. Enable 'Update TrimBox' when adding canvas (pole pockets, etc.); disable when adding bleed outside an existing TrimBox.",
        "params": [
            {"name": "top_inch",       "type": "float", "label": "Top (in)",           "default": 0.0,  "step": 0.25},
            {"name": "bottom_inch",    "type": "float", "label": "Bottom (in)",         "default": 0.0,  "step": 0.25},
            {"name": "left_inch",      "type": "float", "label": "Left (in)",           "default": 0.0,  "step": 0.25},
            {"name": "right_inch",     "type": "float", "label": "Right (in)",          "default": 0.0,  "step": 0.25},
            {"name": "update_trimbox", "type": "bool",  "label": "Update TrimBox/BleedBox to new size", "default": True},
        ],
    },
    "correct_page_geometry": {
        "label": "Correct Page Boxes",
        "category": "Page Geometry",
        "ffeat": "CorrectPageBoxes",
        "description": "Clamps all page boxes to MediaBox boundaries.",
        "params": [],
    },
    "scale_pages": {
        "label": "Scale Pages",
        "category": "Page Geometry",
        "ffeat": "ScalePagesEx",
        "description": (
            "Scales page content and all geometry boxes proportionally "
            "(replicates ScalePagesEx — FitFromOutsideProp). "
            "Use as the LAST step for artwork submitted at reduced size due to "
            "Illustrator's 200\" max document dimension."
        ),
        "params": [
            {
                "name": "scale_percent",
                "type": "select",
                "label": "Scale Factor",
                "options": ["200", "400", "1000"],
                "option_labels": [
                    "200% — 2× (artwork at 1/2 size)",
                    "400% — 4× (artwork at 1/4 size)",
                    "1000% — 10× (artwork at 1/10 size)",
                ],
                "default": "200",
            },
        ],
    },
    "set_bleedbox_from_cropbox": {
        "label": "Set BleedBox = CropBox",
        "category": "Page Geometry",
        "ffeat": "SetPageBoxEx",
        "description": "Sets BleedBox equal to CropBox on every page.",
        "params": [],
    },
    "remove_bleed": {
        "label": "Remove Bleed",
        "category": "Page Geometry",
        "ffeat": "SetPageBoxEx",
        "description": "Sets CropBox equal to TrimBox, hiding bleed area from output.",
        "params": [],
    },
    "create_identical_pages": {
        "label": "Duplicate to N Pages",
        "category": "Pages",
        "ffeat": "CreateIdenticalPages",
        "description": "Duplicates the artwork to N identical pages (e.g., for gang-run printing).",
        "params": [
            {"name": "count", "type": "int", "label": "Page Count", "default": 5, "min": 1, "max": 20},
        ],
    },
    "create_artwork_layer": {
        "label": "Create Artwork Layer",
        "category": "Layers",
        "ffeat": "PutObjectsOnLayer",
        "description": "Wraps all existing page content in an 'artwork' OCG layer.",
        "params": [],
    },
    "create_cutpath_layer": {
        "label": "Create Cutpath Layer",
        "category": "Layers",
        "ffeat": "PutObjectsOnLayer",
        "description": "Creates an empty 'cutpath' OCG layer on the page.",
        "params": [],
    },
    "outline_fonts": {
        "label": "Outline Fonts",
        "category": "Fonts & Metadata",
        "ffeat": "ConvertFontsToOutlines",
        "description": "Converts all fonts to outlines via pdftocairo. Eliminates font dependencies.",
        "params": [],
    },
    "remove_private_data": {
        "label": "Remove Private Data",
        "category": "Fonts & Metadata",
        "ffeat": "DscrdPrvtDtOfOthrApps",
        "description": "Strips XMP metadata, document info, and private application data.",
        "params": [],
    },
    "add_trimbox_stroke": {
        "label": "Stroke TrimBox (100K)",
        "category": "Marks & Lines",
        "ffeat": "OutlinePBox",
        "description": "Draws a 100% black (CMYK 0,0,0,1) hairline at the TrimBox boundary.",
        "params": [
            {"name": "stroke_width_pt", "type": "float", "label": "Stroke Width (pt)", "default": 0.25, "step": 0.25},
        ],
    },
    "add_thrucut_spot": {
        "label": "Thru-Cut Spot at BleedBox",
        "category": "Marks & Lines",
        "ffeat": "OutlinePBox",
        "description": "Draws the BleedBox border as a 'thru-cut' Separation spot color for RIPs and cutters.",
        "params": [
            {"name": "stroke_width_pt", "type": "float", "label": "Stroke Width (pt)", "default": 0.25, "step": 0.25},
        ],
    },
    "adjust_black_vectors": {
        "label": "Adjust Black Vectors",
        "category": "Colors",
        "description": "Converts black/near-black vector colors to a WS Display standard target CMYK value.",
        "params": [
            {"name": "target", "type": "select", "label": "Target Black",
             "options": ["60-50-50-100", "75-75-75-100"], "default": "60-50-50-100"},
        ],
    },
    "remap_white_spot_colors": {
        "label": "Remap White Spot → CMYK 0,0,0,0",
        "category": "Colors",
        "ffeat": "MapSpotColors",
        "description": "Finds Separation spot colors whose name contains 'white' (case-insensitive) and remaps their tint function to output CMYK (0,0,0,0).",
        "params": [],
    },
    "convert_lab_to_cmyk": {
        "label": "Convert Lab to CMYK",
        "category": "Colors",
        "ffeat": "CCSettings",
        "description": "Converts CIE Lab colorspace objects (vectors, text, images) to DeviceCMYK. Uses approximate D50 Lab→XYZ→sRGB→CMYK conversion.",
        "params": [],
    },
}

# Grouped view for UI dropdowns
OP_CATEGORIES = {}
for _op_id, _op_meta in AVAILABLE_OPS.items():
    _cat = _op_meta["category"]
    OP_CATEGORIES.setdefault(_cat, []).append(_op_id)


# ---------------------------------------------------------------------------
# CHECK FUNCTIONS  — inspect PDF and return pass/fail results (no file change)
# ---------------------------------------------------------------------------

def check_page_size(input_path: str,
                    width_inch: float = None, height_inch: float = None,
                    box: str = "TrimBox", tolerance_inch: float = 1.0,
                    max_height_inch: float = None) -> list:
    """
    Check that each page's box matches expected dimensions (±tolerance).
    If max_height_inch is given, any height from height_inch up to max_height_inch
    passes (used for products where customers may leave bleed in).
    Returns list of {page, passed, message} dicts.
    """
    doc = fitz.open(input_path)
    results = []
    for i, page in enumerate(doc):
        rect = getattr(page, box.lower(), None) or page.mediabox
        w, h = rect.width / 72, rect.height / 72
        ok   = True
        msgs = [f"Page {i+1}: {box} = {w:.3f}\" × {h:.3f}\""]
        if width_inch is not None and abs(w - width_inch) > tolerance_inch:
            ok = False
            msgs.append(f"width mismatch — expected {width_inch:.3f}\"")
        if height_inch is not None and max_height_inch is not None:
            if h < height_inch - tolerance_inch or h > max_height_inch + tolerance_inch:
                ok = False
                msgs.append(f"height outside range — expected {height_inch:.3f}\" to {max_height_inch:.3f}\"")
        elif height_inch is not None and abs(h - height_inch) > tolerance_inch:
            ok = False
            msgs.append(f"height mismatch — expected {height_inch:.3f}\"")
        results.append({"page": i+1, "passed": ok, "message": " | ".join(msgs)})
    doc.close()
    return results


def check_has_trimbox(input_path: str) -> list:
    """Check that every page has a TrimBox set."""
    doc  = fitz.open(input_path)
    results = []
    for i, page in enumerate(doc):
        mb = page.mediabox
        tb = page.trimbox
        ok = (tb != mb) and (tb.width > 0)
        results.append({
            "page": i+1, "passed": ok,
            "message": f"Page {i+1}: TrimBox {'present' if ok else 'MISSING'} "
                       f"({tb.width/72:.3f}\" × {tb.height/72:.3f}\")"
        })
    doc.close()
    return results


def check_bleed(input_path: str, min_bleed_inch: float = 0.125) -> list:
    """Check that BleedBox extends at least min_bleed beyond TrimBox on all sides."""
    doc = fitz.open(input_path)
    results = []
    for i, page in enumerate(doc):
        tb = page.trimbox
        bb = page.bleedbox
        min_pt = min_bleed_inch * 72
        ok = (bb.x0 <= tb.x0 - min_pt and bb.y0 <= tb.y0 - min_pt and
              bb.x1 >= tb.x1 + min_pt and bb.y1 >= tb.y1 + min_pt)
        bleed_l = (tb.x0 - bb.x0) / 72
        bleed_b = (tb.y0 - bb.y0) / 72
        bleed_r = (bb.x1 - tb.x1) / 72
        bleed_t = (bb.y1 - tb.y1) / 72
        results.append({
            "page": i+1, "passed": ok,
            "message": f"Page {i+1}: bleed L={bleed_l:.3f}\" B={bleed_b:.3f}\" "
                       f"R={bleed_r:.3f}\" T={bleed_t:.3f}\" "
                       f"(min {min_bleed_inch}\")"
        })
    doc.close()
    return results


def check_spot_colors(input_path: str, allowed: list = None) -> list:
    """
    Check for spot colors. Pass if only allowed spot colors are present
    (or allowed=None to just list what's found without failing).
    """
    report = preflight_report(input_path)
    spots  = list(report.get("spot_colors", {}).keys())
    if allowed is None:
        passed = True
        msg = f"Spot colors found: {', '.join(spots) if spots else 'None'}"
    else:
        unexpected = [s for s in spots if s not in allowed]
        passed = len(unexpected) == 0
        msg = (f"Spot colors OK: {spots}" if passed
               else f"Unexpected spot colors: {unexpected}")
    return [{"page": "all", "passed": passed, "message": msg}]


# Catalog of available checks for the Profile Builder UI
AVAILABLE_CHECKS = {
    "check_page_size": {
        "label": "Check Page Size",
        "category": "Page Geometry",
        "description": "Verifies each page's box matches expected W × H (±tolerance).",
        "params": [
            {"name": "box",          "type": "select", "label": "Box Type",
             "options": ["TrimBox","MediaBox","BleedBox","CropBox"], "default": "TrimBox"},
            {"name": "width_inch",   "type": "float",  "label": "Expected Width (in)",  "default": 0.0, "step": 0.25},
            {"name": "height_inch",  "type": "float",  "label": "Expected Height (in)", "default": 0.0, "step": 0.25},
            {"name": "tolerance_inch","type": "float", "label": "Tolerance (in)",       "default": 1.0, "step": 0.01},
        ],
    },
    "check_has_trimbox": {
        "label": "Check TrimBox Present",
        "category": "Page Geometry",
        "description": "Fails if any page is missing a TrimBox.",
        "params": [],
    },
    "check_bleed": {
        "label": "Check Bleed",
        "category": "Page Geometry",
        "description": "Verifies BleedBox extends beyond TrimBox by at least the specified amount.",
        "params": [
            {"name": "min_bleed_inch", "type": "float", "label": "Min Bleed (in)", "default": 0.125, "step": 0.0625},
        ],
    },
    "check_spot_colors": {
        "label": "Check Spot Colors",
        "category": "Colors",
        "description": "Lists spot colors found. Leave 'Allowed' blank to just report without failing.",
        "params": [],
    },
}


# ---------------------------------------------------------------------------
# Grommet placement
# ---------------------------------------------------------------------------

def add_grommets(input_path: str, output_path: str,
                 grommet_file: str,
                 n_across: int = 6,
                 inset_in: float = 0.52,
                 y_inset_in: float = 0.5,
                 corner_offset_in: float = 4.0,
                 grommet_size_pt: float = 60.0,
                 triple_corners: bool = True):
    """
    Stamp a grommet symbol PDF at standard positions derived from the TrimBox.

    Positions:
      - n_across grommets evenly spaced across the top and bottom edges,
        each inset_in inches from the trim left/right,
        y_inset_in inches from the trim top/bottom.
      - If triple_corners: add horizontal partners (corner_offset_in from
        each corner along the same edge) and vertical partners
        (corner_offset_in inward from the trim edge at the corner x positions).

    grommet_file    : absolute path to the grommet symbol PDF
    grommet_size_pt : bounding-box size in pt for each stamped grommet
    """
    from pypdf import PdfReader as _GR

    # Read TrimBox for placement reference
    _rdr = _GR(input_path)
    _tb  = _rdr.pages[0].trimbox
    tl, tb_bot, tr, tt = (float(_tb.left), float(_tb.bottom),
                           float(_tb.right), float(_tb.top))

    doc      = fitz.open(input_path)
    grom_doc = fitz.open(grommet_file)
    page     = doc[0]
    page_h   = page.rect.height          # fitz Y is from top

    inset_pt    = inset_in         * 72
    y_inset_pt  = y_inset_in       * 72
    corner_pt   = corner_offset_in * 72
    half        = grommet_size_pt  / 2

    # ── x positions (n_across evenly spaced, PDF X-right) ─────────────────
    x_start = tl + inset_pt
    x_end   = tr - inset_pt
    if n_across <= 1:
        x_positions = [(x_start + x_end) / 2]
    else:
        x_positions = [x_start + i * (x_end - x_start) / (n_across - 1)
                       for i in range(n_across)]

    # ── y positions (PDF Y-up) ─────────────────────────────────────────────
    top_y = tt  - y_inset_pt
    bot_y = tb_bot + y_inset_pt

    # ── Collect all (x_pdf, y_pdf) centers ────────────────────────────────
    positions = []
    for x in x_positions:
        positions.append((x, top_y))
        positions.append((x, bot_y))

    if triple_corners:
        xl, xr = x_positions[0], x_positions[-1]

        # Horizontal partners — same y as main row, 4" toward center
        positions.append((xl + corner_pt, top_y))
        positions.append((xr - corner_pt, top_y))
        positions.append((xl + corner_pt, bot_y))
        positions.append((xr - corner_pt, bot_y))

        # Vertical partners — same x as corner grommets, 4" inward from trim edge
        top_vert_y = top_y - corner_pt
        bot_vert_y = bot_y + corner_pt
        positions.append((xl, top_vert_y))
        positions.append((xr, top_vert_y))
        positions.append((xl, bot_vert_y))
        positions.append((xr, bot_vert_y))

    # ── Stamp ──────────────────────────────────────────────────────────────
    for (xp, yp) in positions:
        yf   = page_h - yp                          # PDF Y-up → fitz Y-down
        dest = fitz.Rect(xp - half, yf - half, xp + half, yf + half)
        page.show_pdf_page(dest, grom_doc, 0)

    doc.save(output_path, garbage=4, deflate=True)
    doc.close()
    grom_doc.close()
    print(f"  add_grommets → {output_path} ({len(positions)} grommets)")


# ---------------------------------------------------------------------------
# PROFILE RUNNER  — executes a JSON profile dict
# ---------------------------------------------------------------------------

def run_profile(input_path: str, output_path: str, profile: dict,
                assets_dir: str = None) -> dict:
    """
    Execute a profile definition against a PDF.

    Supports two step types:
      Fixup:  {"op": "set_mediabox_to_origin"}
      Check:  {"op": "check_page_size", "type": "check",
               "params": {"width_inch": 10.0, "height_inch": 8.0}}

    Returns dict:
      {
        "output_path":   str,
        "check_results": [  # one entry per check step
          {"step": int, "op": str, "label": str, "results": [...]}
        ]
      }
    """
    import functools

    FIXUP_MAP = {
        "set_mediabox_to_origin":   set_mediabox_to_origin,
        "set_page_box":             set_page_box,
        "set_trimbox_all_pages":    set_trimbox_all_pages,
        "create_artwork_layer":     create_artwork_layer,
        "create_cutpath_layer":     create_cutpath_layer,
        "create_identical_pages":   create_identical_pages,
        "remove_bleed":             remove_bleed,
        "correct_page_geometry":    correct_page_geometry,
        "scale_pages":              scale_pages,
        "outline_fonts":            outline_fonts,
        "remove_private_data":      remove_private_data,
        "enlarge_page":             enlarge_page,
        "add_trimbox_stroke":       add_trimbox_stroke,
        "set_bleedbox_from_cropbox":set_bleedbox_from_cropbox,
        "add_thrucut_spot":         add_thrucut_spot,
        "add_cropbox_stroke":       add_cropbox_stroke,
        "remove_template_objects":  remove_template_objects,
        "adjust_black_vectors":     adjust_black_vectors,
        "remap_white_spot_colors":  remap_white_spot_colors,
        "convert_lab_to_cmyk":      convert_lab_to_cmyk,
        "add_grommets":             add_grommets,
    }

    CHECK_MAP = {
        "check_page_size":    check_page_size,
        "check_has_trimbox":  check_has_trimbox,
        "check_bleed":        check_bleed,
        "check_spot_colors":  check_spot_colors,
    }

    fixup_steps    = []   # (fn,) for run_pipeline
    check_schedule = []   # (step_idx, op_name, params) to run after fixups
    check_results  = []

    for i, step_def in enumerate(profile.get("steps", [])):
        op_name   = step_def["op"]
        params    = dict(step_def.get("params", {}))   # mutable copy
        step_type = step_def.get("type", "fixup")

        # Resolve relative file paths in params against assets_dir
        if assets_dir and op_name == "add_grommets" and "grommet_file" in params:
            gf = params["grommet_file"]
            if not Path(gf).is_absolute():
                params["grommet_file"] = str(Path(assets_dir) / gf)

        if step_type == "check":
            fn = CHECK_MAP.get(op_name)
            if fn is None:
                raise ValueError(f"Unknown check operation: '{op_name}'")
            check_schedule.append((i, op_name, params, fn))
        else:
            fn = FIXUP_MAP.get(op_name)
            if fn is None:
                raise ValueError(f"Unknown fixup operation: '{op_name}'")
            if params:
                bound = functools.partial(fn, **params)
                label = ", ".join(f"{k}={v}" for k, v in params.items())
                bound.__name__ = f"{op_name}({label})"
                fixup_steps.append(bound)
            else:
                fixup_steps.append(fn)

    # Run fixups
    if fixup_steps:
        run_pipeline(input_path, output_path, fixup_steps)
    else:
        import shutil
        shutil.copy2(input_path, output_path)

    # Run checks against the output (post-fixup state)
    check_path = output_path if fixup_steps else input_path
    for step_idx, op_name, params, fn in check_schedule:
        results = fn(check_path, **params) if params else fn(check_path)
        meta = AVAILABLE_CHECKS.get(op_name, {})
        check_results.append({
            "step":    step_idx,
            "op":      op_name,
            "label":   meta.get("label", op_name),
            "results": results,
        })

    return {
        "output_path":   output_path,
        "check_results": check_results,
    }


# ---------------------------------------------------------------------------
# Overlay & Cutpath
# ---------------------------------------------------------------------------

def stamp_overlay(input_path: str, output_path: str,
                  overlay_pdf_path: str, opacity: float = 0.5,
                  placement: str = "Center"):
    """
    Stamp overlay PDF on each artwork page at the given opacity, scaled to fit.
    placement: "Center" (default) or "TopCenter" (pdfToolbox --placement values).
    Uses PyMuPDF Form XObjects + PDF ExtGState (vector — no rasterisation).
    """
    import tempfile as _tmpmod
    import subprocess as _sp
    import shutil as _sh
    import os as _os

    def _strip_cropbox_xrefs(d):
        """Remove CropBox by iterating raw xrefs — never calls page_xref() or
        creates Page objects, so PyMuPDF's CropBox-within-MediaBox validation
        is never triggered during the strip itself."""
        for _xref in range(1, d.xref_length()):
            try:
                if d.xref_get_key(_xref, "CropBox")[0] not in ("null", "none", ""):
                    d.xref_set_key(_xref, "CropBox", "null")
            except Exception:
                pass

    def _open_no_cropbox(path):
        """Open a PDF, strip all CropBox entries via raw xrefs, then
        save+reopen so fitz's internal page-rect cache is rebuilt from the
        clean data (xref edits alone don't flush the cache)."""
        try:
            _d = fitz.open(path)
        except Exception as _e1:
            raise RuntimeError(f"DIAG-NOCB-OPEN: {_e1}")
        _strip_cropbox_xrefs(_d)
        _clean = _os.path.join(_tmpmod.mkdtemp(), "clean.pdf")
        try:
            _d.save(_clean, garbage=0, deflate=False, clean=False)
        except Exception as _se:
            raise RuntimeError(f"DIAG-OV-SAVE: {_se}")
        _d.close()
        try:
            return fitz.open(_clean)
        except Exception as _e2:
            raise RuntimeError(f"DIAG-NOCB-REOPEN: {_e2}")

    # Remember each page's /UserUnit: the pdftocairo re-render below drops it, which
    # would silently halve the physical size of pages scaled by scale_pages (e.g. the
    # 15/20 ft mesh banners finished at 200%).
    try:
        from pypdf import PdfReader as _UURdr
        _uu_by_page = [float(_p.get("/UserUnit", 1.0)) for _p in _UURdr(input_path).pages]
    except Exception:
        _uu_by_page = []

    # ── pdftocairo: re-render both artwork and overlay to clean PDFs ─────────
    # pdftocairo produces a fresh PDF from scratch — the most reliable way to
    # eliminate CropBox-outside-MediaBox conditions that xref editing can miss
    # (inherited /Pages CropBox, compressed xref streams, etc.).
    _pdftocairo = _sh.which("pdftocairo")

    # Main artwork — Ghostscript first: keeps CMYK / spot colours (pdftocairo turns
    # everything into RGB).  Falls back to pdftocairo only if Ghostscript is missing.
    _gs_art = None
    if _find_ghostscript():
        try:
            _gs_art = _os.path.join(_tmpmod.mkdtemp(), "artwork.pdf")
            _gs_rewrite(input_path, _gs_art)
        except Exception as _gse:
            print(f"  [stamp_overlay] Ghostscript pass failed ({_gse}); falling back")
            _gs_art = None
    if _gs_art:
        try:
            doc = fitz.open(_gs_art)
        except Exception as _me:
            raise RuntimeError(f"DIAG-MAIN-OPEN-GS: {_me}")
    elif _pdftocairo:
        _m_dir   = _tmpmod.mkdtemp()
        _m_clean = _os.path.join(_m_dir, "artwork.pdf")
        _pc_m    = _sp.run([_pdftocairo, "-pdf", input_path, _m_clean],
                           capture_output=True)
        if _os.path.exists(_m_clean):
            try:
                doc = fitz.open(_m_clean)
            except Exception as _me:
                raise RuntimeError(f"DIAG-MAIN-OPEN: {_me}")
        else:
            raise RuntimeError(
                f"DIAG-MAIN-PC: pdftocairo failed rc={_pc_m.returncode} "
                f"stderr={_pc_m.stderr[:300]!r}"
            )
    else:
        # No pdftocairo: strip via xrefs + save+reopen to flush rect cache
        doc = _open_no_cropbox(input_path)

    # Overlay
    _ov_src = overlay_pdf_path
    _gs_ov = None
    if _find_ghostscript():
        try:
            _gs_ov = _os.path.join(_tmpmod.mkdtemp(), "overlay.pdf")
            _gs_rewrite(overlay_pdf_path, _gs_ov)
            _ov_src = _gs_ov
        except Exception as _gse:
            print(f"  [stamp_overlay] Ghostscript overlay pass failed ({_gse}); falling back")
            _gs_ov = None
    if _pdftocairo and not _gs_ov:
        _ov_dir   = _tmpmod.mkdtemp()
        _ov_clean = _os.path.join(_ov_dir, "overlay.pdf")
        _pc_o     = _sp.run([_pdftocairo, "-pdf", overlay_pdf_path, _ov_clean],
                            capture_output=True)
        if _os.path.exists(_ov_clean):
            _ov_src = _ov_clean
        # (if pdftocairo fails for overlay, fall through to _open_no_cropbox below)

    over = _open_no_cropbox(_ov_src)

    # Outer wrapper catches page-creation errors from enumerate(doc) and any
    # other gap; inner wrappers give per-operation detail.
    try:
      for i, page in enumerate(doc):
        ov_idx = min(i, len(over) - 1)

        # Embed overlay page as a Form XObject; appended to content stream
        target = page.rect
        if placement == "TopCenterActual":
            # Actual size (no scaling), centred horizontally, pinned to the TOP.
            # Overlay excludes bleed, so bleed (if supplied) hangs off all sides evenly
            # horizontally and sits at the bottom/top per the art, overlay stays at top.
            ow, oh = over[ov_idx].rect.width, over[ov_idx].rect.height
            x0 = target.x0 + (target.width - ow) / 2
            target = fitz.Rect(x0, target.y0, x0 + ow, target.y0 + oh)
        elif placement == "CenterActual":
            # Actual size (no scaling), centred on the page both ways -- what a Callas
            # overlay with PLACEMENT=4 and no scale does. The overlay may be larger or
            # smaller than the page; it is not fitted.
            ow, oh = over[ov_idx].rect.width, over[ov_idx].rect.height
            cx = (target.x0 + target.x1) / 2
            cy = (target.y0 + target.y1) / 2
            target = fitz.Rect(cx - ow / 2, cy - oh / 2, cx + ow / 2, cy + oh / 2)
        elif placement == "TopCenter":
            # show_pdf_page fits + centres inside target; pin the fitted box to the top
            ow, oh = over[ov_idx].rect.width, over[ov_idx].rect.height
            s = min(target.width / ow, target.height / oh)
            x0 = target.x0 + (target.width - ow * s) / 2
            target = fitz.Rect(x0, target.y0, x0 + ow * s, target.y0 + oh * s)
        try:
            # placement "Stretch": fit the overlay exactly to the page (non-proportional),
            # so a cutpath drawn a hair bigger/smaller than the art still sits on the page edge
            page.show_pdf_page(target, over, ov_idx, overlay=True,
                               keep_proportion=(placement != "Stretch"))
        except Exception as _spe:
            raise RuntimeError(f"DIAG-SHOWPAGE p{i}: {_spe}")

        # Re-apply the original /UserUnit (see note above)
        if i < len(_uu_by_page) and _uu_by_page[i] != 1.0:
            doc.xref_set_key(page.xref, "UserUnit", str(_uu_by_page[i]))

        # Merge any content stream array into a single stream
        try:
            page.clean_contents()
        except Exception as _ce:
            raise RuntimeError(f"DIAG-CLEAN p{i}: {_ce}")

        contents_info = doc.xref_get_key(page.xref, "Contents")
        if contents_info[0] != "xref":
            continue
        c_xref = int(contents_info[1].split()[0])
        raw    = doc.xref_stream(c_xref)
        if not raw:
            continue

        # Register an ExtGState for the desired alpha
        alpha_str = f"{opacity:.3f}"
        res_info  = doc.xref_get_key(page.xref, "Resources")
        if res_info[0] == "xref":
            res_xref = int(res_info[1].split()[0])
            doc.xref_set_key(res_xref, "ExtGState/GSov",
                             f"<</Type /ExtGState /ca {alpha_str} /CA {alpha_str}>>")
        else:
            doc.xref_set_key(page.xref, "Resources/ExtGState/GSov",
                             f"<</Type /ExtGState /ca {alpha_str} /CA {alpha_str}>>")

        # Insert "/GSov gs" after the last bare "q" (overlay's save-state)
        lines  = raw.split(b"\n")
        last_q = max(
            (j for j, ln in enumerate(lines) if ln.strip() == b"q"),
            default=None
        )
        if last_q is not None:
            lines.insert(last_q + 1, b"/GSov gs")
            doc.update_stream(c_xref, b"\n".join(lines))

    except RuntimeError:
        raise  # pass through our own DIAG errors
    except Exception as _loop_e:
        raise RuntimeError(f"DIAG-LOOP: {type(_loop_e).__name__}: {_loop_e}")

    # Strip CropBox from the output before saving so export_jpeg can open it cleanly
    _strip_cropbox_xrefs(doc)

    try:
        # garbage=0: skip aggressive restructuring that can reintroduce CropBox
        doc.save(output_path, garbage=0, deflate=True)
    except Exception as _dse:
        raise RuntimeError(f"DIAG-ARTSAVE: {_dse}")
    print(f"  stamp_overlay → {output_path}")


def merge_cutpath(input_path: str, output_path: str, cutpath_pdf_path: str):
    """Append cutpath PDF pages after the artwork pages."""
    doc = fitz.open(input_path)
    cut = fitz.open(cutpath_pdf_path)
    doc.insert_pdf(cut)
    doc.save(output_path, garbage=4, deflate=True)
    print(f"  merge_cutpath → {output_path}")


# ---------------------------------------------------------------------------
# JPEG export
# ---------------------------------------------------------------------------

def export_jpeg(input_path: str, output_path: str, dpi: int = 150,
                max_pixels: int = 8000):
    """
    Render PDF pages to JPEG.  Tries pdftocairo first (bypasses fitz's
    CropBox-within-MediaBox validation entirely), then falls back to fitz
    with a CropBox-strip+save+reopen cycle for clean files.

    max_pixels caps the longest edge in pixels to avoid OOM on large-format
    artwork.  pdftocairo honours this via -scale-to; fitz path computes
    effective DPI from page dimensions.
    """
    import shutil as _ej_sh, subprocess as _ej_sp
    import tempfile as _ej_tmp, os as _ej_os

    paths  = []
    stem   = Path(output_path).stem
    folder = Path(output_path).parent
    ext    = Path(output_path).suffix or ".jpg"

    # ── pdftocairo path (preferred — bypasses fitz CropBox validation) ───────
    # NOTE: pdftocairo writes to EXACTLY the output path specified — it does
    # NOT append an extension automatically.  We must pass paths that already
    # include the desired extension.
    _pdftocairo = _ej_sh.which("pdftocairo")
    if _pdftocairo:
        _tmp = _ej_tmp.mkdtemp()

        # Cap DPI: 60 DPI keeps a 144"-wide banner under ~8700 px (safe).
        _safe_dpi = min(dpi, 60)

        # Single-page: pass full path with .jpg so the file lands there directly
        _single_out = _ej_os.path.join(_tmp, "pg.jpg")
        _ej_sp.run(
            [_pdftocairo, "-jpeg", "-r", str(_safe_dpi),
             "-singlefile", input_path, _single_out],
            capture_output=True
        )
        if _ej_os.path.exists(_single_out):
            _ej_sh.copy2(_single_out, output_path)
            print(f"  export_jpeg → {output_path} (pdftocairo {_safe_dpi}dpi)")
            return [output_path]

        # Multi-page: pdftocairo appends -000001, -000002, … to the stem.
        # Pass a stem WITHOUT extension; collect whatever files appear.
        _mp_stem = _ej_os.path.join(_tmp, "mp")
        _ej_sp.run(
            [_pdftocairo, "-jpeg", "-r", str(_safe_dpi), input_path, _mp_stem],
            capture_output=True
        )
        # Grab every file that starts with "mp" (the stem we used)
        _found = sorted(
            _ej_os.path.join(_tmp, f) for f in _ej_os.listdir(_tmp)
            if f.startswith("mp")
        )
        if _found:
            for i, _p in enumerate(_found):
                dest = str(folder / f"{stem}_p{i+1}{ext}") if len(_found) > 1 else output_path
                _ej_sh.copy2(_p, dest)
                paths.append(dest)
                print(f"  export_jpeg p{i+1} → {dest} (pdftocairo {_safe_dpi}dpi)")
            return paths

    # ── fitz fallback (pdftocairo unavailable or produced no output) ────────
    # Strip CropBox via xrefs, save with minimal options (no content cleaning),
    # reopen so the page-rect cache is rebuilt from the clean data.
    _raw = fitz.open(input_path)
    for _xref in range(1, _raw.xref_length()):
        try:
            if _raw.xref_get_key(_xref, "CropBox")[0] not in ("null", "none", ""):
                _raw.xref_set_key(_xref, "CropBox", "null")
        except Exception:
            pass
    _cpath = _ej_os.path.join(_ej_tmp.mkdtemp(), "ej_clean.pdf")
    try:
        _raw.save(_cpath, garbage=0, deflate=False, clean=False)
    except Exception as _fse:
        raise RuntimeError(f"DIAG-EJ-SAVE: {_fse}")
    _raw.close()
    doc = fitz.open(_cpath)

    for i, page in enumerate(doc):
        pw, ph = page.rect.width, page.rect.height
        long_edge_in = max(pw, ph) / 72.0
        effective_dpi = min(dpi, int(max_pixels / long_edge_in)) if long_edge_in > 0 else dpi
        mat  = fitz.Matrix(effective_dpi / 72, effective_dpi / 72)
        pix  = page.get_pixmap(matrix=mat, alpha=False)
        dest = str(folder / f"{stem}_p{i+1}{ext}") if len(doc) > 1 else output_path
        pix.save(dest)
        pix = None
        paths.append(dest)
        print(f"  export_jpeg p{i+1} → {dest} ({effective_dpi} dpi)")

    doc.close()
    return paths


# ---------------------------------------------------------------------------
# BLACK VECTOR COLOR ADJUSTMENT
# ---------------------------------------------------------------------------

# Source colors in PDF 0-1 scale from WS Display Callas mapping tables.
# Both targets (60-50-50-100 and 75-75-75-100) share the same source list.
_BLACK_SOURCES_CMYK = [
    (0.75,   0.75,   0.75,   1.00),    # 75 75 75 100
    (1.00,   1.00,   1.00,   1.00),    # 100 100 100 100
    (0.60,   0.40,   0.40,   1.00),    # 60 40 40 100
    (0.75,   0.67,   0.67,   0.99),    # 75 67 67 99
    (0.6982, 0.6745, 0.6386, 0.7394),  # 69.82 67.45 63.86 73.94
    (0.75,   0.679,  0.671,  0.901),   # 75 67.9 67.1 90.1
    (0.30,   0.30,   0.30,   1.00),    # 30 30 30 100
    (0.7461, 0.7458, 0.6680, 0.8984),  # 74.61 74.58 66.8 89.84
    (0.40,   0.30,   0.20,   1.00),    # 40 30 20 100
    (0.40,   0.30,   0.30,   1.00),    # 40 30 30 100
    (0.50,   0.50,   0.50,   1.00),    # 50 50 50 100
    (0.7342, 0.68,   0.657,  0.8575),  # 73.42 68 65.7 85.75
    (0.75,   0.68,   0.67,   0.90),    # 75 68 67 90
    (0.40,   0.40,   0.40,   1.00),    # 40 40 40 100
    (0.60,   0.60,   0.60,   1.00),    # 60 60 60 100
    (0.80,   0.80,   0.80,   1.00),    # 80 80 80 100
    (0.50,   0.40,   0.40,   1.00),    # 50 40 40 100
    (0.749,  0.678,  0.671,  0.902),   # 74.9 67.8 67.1 90.2
    (0.00,   0.00,   0.00,   1.00),    # 0 0 0 100 — pure K
]
_BLACK_SOURCES_RGB = [(0.0, 0.0, 0.0)]  # RGB 0 0 0
_BLACK_MATCH_TOL   = 0.005              # ±0.5% per channel

_PREFLIGHT_TARGETS = {
    "60-50-50-100": (0.60, 0.50, 0.50, 1.00),
    "75-75-75-100": (0.75, 0.75, 0.75, 1.00),
    "100k":         (0.60, 0.50, 0.50, 1.00),  # legacy alias
    "75x3":         (0.75, 0.75, 0.75, 1.00),  # legacy alias
}


# Sources of the production mesh KFPX step "Correct To 100K-black"
# (MapColors → CMYK 0/0/0/100).  (c, m, y, k, tolerance) — tolerance is +/- per channel;
# the KFPX uses 10% on three of the mappings.
_BLACK_SOURCES_100K = [
    (0.75,   0.75,   0.75,   1.00,   0.10),
    (1.00,   1.00,   1.00,   1.00,   _BLACK_MATCH_TOL),
    (0.60,   0.40,   0.40,   1.00,   0.10),
    (0.75,   0.67,   0.67,   0.99,   _BLACK_MATCH_TOL),
    (0.6982, 0.6745, 0.6386, 0.7394, _BLACK_MATCH_TOL),
    (0.75,   0.679,  0.671,  0.901,  _BLACK_MATCH_TOL),
    (0.30,   0.30,   0.30,   1.00,   0.10),
]


def _bv_cmyk_matches(c, m, y, k, sources=None):
    if sources is not None:
        return any(abs(c-sc)<=t and abs(m-sm)<=t and abs(y-sy)<=t and abs(k-sk)<=t
                   for sc, sm, sy, sk, t in sources)
    t = _BLACK_MATCH_TOL
    return any(abs(c-sc)<=t and abs(m-sm)<=t and abs(y-sy)<=t and abs(k-sk)<=t
               for sc, sm, sy, sk in _BLACK_SOURCES_CMYK)


def _bv_rgb_matches(r, g, b):
    t = _BLACK_MATCH_TOL
    return any(abs(r-sr)<=t and abs(g-sg)<=t and abs(b-sb)<=t
               for sr, sg, sb in _BLACK_SOURCES_RGB)


def _bv_fmt(v: float) -> bytes:
    s = f"{v:.5f}".rstrip("0").rstrip(".")
    return (s or "0").encode()


import re as _re
_BV_NUM = _re.compile(rb'[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?')
_BV_WS  = _re.compile(rb'[ \t\r\n]+')
_BV_OP  = _re.compile(rb"[A-Za-z'\"*]+")


def _bv_tokenize(data: bytes) -> list:
    """Tokenize a PDF content stream → [(type, raw_bytes), ...]."""
    tokens, i, n = [], 0, len(data)
    while i < n:
        ch = data[i:i+1]
        m = _BV_WS.match(data, i)
        if m:
            tokens.append(('ws', m.group())); i = m.end(); continue
        if ch == b'%':                         # comment → treat as ws
            j = i
            while j < n and data[j:j+1] not in (b'\r', b'\n'): j += 1
            tokens.append(('ws', data[i:j])); i = j; continue
        if ch == b'(':                          # string literal
            depth, j = 1, i + 1
            while j < n and depth > 0:
                c2 = data[j:j+1]
                if c2 == b'\\': j += 2
                elif c2 == b'(': depth += 1; j += 1
                elif c2 == b')': depth -= 1; j += 1
                else: j += 1
            tokens.append(('str', data[i:j])); i = j; continue
        if ch == b'<' and data[i+1:i+2] != b'<':  # hex string
            j = data.index(b'>', i) + 1
            tokens.append(('str', data[i:j])); i = j; continue
        if data[i:i+2] in (b'<<', b'>>'):
            tokens.append(('other', data[i:i+2])); i += 2; continue
        if ch in b'[]{}/':
            if ch == b'/':
                j = i + 1
                while j < n and data[j:j+1] not in b' \t\r\n/()<>[]{}%': j += 1
                tokens.append(('name', data[i:j])); i = j; continue
            tokens.append(('other', ch)); i += 1; continue
        if ch in b'0123456789.-+':
            m = _BV_NUM.match(data, i)
            if m:
                tokens.append(('num', m.group())); i = m.end(); continue
        m = _BV_OP.match(data, i)
        if m:
            tokens.append(('op', m.group())); i = m.end(); continue
        tokens.append(('other', ch)); i += 1
    return tokens


def _bv_recolor(data: bytes, tgt: tuple, sources=None, map_rgb_gray: bool = True) -> bytes:
    """Replace matching black color operators with target CMYK in a content stream.
    sources: optional list of (c,m,y,k,tol) overriding the default source blacks.
    map_rgb_gray: also map RGB / gray black (default True)."""
    tc, tm, ty, tk = [_bv_fmt(v) for v in tgt]
    tokens = _bv_tokenize(data)
    out = []
    i = 0
    while i < len(tokens):
        tp, tv = tokens[i]
        if tp == 'op' and tv in (b'k', b'K', b'rg', b'RG', b'g', b'G'):
            if not map_rgb_gray and tv not in (b'k', b'K'):
                out.append((tp, tv)); i += 1; continue
            need = 4 if tv in (b'k', b'K') else 3 if tv in (b'rg', b'RG') else 1
            # collect last `need` num positions in out[]
            num_pos, j = [], len(out) - 1
            while j >= 0 and len(num_pos) < need:
                if out[j][0] == 'num':   num_pos.insert(0, j)
                elif out[j][0] != 'ws':  break
                j -= 1
            if len(num_pos) == need:
                vals = [float(out[p][1]) for p in num_pos]
                hit = (
                    _bv_cmyk_matches(*vals, sources=sources) if tv in (b'k', b'K') else
                    _bv_rgb_matches(*vals)  if tv in (b'rg', b'RG') else
                    vals[0] <= 0.05
                )
                if hit:
                    cmyk4 = [tc, tm, ty, tk]
                    if tv in (b'k', b'K'):
                        for s, p in enumerate(num_pos): out[p] = ('num', cmyk4[s])
                        out.append(('op', tv))
                    elif tv in (b'rg', b'RG'):
                        for s, p in enumerate(num_pos): out[p] = ('num', cmyk4[s])
                        out += [('ws', b' '), ('num', tk),
                                ('ws', b' '), ('op', b'k' if tv == b'rg' else b'K')]
                    elif tv in (b'g', b'G'):
                        out[num_pos[0]] = ('num', tc)
                        out += [('ws', b' '), ('num', tm),
                                ('ws', b' '), ('num', ty),
                                ('ws', b' '), ('num', tk),
                                ('ws', b' '), ('op', b'k' if tv == b'g' else b'K')]
                    i += 1; continue
        out.append((tp, tv))
        i += 1
    return b''.join(v for _, v in out)


def adjust_black_vectors(input_path: str, output_path: str,
                         target: str = "60-50-50-100") -> None:
    """
    Convert vector black colors to a WS Display standard target.

    target: "60-50-50-100"  →  CMYK 60/50/50/100  (WS Display standard)
            "75-75-75-100"  →  CMYK 75/75/75/100
            "100k" / "75x3" accepted as legacy aliases.
            "0-0-0-100"     →  pure 100K: the production mesh KFPX step
                               "Correct To 100K-black" (rich blacks → 0/0/0/100,
                               CMYK only, using that KFPX's source list).

    Only the main page content stream is modified (k, K, rg, RG, g, G operators).
    Raster images are skipped. Form XObjects inside the page are also processed.
    """
    pure_k = (target == "0-0-0-100")
    if pure_k:
        tgt, sources = (0.0, 0.0, 0.0, 1.0), _BLACK_SOURCES_100K
    else:
        tgt, sources = _PREFLIGHT_TARGETS.get(target, _PREFLIGHT_TARGETS["60-50-50-100"]), None
    doc = fitz.open(input_path)
    done = set()

    for page in doc:
        page.clean_contents()
        ci = doc.xref_get_key(page.xref, "Contents")
        if ci[0] == "xref":
            c_xref = int(ci[1].split()[0])
            if c_xref not in done:
                raw = doc.xref_stream(c_xref)
                if raw:
                    new = _bv_recolor(raw, tgt, sources, not pure_k)
                    if new != raw:
                        doc.update_stream(c_xref, new)
                done.add(c_xref)
        # Also process Form XObjects in page resources
        try:
            for item in page.get_xobjects():
                xref = item[0]
                if xref in done: continue
                if doc.xref_get_key(xref, "Subtype")[1] == "/Form":
                    raw = doc.xref_stream(xref)
                    if raw:
                        new = _bv_recolor(raw, tgt, sources, not pure_k)
                        if new != raw:
                            doc.update_stream(xref, new)
                done.add(xref)
        except Exception:
            pass

    save_pdf(doc, output_path)
    doc.close()
    print(f"  adjust_black_vectors → {target}: {output_path}")


# ---------------------------------------------------------------------------
# SPOT COLOR REMAP  (ffeat: MapSpotColors)
# ---------------------------------------------------------------------------

import re as _re
_WHITE_SPOT_PAT = _re.compile(r'(?i).*white.*')


def remap_white_spot_colors(input_path: str, output_path: str) -> None:
    """
    Replicates: MapSpotColors "Remap spot color using the word 'white' to CMYK white"
    Finds Separation colorspaces whose name matches (?i).*white.* on any page
    and replaces their tint function with one that always outputs CMYK (0, 0, 0, 0).
    Applies to vector and text objects.
    """
    reader = PdfReader(input_path)
    writer = PdfWriter()
    writer.clone_reader_document_root(reader)

    def _zero_tint_fn():
        """Type 2 exponential function: tint→[0,0,0,0] for DeviceCMYK."""
        return DictionaryObject({
            NameObject("/FunctionType"): NumberObject(2),
            NameObject("/Domain"):  ArrayObject([FloatObject(0.0), FloatObject(1.0)]),
            NameObject("/C0"):      ArrayObject([FloatObject(0.0)] * 4),
            NameObject("/C1"):      ArrayObject([FloatObject(0.0)] * 4),
            NameObject("/N"):       NumberObject(1),
        })

    remapped = set()

    for page in writer.pages:
        res = page.get("/Resources")
        if not res or "/ColorSpace" not in res:
            continue
        cs_dict = res["/ColorSpace"]
        for key in list(cs_dict.keys()):
            cs_obj = cs_dict[key]
            # Resolve indirect refs
            if hasattr(cs_obj, "get_object"):
                cs_obj = cs_obj.get_object()
            if not isinstance(cs_obj, ArrayObject) or len(cs_obj) < 2:
                continue
            if str(cs_obj[0]) != "/Separation":
                continue
            raw_name = cs_obj[1]
            spot_name = str(raw_name).lstrip("/")
            if not _WHITE_SPOT_PAT.match(spot_name):
                continue
            new_cs = ArrayObject([
                NameObject("/Separation"),
                raw_name,
                NameObject("/DeviceCMYK"),
                _zero_tint_fn(),
            ])
            cs_dict[NameObject(key)] = new_cs
            remapped.add(spot_name)

    with open(output_path, "wb") as f:
        writer.write(f)

    if remapped:
        print(f"  remap_white_spot_colors: remapped {remapped} → CMYK 0,0,0,0")
    else:
        print(f"  remap_white_spot_colors: no white spot colors found")
    print(f"  → {output_path}")


# ---------------------------------------------------------------------------
# LAB → CMYK CONVERSION  (ffeat: CCDestination / CCSettings)
# ---------------------------------------------------------------------------

def _lab_to_cmyk_approx(L: float, a: float, b: float):
    """
    CIE L*a*b* (D50 illuminant) → CMYK.
    Approximation via XYZ → linear sRGB → CMYK (no ICC profile required).
    L in [0,100], a/b in [-128,127].
    Returns (c, m, y, k) each in [0.0, 1.0].
    """
    # Lab → XYZ  (D50 whitepoint: Xn=0.9642, Yn=1.0000, Zn=0.8251)
    fy = (L + 16.0) / 116.0
    fx = a / 500.0 + fy
    fz = fy - b / 200.0

    def _f_inv(t):
        return t ** 3 if t > 0.20690 else (t - 16.0 / 116.0) / 7.787

    X = 0.9642 * _f_inv(fx)
    Y = 1.0000 * _f_inv(fy)
    Z = 0.8251 * _f_inv(fz)

    # XYZ (D50) → linear sRGB  (D50-adapted sRGB matrix)
    r_lin =  3.1338561 * X - 1.6168667 * Y - 0.4906146 * Z
    g_lin = -0.9787684 * X + 1.9161415 * Y + 0.0334540 * Z
    b_lin =  0.0719453 * X - 0.2289914 * Y + 1.4052427 * Z

    def _gamma(v):
        v = max(0.0, min(1.0, v))
        return 12.92 * v if v <= 0.0031308 else 1.055 * (v ** (1.0 / 2.4)) - 0.055

    r, g, b_ = _gamma(r_lin), _gamma(g_lin), _gamma(b_lin)

    # sRGB → CMYK
    k = 1.0 - max(r, g, b_)
    if k >= 1.0:
        return 0.0, 0.0, 0.0, 1.0
    inv = 1.0 / (1.0 - k)
    c = max(0.0, min(1.0, (1.0 - r  - k) * inv))
    m = max(0.0, min(1.0, (1.0 - g  - k) * inv))
    y = max(0.0, min(1.0, (1.0 - b_ - k) * inv))
    k = max(0.0, min(1.0, k))
    return c, m, y, k


def _lab_recolor(data: bytes, fill_labs: set, stroke_labs: set) -> bytes:
    """
    Rewrite a PDF content stream, converting Lab fill/stroke colors to CMYK.

    fill_labs  / stroke_labs : sets of b'/Name' bytes for Lab colorspaces active
                               on the current fill / stroke channel.

    Handles:
      /LabName cs  → /DeviceCMYK cs   (fill colorspace switch)
      /LabName CS  → /DeviceCMYK CS   (stroke colorspace switch)
      L a b scn/sc → C M Y K scn/sc  (fill color, 3→4 values)
      L a b SCN/SC → C M Y K SCN/SC  (stroke color, 3→4 values)
    """
    tokens = _bv_tokenize(data)
    out = list(tokens)

    fill_is_lab   = False
    stroke_is_lab = False

    i = 0
    while i < len(out):
        tok_type, tok_raw = out[i]

        if tok_type != 'op':
            i += 1
            continue

        op = tok_raw.strip()

        # ── Colorspace operators ──────────────────────────────────────────────
        if op in (b'cs', b'CS'):
            # Find the preceding name token
            j = i - 1
            while j >= 0 and out[j][0] == 'ws':
                j -= 1
            if j >= 0 and out[j][0] == 'name':
                name_b = out[j][1].strip()
                is_lab = name_b in (fill_labs | stroke_labs)
                if op == b'cs':
                    fill_is_lab = is_lab
                else:
                    stroke_is_lab = is_lab
                if is_lab:
                    out[j] = ('name', b'/DeviceCMYK')
            i += 1
            continue

        # Reset CS tracking on direct colorspace ops
        if op in (b'g', b'rg', b'k'):
            fill_is_lab = False
        elif op in (b'G', b'RG', b'K'):
            stroke_is_lab = False

        # ── Color value operators ─────────────────────────────────────────────
        want_lab = (op in (b'scn', b'sc') and fill_is_lab) or \
                   (op in (b'SCN', b'SC') and stroke_is_lab)

        if want_lab:
            # Scan back for exactly 3 preceding num tokens
            num_pos = []
            j = i - 1
            while j >= 0 and len(num_pos) < 3:
                if out[j][0] == 'num':
                    num_pos.insert(0, j)
                elif out[j][0] != 'ws':
                    break
                j -= 1

            if len(num_pos) == 3:
                try:
                    L_val = float(out[num_pos[0]][1])
                    a_val = float(out[num_pos[1]][1])
                    b_val = float(out[num_pos[2]][1])
                    c, m, y, k = _lab_to_cmyk_approx(L_val, a_val, b_val)
                    out[num_pos[0]] = ('num', _bv_fmt(c))
                    out[num_pos[1]] = ('num', _bv_fmt(m))
                    out[num_pos[2]] = ('num', _bv_fmt(y))
                    # Replace the op token with K-value + space + op
                    out[i] = ('num', _bv_fmt(k))
                    out.insert(i + 1, ('ws', b' '))
                    out.insert(i + 2, ('op', op))
                    i += 3
                    continue
                except (ValueError, IndexError):
                    pass

        i += 1

    return b"".join(raw for _, raw in out)


# ---------------------------------------------------------------------------
# TEMPLATE SPOT COLOR → CMYK CONVERSION
# ---------------------------------------------------------------------------

# Exact spot color names (as they appear in WS Display template PDFs) mapped
# to target CMYK values in 0-100 scale.
# PDF encodes spaces as #20 in name tokens — we handle that automatically.
TEMPLATE_COLOR_CMYK: dict = {
    "Yellow Template Layer":       (4,  0,  93, 0),
    "Blue Template Layer":         (67, 1,  0,  0),
    "Red Template Layer":          (0,  99, 97, 0),
    "Black Template Layer":        (70, 67, 64, 74),
    "Valance Blue Template Layer": (79, 23, 18, 0),
}


def convert_template_colors_to_cmyk(input_path: str, output_path: str) -> None:
    """
    Converts WS Display template spot colors to DeviceCMYK.

    Scans ALL xref objects directly (via fitz) so it catches Separation
    colorspaces regardless of whether they live on a page's /Resources,
    an inherited parent node, or a Form XObject — which pypdf page-walks miss.

    The spot color NAME is preserved; only the alternate colorspace and
    tint function are replaced (DeviceRGB → DeviceCMYK with target values).
    """
    # Build lookup keyed by PDF-encoded name (spaces → #20)
    encoded_map = {
        name.replace(" ", "#20"): (c, m, y, k)
        for name, (c, m, y, k) in TEMPLATE_COLOR_CMYK.items()
    }

    doc = fitz.open(input_path)
    converted = {}

    for xref in range(1, doc.xref_length()):
        try:
            obj_str = doc.xref_object(xref, compressed=False)
        except Exception:
            continue

        if "/Separation" not in obj_str:
            continue

        for enc_name, (c, m, y, k) in encoded_map.items():
            if f"/{enc_name}" not in obj_str:
                continue
            # Replace the whole Separation array with a DeviceCMYK version
            c0 = c / 100.0;  m0 = m / 100.0;  y0 = y / 100.0;  k0 = k / 100.0
            new_obj = (
                f"[ /Separation /{enc_name} /DeviceCMYK\n"
                f"  << /FunctionType 2 /Domain [ 0 1 ]\n"
                f"     /C0 [ 0 0 0 0 ]\n"
                f"     /C1 [ {c0:.5f} {m0:.5f} {y0:.5f} {k0:.5f} ]\n"
                f"     /N 1 >> ]"
            )
            doc.update_object(xref, new_obj)
            converted[enc_name.replace("#20", " ")] = (c, m, y, k)
            break

    # ── Patch content streams: insert '1 scn' after '/CSx cs' where tint is
    #    not explicitly set.  Per spec the initial tint after 'cs' is 1.0, but
    #    Chrome/PDFium resets to 0 (white) — so we make the tint explicit.
    # Run unconditionally: color names in this file may differ from our lookup
    # table, but the scn fix is safe on any Separation-based content stream.
    if True:
        import re as _re_scn
        _scn_pat = _re_scn.compile(
            rb'(/CS\d+\s+cs)(?![ \t\r\n]+[\d.]+[ \t\r\n]+scn)'
        )
        for _pg in doc:
            _ck = doc.xref_get_key(_pg.xref, "Contents")
            if _ck[0] == "null":
                continue
            _val = _ck[1]
            if _val.startswith("["):
                _cxrefs = [int(x) for x in _re_scn.findall(r'(\d+)\s+0\s+R', _val)]
            else:
                _cxrefs = [int(_val.split()[0])]
            for _cx in _cxrefs:
                try:
                    _raw = doc.xref_stream(_cx)
                    if _raw:
                        _patched = _scn_pat.sub(rb'\1\n1 scn', _raw)
                        if _patched != _raw:
                            doc.update_stream(_cx, _patched)
                except Exception:
                    pass
            # Also patch any Form XObjects on this page
            try:
                for _n, _t, _xr in _pg.get_xobjects():
                    _raw = doc.xref_stream(_xr)
                    if _raw:
                        _patched = _scn_pat.sub(rb'\1\n1 scn', _raw)
                        if _patched != _raw:
                            doc.update_stream(_xr, _patched)
            except Exception:
                pass

    save_pdf(doc, output_path)
    doc.close()

    if converted:
        for name, (c, m, y, k) in converted.items():
            print(f"  convert_template_colors: '{name}' → CMYK {c}/{m}/{y}/{k}")
    else:
        print("  convert_template_colors: no template spot colors found")
    print(f"  → {output_path}")


def convert_lab_to_cmyk(input_path: str, output_path: str) -> None:
    """
    Replicates: CCSettings/CCDestination "Convert LAB to CMYK"
    Finds named Lab colorspaces in each page's resources, converts vector/text
    Lab color operators in content streams to DeviceCMYK equivalents.
    Lab images are also re-encoded to CMYK via PyMuPDF Pixmap conversion.
    """
    # ── Step 1: find Lab colorspace names per page (using pypdf) ─────────────
    reader = PdfReader(input_path)
    page_lab_names: list[set] = []   # one set of b'/Name' per page

    for page in reader.pages:
        labs: set = set()
        res = page.get("/Resources")
        if res:
            cs_dict = res.get("/ColorSpace")
            if cs_dict:
                for key, cs_obj in cs_dict.items():
                    if hasattr(cs_obj, "get_object"):
                        cs_obj = cs_obj.get_object()
                    if isinstance(cs_obj, ArrayObject) and len(cs_obj) >= 1:
                        cs_type = str(cs_obj[0])
                        if cs_type == "/Lab":
                            labs.add(key.encode() if isinstance(key, str) else key)
        page_lab_names.append(labs)

    has_lab = any(page_lab_names)

    # ── Step 2: rewrite content streams (using fitz) ──────────────────────────
    doc = fitz.open(input_path)
    converted_pages = 0

    for page_idx, page in enumerate(doc):
        labs = page_lab_names[page_idx]
        if not labs:
            continue

        page.clean_contents()

        # Main page content stream
        contents_key = doc.xref_get_key(page.xref, "Contents")
        if contents_key[0] != "null":
            # May be single xref or array
            val = contents_key[1]
            if val.startswith("["):
                # Array of streams — collect xrefs
                import re as _re2
                xrefs = [int(x) for x in _re2.findall(r'(\d+)\s+0\s+R', val)]
            else:
                xrefs = [int(val.split()[0])]

            for c_xref in xrefs:
                raw = doc.xref_stream(c_xref)
                if raw:
                    new = _lab_recolor(raw, labs, labs)
                    if new != raw:
                        doc.update_stream(c_xref, new)

        # Form XObjects (best effort)
        try:
            for _name, _type, xref in page.get_xobjects():
                raw = doc.xref_stream(xref)
                if raw:
                    new = _lab_recolor(raw, labs, labs)
                    if new != raw:
                        doc.update_stream(xref, new)
        except Exception:
            pass

        converted_pages += 1

    # ── Step 3: Lab images → CMYK via Pixmap ─────────────────────────────────
    if has_lab:
        cmyk_cs = fitz.Colorspace(fitz.CS_CMYK)
        for page in doc:
            for img_info in page.get_images(full=True):
                xref = img_info[0]
                try:
                    pix = fitz.Pixmap(doc, xref)
                    if pix.colorspace and pix.colorspace.name == "Lab":
                        pix_cmyk = fitz.Pixmap(cmyk_cs, pix)
                        doc.update_stream(xref, pix_cmyk.tobytes("png"))
                        pix_cmyk = None
                    pix = None
                except Exception:
                    pass

    save_pdf(doc, output_path)
    doc.close()

    if has_lab:
        print(f"  convert_lab_to_cmyk: converted {converted_pages} page(s) → {output_path}")
    else:
        print(f"  convert_lab_to_cmyk: no Lab colorspaces found, file copied")


# ---------------------------------------------------------------------------
# Recipe runner  (preflight → proof JPEG → finishing → cutpath)
# ---------------------------------------------------------------------------

def apply_finishing(input_path: str, output_path: str, finishing: dict) -> None:
    """
    Apply finishing indicators to a PDF proof.

    finishing dict types:
      {"type": "hem_top_bottom",       "top_inch": 1.0,  "bottom_inch": 1.0}
      {"type": "hem_top_bottom_black", "top_inch": 2.5,  "bottom_inch": 2.5}
      {"type": "thru_cut_only"}

    hem_top_bottom:
      - Expands the page by top_inch/bottom_inch to show pole pocket/hem area
      - Draws a dashed black fold line at the original TrimBox edge
      - Draws a magenta thru-cut line at the outer edge

    hem_top_bottom_black:
      - Same as hem_top_bottom but fills the hem bands with a near-black rectangle
        (used on narrow banners with a pre-printed black header/footer)

    thru_cut_only:
      - No enlargement; draws a black TrimBox stroke + magenta outer cut line
    """
    ftype    = finishing.get("type", "")
    top_in   = finishing.get("top_inch", 0.0)
    bot_in   = finishing.get("bottom_inch", 0.0)
    TOP_PT   = top_in * 72.0
    BOT_PT   = bot_in * 72.0

    BLACK     = (0, 0, 0)
    THRU_CUT  = (1, 0, 1)          # magenta = 0C 100M 0Y 0K
    DARK_FILL = (0.05, 0.05, 0.05) # near-black hem fill

    src = fitz.open(input_path)
    dst = fitz.open()
    _cut_rects = []

    for pno in range(len(src)):
        src_page = src[pno]
        w = src_page.rect.width
        h = src_page.rect.height

        if ftype in ("hem_top_bottom", "hem_top_bottom_black"):
            # Bleed-aware: customers may upload with or without bleed.  Add only what
            # is missing: band = clamp(base_height + bottom_inch - page_height, 0, bottom_inch)
            if finishing.get("bleed_aware") and finishing.get("base_height_inch"):
                target_h = float(finishing["base_height_inch"]) + bot_in
                BOT_PT   = max(0.0, min(bot_in, target_h - h / 72.0)) * 72.0
                if BOT_PT < 0.5:
                    BOT_PT = 0.0
            new_h    = h + TOP_PT + BOT_PT
            new_page = dst.new_page(width=w, height=new_h)

            # Place original content in the middle zone
            new_page.show_pdf_page(fitz.Rect(0, TOP_PT, w, TOP_PT + h), src, pno)

            # Fill hem bands with dark rectangle (black finish variant)
            if ftype == "hem_top_bottom_black":
                if TOP_PT > 0:
                    new_page.draw_rect(fitz.Rect(0, 0, w, TOP_PT),
                                       color=None, fill=DARK_FILL, overlay=False)
                if BOT_PT > 0:
                    new_page.draw_rect(fitz.Rect(0, TOP_PT + h, w, new_h),
                                       color=None, fill=DARK_FILL, overlay=False)

            # Dashed fold line at top (recipes can turn it off with "fold_lines": false)
            if TOP_PT > 0 and finishing.get("fold_lines", True):
                new_page.draw_line(fitz.Point(0, TOP_PT), fitz.Point(w, TOP_PT),
                                   color=BLACK, width=0.75, dashes="[6 4] 0")
            # Dashed fold line at bottom
            if BOT_PT > 0 and finishing.get("fold_lines", True):
                new_page.draw_line(fitz.Point(0, TOP_PT + h), fitz.Point(w, TOP_PT + h),
                                   color=BLACK, width=0.75, dashes="[6 4] 0")

            if finishing.get("trim_stroke"):
                # thin black stroke on the original page (TrimBox) edge, inside the hem bands
                new_page.draw_rect(fitz.Rect(0, TOP_PT, w, TOP_PT + h), color=BLACK,
                                   width=float(finishing["trim_stroke"]))

            if finishing.get("cut_spot"):
                # Cutter line = Separation spot (e.g. "BleedBox") stroked around the
                # ARTWORK area (page minus the added hem band), added after save.
                _cy0 = 0.0   # cut around the whole finished page: art + bleed + leader panel
                _cut_rects.append((0.0, _cy0, w, new_h if finishing.get("cut_full_page") else new_h - TOP_PT))
            else:
                # Thru-cut line at outer edge
                new_page.draw_rect(fitz.Rect(0.5, 0.5, w - 0.5, new_h - 0.5),
                                   color=THRU_CUT, width=0.75)

        elif ftype == "flag_label":
            # Flag finishing: keep original page size.
            # Labels are NOT added here — they are inserted directly onto tmp_finished
            # in run_recipe() AFTER all other stamping, so they render on top of
            # the finishing cutpath's white mask fill.
            new_page = dst.new_page(width=w, height=h)
            new_page.show_pdf_page(fitz.Rect(0, 0, w, h), src, pno)

        elif ftype == "split_panels":
            # Skybox squares etc.: art holds N panels side by side (e.g. 120x14" = 2 x 60x14").
            # Output = one page per panel, each scaled up (scale 2.0 = 200%), with a 100K
            # border and the thru-cut spot border drawn around each page (as production).
            _n   = int(finishing.get("panels", 2))
            _sc  = float(finishing.get("scale", 2.0))
            _pw  = w / _n
            _ord = list(range(_n))
            if finishing.get("reverse"):
                _ord.reverse()
            _uu = bool(finishing.get("user_unit"))   # scale via /UserUnit (pages > 200" in Acrobat)
            _geo = 1.0 if _uu else _sc                # geometry multiplier actually baked in
            _W, _H = _pw * _geo, h * _geo
            _lw = float((finishing.get("cut_spot") or {}).get("width_pt", 1.0 * _geo))
            for _k in _ord:
                _np = dst.new_page(width=_W, height=_H)
                _np.show_pdf_page(fitz.Rect(0, 0, _W, _H), src, pno,
                                  clip=fitz.Rect(_k * _pw, 0, (_k + 1) * _pw, h))
                if finishing.get("black_stroke", True):
                    _np.draw_rect(fitz.Rect(0, 0, _W, _H), color=(0, 0, 0, 1), width=_lw)
                if _uu:
                    dst.xref_set_key(_np.xref, "UserUnit", str(_sc))
                _cut_rects.append((0.0, 0.0, _W, _H))

        elif ftype == "split_stack":
            # Double-sided return walls etc.: art holds N panels stacked top-to-bottom
            # (e.g. 96x180 = 2 x 96x90). Output = one page per panel, FIRST page = BOTTOM
            # slice (KFPX: odd pages TrimBox at the bottom, even pages above it).
            # Per-page cutpaths are stamped later (2-page impose_cutpath PDF).
            _n  = int(finishing.get("panels", 2))
            _ph = h / _n
            _ord = list(range(_n))              # 0 = bottom slice
            if finishing.get("top_first"):
                _ord.reverse()
            for _k in _ord:
                _np = dst.new_page(width=w, height=_ph)
                _np.show_pdf_page(fitz.Rect(0, 0, w, _ph), src, pno,
                                  clip=fitz.Rect(0, h - (_k + 1) * _ph, w, h - _k * _ph))

        elif ftype == "slice_pages":
            # Generic multi-page slicer (KFPX "Set trimbox for both pages" + "scale to WxH"):
            # one output page per entry in "pages"; src_in = [x, y, w, h] in inches, PDF
            # lower-left origin. Optional "out_in": [W, H] stretches every page to that
            # size (>200" outputs use /UserUnit (raw page max 200in, as Callas) so Acrobat/RIP open them at full size).
            _outs = finishing.get("out_in")
            _pgsz = finishing.get("page_in")     # optional fixed page size (KFPX sheet), art placed via dst_in
            for _pg in finishing.get("pages", []):
                _outs = _pg.get("out_in") or finishing.get("out_in")   # per-page scale-up override
                _sx, _sy, _sw, _sh = [float(v) * 72.0 for v in _pg["src_in"]]
                _ow, _oh = _sw, _sh
                _uu = 1.0
                if _pgsz:
                    _pw2, _ph2 = float(_pgsz[0]) * 72.0, float(_pgsz[1]) * 72.0
                    _dx, _dy, _dw, _dh = [float(v) * 72.0 for v in _pg.get("dst_in", [(float(_pgsz[0]) - _pg["src_in"][2]) / 2, (float(_pgsz[1]) - _pg["src_in"][3]) / 2, _pg["src_in"][2], _pg["src_in"][3]])]
                    _np = dst.new_page(width=_pw2, height=_ph2)
                    _np.show_pdf_page(fitz.Rect(_dx, _ph2 - _dy - _dh, _dx + _dw, _ph2 - _dy), src, pno,
                                      clip=fitz.Rect(_sx, h - _sy - _sh, _sx + _sw, h - _sy),
                                      keep_proportion=False)
                    continue
                if _outs:
                    _ow, _oh = float(_outs[0]) * 72.0, float(_outs[1]) * 72.0
                    if max(_ow, _oh) > 200 * 72.0:
                        _uu = max(_ow, _oh) / (200 * 72.0)   # raw page max 200" like Callas
                        _ow, _oh = _ow / _uu, _oh / _uu
                _np = dst.new_page(width=_ow, height=_oh)
                _np.show_pdf_page(fitz.Rect(0, 0, _ow, _oh), src, pno,
                                  clip=fitz.Rect(_sx, h - _sy - _sh, _sx + _sw, h - _sy),
                                  keep_proportion=False)
                if _uu != 1.0:
                    dst.xref_set_key(_np.xref, "UserUnit", str(_uu))

        elif ftype == "thru_cut_only":
            new_page = dst.new_page(width=w, height=h)
            new_page.show_pdf_page(fitz.Rect(0, 0, w, h), src, pno)
            # Black stroke at TrimBox edge
            new_page.draw_rect(fitz.Rect(0.5, 0.5, w - 0.5, h - 0.5),
                               color=BLACK, width=0.5)
            # Magenta thru-cut at outer edge
            new_page.draw_rect(fitz.Rect(0, 0, w, h),
                               color=THRU_CUT, width=1.0)
        else:
            # Unknown type — pass through unchanged
            new_page = dst.new_page(width=w, height=h)
            new_page.show_pdf_page(fitz.Rect(0, 0, w, h), src, pno)

    dst.save(output_path, deflate=True, garbage=4)
    dst.close()
    src.close()

    _cs = finishing.get("cut_spot") if ftype in ("hem_top_bottom", "hem_top_bottom_black", "split_panels") else None
    if _cs and _cut_rects:
        import os as _os
        _tmp_cut = output_path + ".cut.pdf"
        add_cropbox_stroke(output_path, _tmp_cut,
                           stroke_width_pt=float(_cs.get("width_pt", 0.25)),
                           spot_name=_cs.get("name", "BleedBox"), rects=_cut_rects)
        _os.replace(_tmp_cut, output_path)


def impose_panels(input_path: str, output_path: str, finishing: dict) -> None:
    """
    Spot-color-safe imposition via pypdf (no fitz rendering pipeline).

    Uses PDF content-stream operators (q/Q, re W n, cm) to clip and transform
    each panel directly, so Separation colorspaces (Template Blue, Cut Contour,
    etc.) pass through unchanged — no rasterisation, no resource stripping.

    finishing dict format:
    {
      "type": "impose",
      "output_size_in": [width_in, height_in],
      "panels": [
        {
          "name":   "center",
          "src_in": [x, y, w, h],  # crop region in inches, PDF lower-left origin
          "dst_in": [x, y, w, h],  # destination in inches, PDF lower-left origin
          "rotate": 270            # 0 | 90 (CCW) | 180 | 270 (CW)
        },
        ...
      ]
    }
    All coordinates use PDF convention: y=0 at bottom, y increases upward.

    Multi-sheet output: replace "panels" with "pages", one entry per output sheet:
      "pages": [ {"panels": [...]}, {"panels": [...]} ]
    Every sheet is imposed from the first page of the input and shares output_size_in.

    Half-size products: add "scale_percent": 200.  run_recipe() scales the finished sheets
    up as its very last step, so the panels AND the impose_cutpath stay at template size.
    """
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import (
        ArrayObject, DecodedStreamObject, NameObject, RectangleObject,
    )

    out_size = finishing.get("output_size_in", [90, 106])
    out_w_pt = out_size[0] * 72.0
    out_h_pt = out_size[1] * 72.0
    sheets   = [pg.get("panels", []) for pg in (finishing.get("pages") or [])]
    if not sheets:                                   # single-sheet profile (the usual case)
        sheets = [finishing.get("panels", [])]

    reader = PdfReader(input_path)
    src_page = reader.pages[0]

    # ── Concatenate all content-stream bytes from the source page ─────────────
    def _content_bytes(page) -> bytes:
        if "/Contents" not in page:
            return b""
        obj = page["/Contents"]
        if hasattr(obj, "get_object"):
            obj = obj.get_object()
        if isinstance(obj, ArrayObject):
            chunks = []
            for ref in obj:
                s = ref.get_object() if hasattr(ref, "get_object") else ref
                if hasattr(s, "get_data"):
                    chunks.append(s.get_data())
            return b" ".join(chunks)
        return obj.get_data() if hasattr(obj, "get_data") else b""

    # ── Copy source page into writer so all resources (spot colours, fonts,
    #    XObjects) are embedded and referenced from the same document.
    #    We then repurpose that page as the output page — resources stay intact.
    writer = PdfWriter()
    writer.append(reader, pages=[0])            # page 0 → writer page 0
    out_page = writer.pages[0]
    src_bytes = _content_bytes(out_page)        # grab raw content BEFORE clearing

    # ── Patch Separation colorspace tint: normalise to '1 scn' after '/CSx cs'.
    #    Chrome/PDFium defaults tint=0 (invisible) unless explicitly set, and also
    #    misparsed double-space variants like '1  scn'.  This pattern unconditionally
    #    rewrites any existing tint+scn (or adds one if absent) to a clean '1 scn'.
    import re as _re_imp
    _imp_scn_pat = _re_imp.compile(
        rb'(/CS\d+\s+cs)(?:\s+[\d.]+\s+scn\b)?'
    )
    src_bytes = _imp_scn_pat.sub(rb'\1 1 scn', src_bytes)

    # Resize to output sheet
    out_page.mediabox = RectangleObject([0, 0, out_w_pt, out_h_pt])
    out_page.cropbox  = RectangleObject([0, 0, out_w_pt, out_h_pt])
    for box in ("/TrimBox", "/BleedBox", "/ArtBox"):
        if box in out_page:
            del out_page[NameObject(box)]

    # ── Build one clipped+transformed copy of the source per panel ────────────
    # PDF matrix [a b c d e f]: x' = a·x + c·y + e,  y' = b·x + d·y + f
    #
    # Derivation (all in PDF y-up coords, values in points):
    #   rotate=0:   scale(dw/sw, dh/sh), translate crop-origin to dst-origin
    #   rotate=270: 90° CW — source w/h swap; x'=y·(dw/sh), y'=-x·(dh/sw)
    #   rotate=90:  90° CCW — x'=-y·(dw/sh), y'=x·(dh/sw)
    #   rotate=180: flip both axes
    #
    # Draw order: profile list order — endcaps first, center last (on top).
    # For fitted throws, the center panel sits on top; endcaps show through
    # in the areas where the center panel's rotated crop has no content.
    # Extra sheets are new pages pointing at the same resources as the first one.
    # (writer.add_page(out_page) would return the SAME page object, so every sheet
    # would end up showing the last sheet's layout.)
    sheet_pages = [out_page]
    for _ in sheets[1:]:
        extra = writer.add_blank_page(width=out_w_pt, height=out_h_pt)
        for key in ("/Resources", "/Group"):
            if key in out_page:
                extra[NameObject(key)] = out_page.raw_get(key)
        sheet_pages.append(extra)

    for sheet_page, sheet_panels in zip(sheet_pages, sheets):
        parts = []
        for panel in sheet_panels:
            sx, sy, sw, sh = [v * 72.0 for v in panel["src_in"]]
            dx, dy, dw, dh = [v * 72.0 for v in panel["dst_in"]]
            rotate = int(panel.get("rotate", 0))

            if rotate == 0:
                ss, ts = dw / sw, dh / sh
                a, b, c, d = ss,   0.0, 0.0, ts
                e, f       = dx - sx * ss,        dy - sy * ts

            elif rotate == 270:       # 90° CW  (most common for fitted throws)
                ss, ts = dw / sh, dh / sw
                a, b, c, d = 0.0, -ts, ss, 0.0
                e, f       = dx - sy * ss,         dy + (sx + sw) * ts

            elif rotate == 90:        # 90° CCW
                ss, ts = dw / sh, dh / sw
                a, b, c, d = 0.0,  ts, -ss, 0.0
                e, f       = dx + (sy + sh) * ss,  dy - sx * ts

            elif rotate == 180:
                ss, ts = dw / sw, dh / sh
                a, b, c, d = -ss, 0.0, 0.0, -ts
                e, f       = dx + (sx + sw) * ss,  dy + (sy + sh) * ts

            else:                     # unsupported rotation — pass through as-is
                ss, ts = dw / sw, dh / sh
                a, b, c, d = ss,   0.0, 0.0, ts
                e, f       = dx - sx * ss,         dy - sy * ts

            header = (
                f"q\n"
                f"{dx:.4f} {dy:.4f} {dw:.4f} {dh:.4f} re W n\n"
                f"{a:.6f} {b:.6f} {c:.6f} {d:.6f} {e:.4f} {f:.4f} cm\n"
            ).encode()
            parts.append(header + src_bytes + b"\nQ\n")

        # ── Replace page /Contents with the imposed stream ────────────────────────
        new_cs = DecodedStreamObject()
        new_cs.set_data(b"".join(parts))
        sheet_page[NameObject("/Contents")] = writer._add_object(new_cs)

    with open(output_path, "wb") as fh:
        writer.write(fh)

    print(f"  impose_panels (pypdf, spot-color-safe) → {output_path}")


def preflight_colors(input_path: str, output_path: str, target: str,
                     status_cb=None) -> None:
    """Recipe preflight colour chain, in Callas KFPX order:
    white spots → Lab→CMYK → black adjustment → template spots → CMYK."""
    import tempfile
    _step = status_cb or (lambda msg: None)
    tmp_a = tempfile.mktemp(suffix=".pdf")
    tmp_b = tempfile.mktemp(suffix=".pdf")
    tmp_c = tempfile.mktemp(suffix=".pdf")
    _step("🎨 Remapping white spot colors…")
    remap_white_spot_colors(input_path, tmp_a)
    _step("🔬 Converting Lab → CMYK…")
    convert_lab_to_cmyk(tmp_a, tmp_b)
    _step(f"⚫ Adjusting vector blacks → {target}…")
    adjust_black_vectors(tmp_b, tmp_c, target=target)
    _step("🎨 Converting template spot colors → CMYK…")
    convert_template_colors_to_cmyk(tmp_c, output_path)


# ── Order block (Code 128 barcode + order text in the bleed) ──────────────────
_CODE128_PATTERNS = ['11011001100', '11001101100', '11001100110', '10010011000', '10010001100', '10001001100', '10011001000', '10011000100', '10001100100', '11001001000', '11001000100', '11000100100', '10110011100', '10011011100', '10011001110', '10111001100', '10011101100', '10011100110', '11001110010', '11001011100', '11001001110', '11011100100', '11001110100', '11101101110', '11101001100', '11100101100', '11100100110', '11101100100', '11100110100', '11100110010', '11011011000', '11011000110', '11000110110', '10100011000', '10001011000', '10001000110', '10110001000', '10001101000', '10001100010', '11010001000', '11000101000', '11000100010', '10110111000', '10110001110', '10001101110', '10111011000', '10111000110', '10001110110', '11101110110', '11010001110', '11000101110', '11011101000', '11011100010', '11011101110', '11101011000', '11101000110', '11100010110', '11101101000', '11101100010', '11100011010', '11101111010', '11001000010', '11110001010', '10100110000', '10100001100', '10010110000', '10010000110', '10000101100', '10000100110', '10110010000', '10110000100', '10011010000', '10011000010', '10000110100', '10000110010', '11000010010', '11001010000', '11110111010', '11000010100', '10001111010', '10100111100', '10010111100', '10010011110', '10111100100', '10011110100', '10011110010', '11110100100', '11110010100', '11110010010', '11011011110', '11011110110', '11110110110', '10101111000', '10100011110', '10001011110', '10111101000', '10111100010', '11110101000', '11110100010', '10111011110', '10111101110', '11101011110', '11110101110', '11010000100', '11010010000', '11010011100']
_CODE128_STOP = "1100011101011"


def _code128_bits(text: str, fnc1: bool = True) -> str:
    """Code 128-B bit string ("1" = bar module) for text, optionally led by FNC1
    (production's retractable barcode is FNC1 + order name, start code B)."""
    codes = [104]
    if fnc1:
        codes.append(102)
    for ch in text:
        c = ord(ch) - 32
        if not 0 <= c <= 94:
            raise ValueError(f"Character {ch!r} cannot be encoded in Code 128-B")
        codes.append(c)
    chk = (codes[0] + sum(i * c for i, c in enumerate(codes[1:], start=1))) % 103
    return "".join(_CODE128_PATTERNS[c] for c in codes + [chk]) + _CODE128_STOP


def stamp_order_block(input_path: str, output_path: str, text: str,
                      x_pt: float = 36.0, y_pt: float = 90.0,
                      width_pt: float = 216.0, bar_height_pt: float = 45.333,
                      font_size: float = 24.0, module_pt: float = 12.0 / 11.0) -> None:
    """
    Stamp production's order block: a Code 128 barcode with the order text centred
    beneath it, lower-left of the page (x_pt/y_pt measured from the page's
    lower-left corner; block is width_pt wide, bars sit 26.67pt above y_pt).
    Drawn as 100% registration black (C=M=Y=K=100), like the KFPX output.
    """
    bits = _code128_bits(text)
    doc = fitz.open(input_path)
    for page in doc:
        h = page.rect.height
        shape = page.new_shape()
        n = len(bits)
        x0 = x_pt + (width_pt - n * module_pt) / 2.0
        y_bot = h - (y_pt + 72.0 - bar_height_pt)        # lower edge of bars (fitz y-down)
        y_top = y_bot - bar_height_pt
        i = 0
        while i < n:
            if bits[i] == "1":
                j = i
                while j < n and bits[j] == "1":
                    j += 1
                shape.draw_rect(fitz.Rect(x0 + i * module_pt, y_top, x0 + j * module_pt, y_bot))
                i = j
            else:
                i += 1
        shape.finish(fill=(1, 1, 1, 1), color=None)
        tw = fitz.get_text_length(text, fontname="helv", fontsize=font_size)
        shape.insert_text(fitz.Point(x_pt + (width_pt - tw) / 2.0, h - y_pt), text,
                          fontname="helv", fontsize=font_size, color=(1, 1, 1, 1),
                          fill=(1, 1, 1, 1))
        shape.commit()
    doc.save(output_path, deflate=True, garbage=3)
    doc.close()



def cutpath_with_black_guide(cp_path: str) -> str:
    """
    Return a temp PDF = the cutpath PDF plus a 100K (registration-black) copy of its main
    outline drawn UNDER the thru-cut spot stroke.  The thru-cut spot is set to cut (not print),
    so only the black copy is visible/printed - a guide for hand-cut rolls.
    Only the perimeter path is duplicated (stroke >= 0.9pt or spanning half the page); small tick marks are left alone.
    """
    import tempfile as _t
    src = fitz.open(cp_path)
    out = fitz.open()
    for pno in range(len(src)):
        sp = src[pno]
        np_ = out.new_page(width=sp.rect.width, height=sp.rect.height)
        sh = np_.new_shape()
        for d in sp.get_drawings():
            wd = d.get("width") or 0
            _r = d["rect"]
            _perimeter = _r.width >= 0.5 * sp.rect.width or _r.height >= 0.5 * sp.rect.height
            if len(d.get("items", [])) < 3 or not (wd >= 0.9 or _perimeter):
                continue
            for it in d["items"]:
                if it[0] == "l":
                    sh.draw_line(it[1], it[2])
                elif it[0] == "c":
                    sh.draw_bezier(it[1], it[2], it[3], it[4])
                elif it[0] == "re":
                    sh.draw_rect(it[1])
            sh.finish(color=(0, 0, 0, 1), fill=None, width=wd,
                      closePath=bool(d.get("closePath")))
        sh.commit()
        np_.show_pdf_page(np_.rect, src, pno, overlay=True)   # spot thru-cut on top
    tmp = _t.mktemp(suffix=".pdf")
    out.save(tmp, deflate=True, garbage=3)
    out.close(); src.close()
    return tmp


def run_recipe(input_path: str, recipe: dict,
               profiles_dir: str = None,
               overlays_dir: str = None,
               cutpaths_dir: str = None,
               status_cb=None,
               order_name: str = None) -> dict:
    """
    Execute a structured recipe and return a dict of output paths:

        {
          "original_jpeg":  ["/tmp/orig_p1.jpg"],     # preflighted file, no overlay
          "overlay_pdf":    "/tmp/overlay.pdf",        # preflighted + overlay (customer proof)
          "overlay_jpeg":   ["/tmp/overlay_p1.jpg"],  # JPEG of overlay PDF
          "cutpath_pdf":    "/tmp/cutpath.pdf",        # standalone cutpath file
          "cutpath_jpeg":   ["/tmp/cutpath_p1.jpg"],  # JPEG of cutpath file
          "finished_pdf":   "/tmp/finished.pdf",       # preflighted + finishing (production)
        }

    Pipeline order:
      1. Preflight  → preflighted PDF  (black conversion — stub for now)
      2. Original JPEG from preflighted PDF
      3. Overlay    → stamp on preflighted → overlay PDF + JPEG
      4. Finishing  → run on preflighted PDF (clean) → finished/production PDF
      5. Cutpath    → JPEG of standalone cutpath file
    """
    import tempfile, shutil, json

    results: dict = {}
    def _step(msg):
        print(f"  {msg}")
        if status_cb: status_cb(msg)

    # ── 1. Preflight  (order matches Callas KFPX: white spots → Lab→CMYK → black adj) ──
    tmp_pf   = tempfile.mktemp(suffix=".pdf")
    preflight = recipe.get("preflight") or ""
    if preflight in _PREFLIGHT_TARGETS:
        preflight_colors(input_path, tmp_pf, preflight, status_cb=_step)
    else:
        if preflight:
            _step(f"⚠️ Unknown preflight target '{preflight}', skipping.")
        shutil.copy2(input_path, tmp_pf)

    # ── 1b. Page size check (runs on preflighted file) ───────────────────────
    check_sz = recipe.get("check_size") or {}
    if check_sz and check_sz.get("width_inch") and check_sz.get("height_inch"):
        _step(f"📐 Checking page size {check_sz['width_inch']}\" × {check_sz['height_inch']}\"…")
        results["check_size_results"] = check_page_size(
            tmp_pf,
            width_inch=check_sz["width_inch"],
            height_inch=check_sz["height_inch"],
            tolerance_inch=check_sz.get("tolerance_inch", 1.0),
            max_height_inch=check_sz.get("max_height_inch"),
        )

    # ── 2. Original JPEG (preflighted, no overlay) ────────────────────────────
    _step("🖼 Generating preview JPEG…")
    tmp_orig_jpg = tempfile.mktemp(suffix=".jpg")
    results["original_jpeg"] = export_jpeg(tmp_pf, tmp_orig_jpg)

    # ── 3. Overlay PDF + JPEG ─────────────────────────────────────────────────
    overlay = recipe.get("overlay") or ""
    if overlay and overlays_dir:
        ov_path = Path(overlays_dir) / overlay
        if ov_path.exists():
            _step(f"📄 Stamping overlay: {overlay}…")
            tmp_ov     = tempfile.mktemp(suffix=".pdf")
            tmp_ov_jpg = tempfile.mktemp(suffix=".jpg")
            stamp_overlay(tmp_pf, tmp_ov, str(ov_path),
                          placement=recipe.get("overlay_placement") or "Center")
            results["overlay_pdf"]  = tmp_ov
            results["overlay_jpeg"] = export_jpeg(tmp_ov, tmp_ov_jpg)
        else:
            print(f"  [overlay] file not found: {ov_path}")

    # ── 4. Finishing (runs on clean preflighted PDF — no overlay) ─────────────
    finishing    = recipe.get("finishing") or ""
    tmp_finished = tmp_pf

    # ── Resolve label config ───────────────────────────────────────────────────
    # Labels can come from two places:
    #   (a) flag_label finishing dict  — legacy, all-in-one
    #   (b) top-level "labels" key     — works alongside ANY finishing type
    # Both produce the same stamp; (b) takes precedence when both exist.
    _lbl_cfg = None
    if isinstance(finishing, dict) and finishing.get("type") == "flag_label":
        _lbl_cfg = finishing          # has placeholder, labels[], cutpath
    if recipe.get("labels"):
        _lbl_cfg = recipe["labels"]   # overrides flag_label if both present

    # ── 4a. Stamp finishing cutpath (flag shape mask) BEFORE labels ────────────
    if _lbl_cfg and cutpaths_dir:
        _fin_cp_name = _lbl_cfg.get("cutpath") or ""
        if _fin_cp_name:
            _fin_cp_path = Path(cutpaths_dir) / _fin_cp_name
            if _fin_cp_path.exists():
                _step(f"✂️ Stamping finishing cutpath: {_fin_cp_name}…")
                tmp_pf_with_cp = tempfile.mktemp(suffix=".pdf")
                stamp_overlay(tmp_pf, tmp_pf_with_cp, str(_fin_cp_path), opacity=1.0,
                              placement=_lbl_cfg.get("cutpath_placement") or "Center")
                tmp_pf = tmp_pf_with_cp
            else:
                _step(f"⚠️ Finishing cutpath not found: {_fin_cp_name}")

    # ── 4a-2. Recipe-level finishing cutpath: stamp the thru-cut PDF onto the artwork
    # BEFORE finishing so it is scaled/processed with it (e.g. half-scale Skybox flats).
    _orig_pf_for_fin = tmp_pf
    _fcp_name = recipe.get("finishing_cutpath") or ""
    if _fcp_name and cutpaths_dir:
        _fcp_path = Path(cutpaths_dir) / _fcp_name
        if _fcp_path.exists():
            _step(f"✂️ Adding thru-cut before finishing: {_fcp_name}…")
            _tmp_fcp = tempfile.mktemp(suffix=".pdf")
            _fcp_use = cutpath_with_black_guide(str(_fcp_path)) if recipe.get("black_guide") else str(_fcp_path)
            stamp_overlay(tmp_pf, _tmp_fcp, _fcp_use, opacity=1.0,
                          placement=recipe.get("finishing_cutpath_placement") or "Center")
            tmp_pf = _tmp_fcp
            if not finishing:                 # no finishing step: the stamped thru-cut IS the finished file
                tmp_finished = _tmp_fcp
        else:
            _step(f"⚠️ Finishing cutpath not found: {_fcp_name}")

    if finishing:
        if isinstance(finishing, dict):
            ftype = finishing.get("type", "finishing")
            _step(f"🏁 Applying {ftype}…")
            tmp_fin = tempfile.mktemp(suffix=".pdf")
            if ftype == "impose":
                # Imposition: crop panels and reassemble onto a new output sheet
                impose_panels(tmp_pf, tmp_fin, finishing)
            else:
                # Native Python finishing (hem, thru-cut, flag_label, etc.)
                _fin_in = tmp_pf
                if finishing.get("remove_bleed"):      # KFPX "Remove bleed": CropBox = TrimBox
                    _t = tempfile.mktemp(suffix=".pdf"); remove_bleed(_fin_in, _t); _fin_in = _t
                if finishing.get("outline_fonts"):     # KFPX "Convert fonts to outlines"
                    _t = tempfile.mktemp(suffix=".pdf"); outline_fonts(_fin_in, _t); _fin_in = _t
                apply_finishing(_fin_in, tmp_fin, finishing)
            tmp_finished = tmp_fin
        elif isinstance(finishing, str) and profiles_dir:
            pfile = Path(profiles_dir) / f"{finishing}.json"
            if pfile.exists():
                profile_data = json.loads(pfile.read_text())
                tmp_fin = tempfile.mktemp(suffix=".pdf")
                if profile_data.get("type") == "impose":
                    _step(f"🏁 Applying impose: {finishing}…")
                    impose_panels(tmp_pf, tmp_fin, profile_data)
                else:
                    _step(f"🏁 Applying finishing: {finishing}…")
                    # Pre-clean with pdftocairo so fitz ops in run_profile
                    # don't choke on CropBox-outside-MediaBox in tmp_pf.
                    import shutil as _fin_sh, subprocess as _fin_sp, os as _fin_os
                    _fin_pc  = _fin_sh.which("pdftocairo")
                    _fin_src = tmp_pf
                    _fin_gs_ok = False
                    if _find_ghostscript():
                        # Ghostscript keeps CMYK/spot colours; pdftocairo makes everything RGB
                        try:
                            _fin_gs = _fin_os.path.join(tempfile.mkdtemp(), "fin_clean.pdf")
                            _gs_rewrite(tmp_pf, _fin_gs)
                            _fin_src = _fin_gs
                            _fin_gs_ok = True
                        except Exception as _fge:
                            print(f"  [finishing] Ghostscript pre-clean failed ({_fge}); falling back to pdftocairo")
                    if _fin_pc and not _fin_gs_ok:
                        _fin_dir   = tempfile.mkdtemp()
                        _fin_clean = _fin_os.path.join(_fin_dir, "fin_clean.pdf")
                        _fin_r = _fin_sp.run(
                            [_fin_pc, "-pdf", tmp_pf, _fin_clean],
                            capture_output=True)
                        if _fin_r.returncode == 0 and _fin_os.path.exists(_fin_clean):
                            _fin_src = _fin_clean
                        else:
                            raise RuntimeError(
                                f"DIAG-FIN-PC: rc={_fin_r.returncode} "
                                f"exists={_fin_os.path.exists(_fin_clean)} "
                                f"stderr={_fin_r.stderr[:300]!r}"
                            )
                    run_profile(_fin_src, tmp_fin, profile_data,
                                assets_dir=str(pfile.parent))
                tmp_finished = tmp_fin
            else:
                print(f"  [finishing] profile not found: {pfile}")

    # ── 4b. Impose cutpath (stamp on top of imposed artwork — last finishing step)
    # The cutpath PDF is a full-sheet file sized to the imposed output sheet with
    # thru-cut / die-cut paths already positioned.  The RIP extracts these paths
    # and sends them to the cutter.  Stamped AFTER impose so it sits on top of
    # the artwork; BEFORE labels so labels print on top of the cutpath marks.
    impose_cp_name = recipe.get("impose_cutpath") or ""
    if impose_cp_name and cutpaths_dir:
        impose_cp_path = Path(cutpaths_dir) / impose_cp_name
        if impose_cp_path.exists():
            _step(f"✂️ Stamping impose cutpath: {impose_cp_name}…")
            tmp_imp_cp = tempfile.mktemp(suffix=".pdf")
            stamp_overlay(tmp_finished, tmp_imp_cp, str(impose_cp_path), opacity=1.0)
            tmp_finished = tmp_imp_cp
        else:
            _step(f"⚠️ Impose cutpath not found: {impose_cp_name}")

    # ── 4c. Stamp order labels as final overlay (on top of everything) ─────────
    # Stamping last guarantees the labels form XObject is appended after the
    # cutpath's white-fill XObject in the content stream, so text paints on top.
    if _lbl_cfg and _lbl_cfg.get("labels"):
        _step("🏷 Inserting order labels…")
        _fdoc = fitz.open(tmp_finished)
        _lw, _lh = _fdoc[0].rect.width, _fdoc[0].rect.height
        _fdoc.close()
        _lbldoc  = fitz.open()
        _lblpage = _lbldoc.new_page(width=_lw, height=_lh)
        _ltext = _lbl_cfg.get("placeholder", "ORDER #00000")
        for _lbl in _lbl_cfg.get("labels", []):
            _anchor = _lbl.get("anchor", "LowerLeft")
            _lx     = float(_lbl.get("x_pt", 5))
            _ly     = float(_lbl.get("y_pt", 160))
            _lrot   = int(_lbl.get("rotation", 90))
            _lsize  = float(_lbl.get("size", 24))
            if _anchor == "LowerLeft":
                _lpt = fitz.Point(_lx + _lsize, _lh - _ly)
            else:  # LowerRight — x_pt negative means from right edge
                _lpt = fitz.Point(_lw + _lx, _lh - _ly)
            _lblpage.insert_text(_lpt, _ltext, fontsize=_lsize, rotate=_lrot,
                                 color=(0, 0, 0))
        _ltmp_lbl = tempfile.mktemp(suffix=".pdf")
        _lbldoc.save(_ltmp_lbl)
        _lbldoc.close()
        _ltmp = tempfile.mktemp(suffix=".pdf")
        stamp_overlay(tmp_finished, _ltmp, _ltmp_lbl, opacity=1.0)
        tmp_finished = _ltmp

    # ── 4d. Order block: barcode + order text in the bleed (retractables) ─────
    _ob = recipe.get("order_block")
    if _ob:
        _otext = (order_name or _ob.get("placeholder") or "PREFLOW")
        _step(f"🏷 Adding order barcode: {_otext}…")
        _tmp_ob = tempfile.mktemp(suffix=".pdf")
        stamp_order_block(tmp_finished, _tmp_ob, _otext,
                          x_pt=float(_ob.get("x_pt", 36)), y_pt=float(_ob.get("y_pt", 90)))
        tmp_finished = _tmp_ob

    # ── 4e. Scale imposed sheets to production size ("scale_percent" on the impose) ──
    # Last, so the cutpath, labels and barcode grow with the art.  Uses /UserUnit
    # (see scale_pages), which keeps sheets over 200" legal.
    _fin_cfg = finishing
    if isinstance(_fin_cfg, str) and _fin_cfg and profiles_dir:
        _fin_file = Path(profiles_dir) / f"{_fin_cfg}.json"
        _fin_cfg = json.loads(_fin_file.read_text(encoding="utf-8")) if _fin_file.exists() else {}
    if isinstance(_fin_cfg, dict) and _fin_cfg.get("type") == "impose" and _fin_cfg.get("scale_percent"):
        _sc_pct = float(_fin_cfg["scale_percent"])
        _step(f"🔍 Scaling finished sheets to {_sc_pct:g}%…")
        _tmp_sc = tempfile.mktemp(suffix=".pdf")
        scale_pages(tmp_finished, _tmp_sc, _sc_pct)
        tmp_finished = _tmp_sc

    tmp_pf = _orig_pf_for_fin   # keep the clean preflighted file for proofs
    results["finished_pdf"]    = tmp_finished
    results["preflighted_pdf"] = tmp_pf

    # ── 5. Cutpath — JPEG of standalone cutpath file ──────────────────────────
    cutpath = recipe.get("cutpath") or ""
    if cutpath and cutpaths_dir:
        cp_path = Path(cutpaths_dir) / cutpath
        if cp_path.exists():
            _step(f"✂️ Stamping cutpath: {cutpath}…")
            tmp_cp     = tempfile.mktemp(suffix=".pdf")
            tmp_cp_jpg = tempfile.mktemp(suffix=".jpg")
            _cp_use = cutpath_with_black_guide(str(cp_path)) if recipe.get("black_guide") else str(cp_path)
            stamp_overlay(tmp_pf, tmp_cp, _cp_use, opacity=1.0)
            results["cutpath_pdf"]  = tmp_cp
            results["cutpath_jpeg"] = export_jpeg(tmp_cp, tmp_cp_jpg)
            # No finishing profile -> artwork + cutpath file IS the production file
            if not finishing:
                results["finished_pdf"] = tmp_cp
        else:
            _step(f"⚠️ Cutpath not found: {cutpath}")
    _step("✅ Done!")

    return results


# ---------------------------------------------------------------------------
# CLI  — run from terminal
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import argparse, json

    parser = argparse.ArgumentParser(
        description="WS Display PDF Tools — Callas replacement operations"
    )
    subparsers = parser.add_subparsers(dest="command")

    # preflight
    pf = subparsers.add_parser("preflight", help="Run preflight checks")
    pf.add_argument("input")
    pf.add_argument("--black", default="100k", choices=["100k", "75x3"])

    # origin
    og = subparsers.add_parser("origin", help="Set MediaBox to origin")
    og.add_argument("input")
    og.add_argument("output")

    # outline
    ot = subparsers.add_parser("outline", help="Outline fonts + remove private data")
    ot.add_argument("input")
    ot.add_argument("output")

    # multipage
    mp = subparsers.add_parser("multipage", help="Duplicate to N pages")
    mp.add_argument("input")
    mp.add_argument("output")
    mp.add_argument("--count", type=int, default=5)

    # profile presets
    pr = subparsers.add_parser("profile", help="Run a named profile preset")
    pr.add_argument("name", choices=["10ft-tent", "preflight", "6ft-multi", "outline"])
    pr.add_argument("input")
    pr.add_argument("output", nargs="?")

    args = parser.parse_args()

    if args.command == "preflight":
        report = profile_preflight(args.input, args.black)
        print(json.dumps(report, indent=2))
    elif args.command == "origin":
        set_mediabox_to_origin(args.input, args.output)
    elif args.command == "outline":
        profile_outline_and_clean(args.input, args.output)

    elif args.command == "multipage":
        create_identical_pages(args.input, args.output, args.count)
    elif args.command == "profile":
        if args.name == "10ft-tent":
            profile_10ft_tent(args.input, args.output)
        elif args.name == "preflight":
            profile_preflight(args.input)
        elif args.name == "6ft-multi":
            profile_6ft_multipage(args.input, args.output)
        elif args.name == "outline":
            profile_outline_and_clean(args.input, args.output)
    else:
        parser.print_help()

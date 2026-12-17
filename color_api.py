"""FastAPI endpoints for the RGB / Pantone color check. Registered from callas_api.py:

    import color_api
    color_api.register(app, require_api_key, _save_upload, _respond)
"""
import json
import os
import shutil
import tempfile

import fitz
from fastapi import Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import Response


def register(app, require_api_key, _save_upload, _respond):
    def _color_input(file: UploadFile):
        workdir = tempfile.mkdtemp(prefix="callas_")
        path = _save_upload(file, workdir, "in.pdf")
        return workdir, path


    @app.post("/colorcheck", dependencies=[Depends(require_api_key)])
    def colorcheck(file: UploadFile = File(...)):
        """Is the PDF RGB? Which Pantone spots are not coated (C)?

        rgb_level: none | neutral_only (only RGB black/grey) | rgb. `message` is the text for the customer.
        """
        import color_check as cc
        workdir, path = _color_input(file)
        try:
            info = cc.analyze(path)
            info["message"] = cc.customer_message(info)
            icc, standin = cc.find_icc()
            info["profile"] = dict(name="GRACoL 2013 CRPC6", found=bool(icc), standin=standin)
            return info
        finally:
            shutil.rmtree(workdir, True)


    @app.post("/colorpreview", dependencies=[Depends(require_api_key)])
    def colorpreview(file: UploadFile = File(...), page: int = Form(1), max_px: int = Form(1600),
                     intent: int = Form(1), bpc: bool = Form(True), scope: str = Form("page")):
        """Zip: original.jpg (as uploaded, on screen), printed.jpg (GRACoL 2013 print simulation),
        shift.jpg (heat map) + report.json. scope=page (default) simulates Pantone areas too; rgb = RGB art only. Screens never match ink exactly - printed.jpg is much closer."""
        import io, zipfile
        import color_check as cc
        if not 200 <= max_px <= 4000 or intent not in (0, 1, 2, 3) or scope not in ("page", "rgb"):
            raise HTTPException(400, "max_px 200..4000, intent 0..3, scope page|rgb")
        workdir, path = _color_input(file)
        try:
            n = len(fitz.open(path))
            if not 1 <= page <= n:
                raise HTTPException(400, f"page 1..{n}")
            p = cc.preview(path, page_no=page - 1, max_px=max_px, intent=intent, bpc=bpc, scope=scope)
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                for key, name in (("original", "original.jpg"), ("printed", "printed.jpg"), ("heat", "shift.jpg")):
                    jb = io.BytesIO()
                    p[key].save(jb, "JPEG", quality=92)
                    z.writestr(name, jb.getvalue())
                z.writestr("report.json", json.dumps({k: p[k] for k in ("pct_noticeable", "pct_strong", "mean_de", "standin")}, indent=2))
            return Response(buf.getvalue(), media_type="application/zip",
                            headers={"Content-Disposition": 'attachment; filename="color-preview.zip"'})
        finally:
            shutil.rmtree(workdir, True)


    @app.post("/tocmyk", dependencies=[Depends(require_api_key)])
    def tocmyk(file: UploadFile = File(...), intent: int = Form(1), bpc: bool = Form(True),
               engine: str = Form("native")):
        """RGB -> CMYK (GRACoL 2013). The upload is never modified; a new PDF comes back.
        X-Color-Skipped = number of items left as RGB (the RIP converts those)."""
        import color_check as cc
        if intent not in (0, 1, 2, 3) or engine not in ("native", "ghostscript"):
            raise HTTPException(400, "intent 0..3, engine native|ghostscript")
        workdir, path = _color_input(file)
        out = os.path.join(workdir, "cmyk.pdf")
        try:
            info = cc.convert_to_cmyk(path, out, intent=intent, bpc=bpc, engine=engine)
        except Exception as e:
            shutil.rmtree(workdir, True)
            raise HTTPException(500, f"CMYK conversion failed: {e}")
        return _respond(out, workdir, "application/pdf",
                        {"X-Color-Skipped": str(len(info.get("skipped", [])))})



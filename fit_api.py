"""FastAPI endpoints for scale-to-fit. Registered from callas_api.py:

    import fit_api
    fit_api.register(app, require_api_key, _save_upload, _respond)
"""
import json
import os
import shutil
import tempfile

from fastapi import Depends, File, Form, HTTPException, UploadFile


def register(app, require_api_key, _save_upload, _respond):
    def _inputs(file, overlay):
        workdir = tempfile.mkdtemp(prefix="callas_")
        return workdir, _save_upload(file, workdir, "in.pdf"), _save_upload(overlay, workdir, "overlay.pdf")

    @app.post("/fitcheck", dependencies=[Depends(require_api_key)])
    def fitcheck(file: UploadFile = File(...), overlay: UploadFile = File(...),
                 width_inch: float = Form(...), height_inch: float = Form(...),
                 tolerance_inch: float = Form(1.0), max_pct: float = Form(11.0)):
        """Decision only (no file): status ok | scaled | flag, scale_pct, reason, blocking objects."""
        import fit_check as fc
        workdir, src, ov = _inputs(file, overlay)
        try:
            return fc.fit_to_template(src, os.path.join(workdir, "out.pdf"), ov, width_inch, height_inch,
                                      tolerance_inch, max_pct)
        finally:
            shutil.rmtree(workdir, True)

    @app.post("/fit", dependencies=[Depends(require_api_key)])
    def fit(file: UploadFile = File(...), overlay: UploadFile = File(...),
            width_inch: float = Form(...), height_inch: float = Form(...),
            tolerance_inch: float = Form(1.0), max_pct: float = Form(11.0)):
        """Scaled PDF when it is safe (X-Fit-Status: scaled, X-Fit-Scale-Pct). 409 + JSON detail when a
        person should look (status flag) and 200 with the untouched file when it is already the right size."""
        import fit_check as fc
        workdir, src, ov = _inputs(file, overlay)
        out = os.path.join(workdir, "out.pdf")
        try:
            res = fc.fit_to_template(src, out, ov, width_inch, height_inch, tolerance_inch, max_pct)
        except Exception as e:
            shutil.rmtree(workdir, True)
            raise HTTPException(500, f"Fit failed: {e}")
        if res["status"] == "flag":
            shutil.rmtree(workdir, True)
            raise HTTPException(409, json.loads(json.dumps(res, default=float)))
        if res["status"] == "ok":
            out = src
        return _respond(out, workdir, "application/pdf",
                        {"X-Fit-Status": res["status"], "X-Fit-Scale-Pct": str(res.get("scale_pct", 0))})

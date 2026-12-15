import logging
import multiprocessing
import sys
import tkinter as tk
from automation_seed.gui import VehicleGeneratorWindow, _enable_windows_dpi_awareness
from automation_seed.jobs import JobService


def main():
    service = JobService()
    logging.basicConfig(filename=service.workspace / "desktop.log", level=logging.INFO, encoding="utf8")
    if len(sys.argv) == 3 and sys.argv[1] == "--smoke-branding":
        import hashlib
        import json
        from pathlib import Path
        from automation_seed.brand_identity import resolve_identity
        from automation_seed.exterior import process_branding_zip

        source = Path(sys.argv[2])
        identity = resolve_identity(hashlib.sha256(b"26adcd").digest(), "Vértice",
                                    brand_dna_revision="brand-dna-v3")
        result = process_branding_zip(source, service.workspace / "branded.zip", identity)
        (service.workspace / "branding.json").write_text(json.dumps(result, indent=2), encoding="utf8")
        service.pool.shutdown()
        if result.get("status") != "geometry_added_render_pending":
            raise SystemExit(1)
        return
    _enable_windows_dpi_awareness()
    root = tk.Tk()
    touring_smoke = sys.argv[1:] in (["--smoke-touring"], ["--smoke-inspired"])
    if touring_smoke or sys.argv[1:] == ["--smoke"]:
        root.withdraw()
    app = VehicleGeneratorWindow(root, service)
    if len(sys.argv) == 3 and sys.argv[1] == "--resume":
        app.job_id = sys.argv[2]
        app.is_paused = True
        root.after(500, app.resume_current)
    if touring_smoke or sys.argv[1:] in (["--smoke"], ["--smoke-live"]):
        live = sys.argv[1] == "--smoke-live"
        app.auto_install.set(False)
        app.play_mode.set("Verified")
        app.generation_profile.set("playable-v2")
        from automation_seed.native import ocr_available
        logging.info("OCR %s", ocr_available())
        def check():
            if app.job_id and not app.active and not app.in_flight:
                logging.info("Smoke %s", service.status(app.job_id))
                root.destroy()
            else:
                root.after(200, check)
        if touring_smoke:
            from automation_seed.gui import _V3_LABEL
            app.generation_profile.set(_V3_LABEL)
            app.assembly.set("Touring 2")
            if sys.argv[1] == "--smoke-inspired":
                app.input_mode.set("Inspired")
                app.seed_input.set_seed("fusca de 1000 cavalos")
            else:
                app.seed_input.set_seed("Longtail 353")
        else:
            app.seed_input.set_seed("São Paulo 92")
        root.after(300, lambda: app.generate(export=live))
        root.after(600, check)
        root.after(420000 if live else 60000, root.destroy)
    root.mainloop()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()

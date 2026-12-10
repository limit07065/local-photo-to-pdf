#!/usr/bin/python3
"""Pick photos in order → one PDF. Zero pip deps (macOS: sips + system Python/tk)."""

import struct
import subprocess
import sys
import tempfile
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".gif", ".bmp", ".heic", ".webp"}


def jpeg_size(data):
    if data[:2] != b"\xff\xd8":
        raise ValueError("not JPEG")
    i = 2
    while i + 9 < len(data):
        if data[i] != 0xFF:
            raise ValueError("bad JPEG marker")
        marker = data[i + 1]
        if marker in (0xD8, 0xD9):
            i += 2
            continue
        (seglen,) = struct.unpack(">H", data[i + 2 : i + 4])
        if marker in (0xC0, 0xC1, 0xC2):
            h, w = struct.unpack(">HH", data[i + 5 : i + 9])
            return w, h
        i += 2 + seglen
    raise ValueError("no SOF in JPEG")


def to_jpeg(path, dest):
    # ponytail: sips ceiling = macOS-only + quality loss for non-JPEG; upgrade = Pillow
    if path.suffix.lower() in {".jpg", ".jpeg"}:
        return path
    dest.parent.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(
        ["sips", "-s", "format", "jpeg", str(path), "--out", str(dest)],
        capture_output=True,
        text=True,
    )
    if r.returncode != 0 or not dest.is_file():
        raise RuntimeError(
            "sips failed on {}: {}".format(path.name, r.stderr.strip() or r.stdout.strip())
        )
    return dest


def images_to_pdf(paths, out):
    pages = []
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        for n, p in enumerate(paths):
            jpeg_path = to_jpeg(p, tmpdir / "{}.jpg".format(n))
            data = jpeg_path.read_bytes()
            w, h = jpeg_size(data)
            pages.append((data, w, h))

    header = b"%PDF-1.4\n"
    body_parts = []
    offsets = [0]

    def add_obj(n, raw):
        while len(offsets) <= n:
            offsets.append(0)
        offsets[n] = len(header) + sum(len(p) for p in body_parts)
        body_parts.append(raw)

    page_ids, content_ids, img_ids = [], [], []
    next_id = 3
    for _ in pages:
        page_ids.append(next_id)
        content_ids.append(next_id + 1)
        img_ids.append(next_id + 2)
        next_id += 3

    add_obj(1, b"1 0 obj<< /Type /Catalog /Pages 2 0 R >>endobj\n")
    kids_str = " ".join("{} 0 R".format(pid) for pid in page_ids)
    add_obj(
        2,
        "2 0 obj<< /Type /Pages /Kids [{}] /Count {} >>endobj\n".format(
            kids_str, len(pages)
        ).encode(),
    )

    for i, (data, w, h) in enumerate(pages):
        pid, cid, iid = page_ids[i], content_ids[i], img_ids[i]
        stream = "q {} 0 0 {} 0 0 cm /Im{} Do Q\n".format(w, h, i).encode()
        add_obj(
            pid,
            (
                "{} 0 obj<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {} {}] "
                "/Resources<< /XObject<< /Im{} {} 0 R >> >> "
                "/Contents {} 0 R >>endobj\n"
            )
            .format(pid, w, h, i, iid, cid)
            .encode(),
        )
        add_obj(
            cid,
            "{} 0 obj<< /Length {} >>stream\n".format(cid, len(stream)).encode()
            + stream
            + b"endstream\nendobj\n",
        )
        add_obj(
            iid,
            (
                "{} 0 obj<< /Type /XObject /Subtype /Image /Width {} /Height {} "
                "/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode "
                "/Length {} >>stream\n"
            )
            .format(iid, w, h, len(data))
            .encode()
            + data
            + b"\nendstream\nendobj\n",
        )

    xref_at = len(header) + sum(len(p) for p in body_parts)
    n_objs = next_id - 1
    xref = ["xref\n0 {}\n".format(n_objs + 1), "0000000000 65535 f \n"]
    for i in range(1, n_objs + 1):
        xref.append("{:010d} 00000 n \n".format(offsets[i]))
    trailer = "trailer<< /Size {} /Root 1 0 R >>\nstartxref\n{}\n%%EOF\n".format(
        n_objs + 1, xref_at
    )
    out.write_bytes(header + b"".join(body_parts) + "".join(xref).encode() + trailer.encode())


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Photos → PDF")
        self.geometry("560x380")
        self.paths = []

        self.status = tk.Label(self, text="0 photos — Add files, reorder, then Make PDF", anchor="w")
        self.status.pack(fill=tk.X, padx=10, pady=(10, 4))

        wrap = tk.Frame(self)
        wrap.pack(fill=tk.BOTH, expand=True, padx=10, pady=4)

        # Fixed colors; no Canvas/Configure loop (that froze the UI)
        self.listbox = tk.Listbox(
            wrap,
            selectmode=tk.EXTENDED,
            font=("Helvetica", 14),
            bg="white",
            fg="black",
            selectbackground="#0064e1",
            selectforeground="white",
            activestyle="none",
            borderwidth=1,
            relief=tk.SOLID,
            highlightthickness=0,
        )
        scroll = tk.Scrollbar(wrap, command=self.listbox.yview)
        self.listbox.configure(yscrollcommand=scroll.set)
        self.listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)

        bar = tk.Frame(self)
        bar.pack(fill=tk.X, padx=10, pady=10)
        for text, cmd in (
            ("Add…", self.add),
            ("Up", lambda: self.move(-1)),
            ("Down", lambda: self.move(1)),
            ("Remove", self.remove),
            ("Clear", self.clear),
            ("Make PDF…", self.make_pdf),
        ):
            tk.Button(bar, text=text, command=cmd).pack(side=tk.LEFT, padx=3)

    def refresh(self, select=None):
        self.listbox.delete(0, tk.END)
        for i, p in enumerate(self.paths):
            self.listbox.insert(tk.END, "{}.  {}".format(i + 1, p.name))
        n = len(self.paths)
        self.status.config(
            text="{} photo{} in list".format(n, "" if n == 1 else "s")
            if n
            else "0 photos — Add files, reorder, then Make PDF"
        )
        if select is not None and 0 <= select < n:
            self.listbox.selection_clear(0, tk.END)
            self.listbox.selection_set(select)
            self.listbox.see(select)
            self.listbox.activate(select)
        self.listbox.update_idletasks()

    def add(self):
        # macOS Tk: one pattern per tuple; multi-ext in one string often breaks
        files = filedialog.askopenfilenames(
            title="Choose photos",
            filetypes=[
                ("JPEG", "*.jpg"),
                ("JPEG", "*.jpeg"),
                ("PNG", "*.png"),
                ("HEIC", "*.heic"),
                ("TIFF", "*.tif"),
                ("TIFF", "*.tiff"),
                ("GIF", "*.gif"),
                ("WebP", "*.webp"),
                ("BMP", "*.bmp"),
                ("All files", "*.*"),
            ],
        )
        if isinstance(files, (str, bytes)):
            files = (files,) if files else ()
        added_at = None
        for f in files:
            p = Path(f)
            if not p.is_file():
                continue
            if p.suffix.lower() not in IMAGE_EXTS:
                messagebox.showwarning("Skip", "Unsupported type: {}".format(p.name))
                continue
            self.paths.append(p)
            added_at = len(self.paths) - 1
        self.refresh(select=added_at)

    def selected_indices(self):
        return list(self.listbox.curselection())

    def move(self, delta):
        sel = self.selected_indices()
        if len(sel) != 1:
            messagebox.showinfo("Select one", "Click one photo in the list first.")
            return
        i = sel[0]
        j = i + delta
        if not 0 <= j < len(self.paths):
            return
        self.paths[i], self.paths[j] = self.paths[j], self.paths[i]
        self.refresh(select=j)

    def remove(self):
        sel = self.selected_indices()
        if not sel:
            return
        for i in reversed(sel):
            del self.paths[i]
        self.refresh()

    def clear(self):
        self.paths.clear()
        self.refresh()

    def make_pdf(self):
        if not self.paths:
            messagebox.showinfo("Empty", "Add photos first.")
            return
        dest = filedialog.asksaveasfilename(
            title="Save PDF",
            defaultextension=".pdf",
            filetypes=[("PDF", "*.pdf")],
            initialfile="photos.pdf",
        )
        if not dest:
            return
        try:
            images_to_pdf(self.paths, Path(dest))
        except Exception as e:
            messagebox.showerror("Failed", str(e))
            return
        messagebox.showinfo("Done", "Wrote {}\n\n{} page(s).".format(dest, len(self.paths)))


def _self_check():
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        ppm = tmpdir / "a.ppm"
        ppm.write_bytes(b"P6\n1 1\n255\n\xff\x00\x00")
        jpeg = tmpdir / "a.jpg"
        r = subprocess.run(
            ["sips", "-s", "format", "jpeg", str(ppm), "--out", str(jpeg)],
            capture_output=True,
            text=True,
        )
        assert r.returncode == 0 and jpeg.is_file(), r.stderr
        pdf = tmpdir / "out.pdf"
        images_to_pdf([jpeg, jpeg], pdf)
        raw = pdf.read_bytes()
        assert raw.startswith(b"%PDF-1.4")
        assert raw.count(b"/Type /Page /Parent") == 2
    # GUI list insert (no mainloop hang)
    root = tk.Tk()
    root.withdraw()
    app = App()
    app.withdraw()
    app.paths = [Path("/tmp/a.jpg"), Path("/tmp/b.png")]
    app.refresh(select=0)
    assert app.listbox.size() == 2
    assert "a.jpg" in app.listbox.get(0)
    assert "b.png" in app.listbox.get(1)
    app.destroy()
    root.destroy()
    print("self-check ok")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--check":
        _self_check()
        sys.exit(0)
    if len(sys.argv) > 1 and sys.argv[1] == "--cli":
        if len(sys.argv) < 4:
            print(
                "usage: photos_to_pdf.py --cli out.pdf img1 [img2 ...]",
                file=sys.stderr,
            )
            sys.exit(2)
        images_to_pdf([Path(p) for p in sys.argv[3:]], Path(sys.argv[2]))
        print("wrote {}".format(sys.argv[2]))
        sys.exit(0)
    App().mainloop()

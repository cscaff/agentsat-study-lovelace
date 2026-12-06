#!/usr/bin/env python3
"""Minimal dependency-free Markdown -> PDF (monospace text layout).

Usage: python3 tools/md2pdf.py docs/paper.md docs/paper.pdf
Renders the Markdown source as wrapped Courier text (headings in bold). No external packages.
"""
import sys
import textwrap

W, H = 612, 792            # US letter, points
MARGIN, SIZE, LEAD = 54, 9, 11.5
COLS = 92
LINES = int((H - 2 * MARGIN) // LEAD)


def esc(s):
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def layout(md):
    out = []
    for raw in md.splitlines():
        line = raw.rstrip()
        if not line:
            out.append(("", False))
            continue
        bold = line.startswith("#")
        if bold:
            line = line.lstrip("#").strip()
        indent = len(line) - len(line.lstrip())
        sub = " " * (indent + (2 if line.lstrip()[:2] in ("- ", "* ") else 0))
        if line.lstrip().startswith("|"):
            # table rows: keep verbatim, hard-wrap if too long
            for i in range(0, len(line), COLS):
                out.append((line[i:i + COLS], False))
            continue
        for w in textwrap.wrap(line, COLS, subsequent_indent=sub) or [""]:
            out.append((w, bold))
    return out


def build(lines):
    pages = [lines[i:i + LINES] for i in range(0, len(lines), LINES)] or [[]]
    objs = []
    objs.append("<< /Type /Catalog /Pages 2 0 R >>")
    kids = " ".join(f"{5 + 2 * i} 0 R" for i in range(len(pages)))
    objs.append(f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>")
    objs.append("<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>")
    objs.append("<< /Type /Font /Subtype /Type1 /BaseFont /Courier-Bold >>")
    for pi, pg in enumerate(pages):
        ops = ["BT", f"{LEAD} TL", f"{MARGIN} {H - MARGIN} Td"]
        for text, bold in pg:
            ops.append(f"/{'F2' if bold else 'F1'} {SIZE} Tf ({esc(text)}) Tj T*")
        ops.append(f"/F1 8 Tf (page {pi + 1} of {len(pages)}) Tj")
        ops.append("ET")
        stream = "\n".join(ops).encode("latin-1", "replace")
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {W} {H}] "
                    f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents {6 + 2 * pi} 0 R >>")
        objs.append(stream)
    buf = bytearray(b"%PDF-1.4\n")
    offs = []
    for n, o in enumerate(objs, 1):
        offs.append(len(buf))
        if isinstance(o, bytes):
            buf += f"{n} 0 obj\n<< /Length {len(o)} >>\nstream\n".encode() + o + b"\nendstream\nendobj\n"
        else:
            buf += f"{n} 0 obj\n{o}\nendobj\n".encode()
    xref = len(buf)
    buf += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for o in offs:
        buf += f"{o:010d} 00000 n \n".encode()
    buf += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(buf), len(pages)


if __name__ == "__main__":
    src, dst = sys.argv[1], sys.argv[2]
    md = open(src, encoding="utf-8").read()
    md = md.replace("→", "->").replace("–", "-").replace("—", "-").replace("±", "+/-").replace("≥", ">=")
    data, n = build(layout(md))
    open(dst, "wb").write(data)
    print(f"wrote {dst}: {n} pages")

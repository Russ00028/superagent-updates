#!/usr/bin/env python3
"""
Builds ONE complete, self-contained QQDEWA panel file:
original page (HTML + JS untouched) + redesign theme inlined.

Usage:   python build_qqdewa.py qqdewa.html
Output:  qqdewa_redesigned.html   (same folder)
Needs qqdewa-redesign.css in the same folder as this script.
"""
import sys, pathlib

if len(sys.argv) < 2:
    sys.exit("Usage: python build_qqdewa.py <qqdewa.html>")

src = pathlib.Path(sys.argv[1])
css = pathlib.Path(__file__).with_name("qqdewa-redesign.css")
html = src.read_text(encoding="utf-8")
theme = css.read_text(encoding="utf-8")

if "QQDEWA AUTO WD — Redesign theme" in html:
    sys.exit("Theme is already inlined in this file.")
if "</head>" not in html:
    sys.exit("No </head> found - is this the right file?")

block = "\n<style id=\"qqdewa-redesign\">\n" + theme + "\n</style>\n"
out = html.replace("</head>", block + "</head>", 1)

dst = src.with_name("qqdewa_redesigned.html")
dst.write_text(out, encoding="utf-8")
print(f"Done -> {dst}  ({len(out)//1024} KB)")

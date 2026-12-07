"""Scan a backup tree for illegal characters in file names and text files.

Usage: python charcheck.py <dir> [--fix]

Checks:
  names : characters Windows/git can't handle (<>:"|?*, control chars), trailing dot/space, reserved device names
  text  : invalid UTF-8, NUL/control characters, U+FFFD replacement char, unpaired surrogates, mojibake (UTF-8 text mis-decoded as cp1252)
          (a UTF-8 BOM is reported as a warning and is allowed)
--fix renames bad file names (illegal char -> '_') and strips control characters from text files.
Invalid UTF-8 and mojibake are never auto-fixed (they need a human decision). Exit code 1 if errors remain.
"""
import os
import re
import sys

SKIP_DIRS = {".git", "node_modules", "__pycache__"}
BINARY_EXT = {".zip", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".bmp", ".webp", ".pdf", ".woff", ".woff2", ".ttf",
              ".eot", ".otf", ".mp3", ".mp4", ".mov", ".wav", ".dll", ".exe", ".pyc", ".xlsx", ".docx", ".pptx",
              ".cab", ".gz", ".7z", ".msapp", ".bin"}
BAD_NAME_RE = re.compile(r'[<>:"|?*\x00-\x1f]')
RESERVED = {"CON", "PRN", "AUX", "NUL"} | {"COM%d" % i for i in range(1, 10)} | {"LPT%d" % i for i in range(1, 10)}
CTRL_RE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
SURROGATE_RE = re.compile("[\ud800-\udfff]")
MOJIBAKE_RE = re.compile("(\u00c3[\u0080-\u00bf]|\u00e2\u20ac[\u0080-\u00bf\u2018-\u203a\u00a6]|\u00e2\u2020|\u00c2[\u00a0-\u00bf])")


def check_name(name):
    probs = []
    if BAD_NAME_RE.search(name):
        probs.append("illegal character in name")
    if name != name.rstrip(" .") and name not in (".", ".."):
        probs.append("trailing dot/space")
    if name.split(".")[0].upper() in RESERVED:
        probs.append("reserved device name")
    return probs


def fix_name(name):
    n = BAD_NAME_RE.sub("_", name).rstrip(" .") or "_"
    return "_" + n if n.split(".")[0].upper() in RESERVED else n


def check_text(raw):
    """Return (errors, warnings, fixable_by_stripping)."""
    errs, warns = [], []
    try:
        s = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        return ["invalid UTF-8 at byte %d" % e.start], warns, False
    if s.startswith("\ufeff"):
        warns.append("UTF-8 BOM")
    fixable = False
    if CTRL_RE.search(s):
        errs.append("control characters"); fixable = True
    if "\ufffd" in s:
        errs.append("U+FFFD replacement character")
    if SURROGATE_RE.search(s):
        errs.append("unpaired surrogate")
    m = MOJIBAKE_RE.search(s)
    if m:
        errs.append("possible mojibake %r" % m.group(0))
    return errs, warns, fixable


def scan(root, fix=False):
    """Returns (errors, warnings) as lists of 'path: message'."""
    errors, warnings = [], []
    for dp, dns, fns in os.walk(root, topdown=False):
        dns[:] = [d for d in dns if d not in SKIP_DIRS]
        if any(p in SKIP_DIRS for p in os.path.relpath(dp, root).split(os.sep)):
            continue
        for fn in fns:
            path = os.path.join(dp, fn)
            for p in check_name(fn):
                if fix:
                    new = os.path.join(dp, fix_name(fn))
                    if not os.path.exists(new):
                        os.rename(path, new); path = new
                        warnings.append("%s: renamed (%s)" % (os.path.relpath(new, root), p)); continue
                errors.append("%s: %s" % (os.path.relpath(path, root), p))
            if os.path.splitext(fn)[1].lower() in BINARY_EXT or not os.path.isfile(path):
                continue
            with open(path, "rb") as f:
                raw = f.read()
            errs, warns, fixable = check_text(raw)
            rel = os.path.relpath(path, root)
            if fix and fixable:
                with open(path, "wb") as f:
                    f.write(CTRL_RE.sub("", raw.decode("utf-8")).encode("utf-8"))
                warnings.append("%s: stripped control characters" % rel)
                errs = [e for e in errs if e != "control characters"]
            errors += ["%s: %s" % (rel, e) for e in errs]
            warnings += ["%s: %s" % (rel, w) for w in warns]
        for d in dns:
            for p in check_name(d):
                errors.append("%s: %s (directory)" % (os.path.relpath(os.path.join(dp, d), root), p))
    return errors, warnings


def report(root, fix=False):
    errors, warnings = scan(root, fix)
    for w in warnings:
        print("  WARN  " + w)
    for e in errors:
        print("  ERROR " + e)
    print("Character check: %d error(s), %d warning(s)" % (len(errors), len(warnings)))
    return not errors


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    sys.exit(0 if report(sys.argv[1], "--fix" in sys.argv) else 1)

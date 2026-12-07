"""Work around `pac solution unpack/pack` filename mismatches.

unpack writes file-column content using the real (decoded) filename (e.g. `a,b.jpg`) but the component XML keeps the
URL-encoded reference (`a%2Cb.jpg`). `pack` then fails on import with "File not found for file attribute filecontent".
`fix_filecontent_refs` makes every `<filecontent>` reference resolvable by also providing the file under the
referenced name (restore) or reports it (backup/verify).
"""
import glob
import os
import re
import shutil
from urllib.parse import unquote


def fix_filecontent_refs(folder, quiet=False):
    """Return (fixed, missing) lists. Copies decoded-name files to the referenced (encoded) name."""
    fixed, missing = [], []
    for xml in glob.glob(os.path.join(folder, "**", "*.xml"), recursive=True):
        base = os.path.dirname(xml)
        fdir = os.path.join(base, "filecontent")
        if not os.path.isdir(fdir):
            continue
        try:
            with open(xml, encoding="utf-8") as f:
                text = f.read()
        except (OSError, UnicodeDecodeError):
            continue
        m = re.search(r"<filecontent[^>]*>([^<]+)</filecontent>", text)
        if not m:
            continue
        ref = m.group(1).strip()
        target = os.path.join(fdir, ref)
        if os.path.exists(target):
            continue
        src = os.path.join(fdir, unquote(ref))
        if os.path.exists(src):
            shutil.copyfile(src, target)
            fixed.append((xml, ref))
        else:
            missing.append((xml, ref))
    if not quiet:
        for _, ref in fixed:
            print("  fixed filecontent name:", ref)
        for xml, ref in missing:
            print("  WARNING missing filecontent:", ref, "(%s)" % xml)
    return fixed, missing

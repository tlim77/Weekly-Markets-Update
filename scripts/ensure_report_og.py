#!/usr/bin/env python3
"""Ensure every weekly report page carries the preset banner og:image.

Report pages are generated outside this repo (Saturday weekly report), so
this runs on push and injects the standard Open Graph / Twitter image tags
pointing at assets/market-frame-og.jpg when they are missing. Idempotent:
pages that already have og:image are left untouched.
"""
import glob
import html
import re

OG_URL = "https://tlim77.github.io/Weekly-Markets-Update/assets/market-frame-og.jpg"
IMAGE_TAGS = (
    f'<meta property="og:image" content="{OG_URL}">\n'
    '<meta property="og:image:width" content="1200">\n'
    '<meta property="og:image:height" content="630">\n'
    f'<meta name="twitter:image" content="{OG_URL}">'
)


def patch(path: str) -> bool:
    text = open(path, encoding="utf-8").read()
    if "og:image" in text:
        return False
    if 'property="og:description"' in text:
        text = re.sub(
            r'(<meta property="og:description"[^>]*>)',
            r"\1\n" + IMAGE_TAGS,
            text,
            count=1,
        )
    else:
        match = re.search(r"<title>([^<]+)</title>", text)
        title = html.escape(
            match.group(1).strip() if match else "The Market Frame", quote=True
        )
        date = path.rsplit("/", 1)[-1][:-5]
        tags = (
            '\n<meta property="og:type" content="article">'
            f'\n<meta property="og:title" content="{title} | The Market Frame">'
            '\n<meta property="og:description" content="US and Singapore weekly '
            'market summary from The Market Frame.">'
            f'\n<meta property="og:url" content="https://tlim77.github.io/'
            f'Weekly-Markets-Update/reports/{date}.html">\n' + IMAGE_TAGS
        )
        text = re.sub(r"(</title>)", r"\1" + tags, text, count=1)
    if 'name="twitter:card"' in text:
        text = text.replace(
            '<meta name="twitter:card" content="summary">',
            '<meta name="twitter:card" content="summary_large_image">',
        )
    else:
        text = text.replace(
            IMAGE_TAGS,
            IMAGE_TAGS + '\n<meta name="twitter:card" content="summary_large_image">',
            1,
        )
    open(path, "w", encoding="utf-8").write(text)
    return True


if __name__ == "__main__":
    changed = [p for p in sorted(glob.glob("reports/*.html")) if patch(p)]
    print("patched:", ", ".join(changed) if changed else "none")

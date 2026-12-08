"""Wikitext to plain text, with the standard library only (no parser to install).

Good enough for reading: templates, tables, references, files, categories and markup
go; link texts, headings, lists and paragraphs stay. It errs on the side of dropping.
"""

from __future__ import annotations

import html
import re

COMMENT = re.compile(r"<!--.*?-->", re.S)
REF = re.compile(r"<ref[^>/]*/>|<ref[^>]*>.*?</ref>", re.S | re.I)
DROP_TAGS = re.compile(r"<(math|gallery|timeline|score|syntaxhighlight|source|imagemap|chem|graph|mapframe|"
                       r"templatedata|templatestyles|noinclude)[^>]*>.*?</\1>", re.S | re.I)
TAG = re.compile(r"</?[a-zA-Z][^>]*>")
MEDIA = re.compile(r"^(file|image|media|category|檔案|文件|图像|圖像|分类|分類|ファイル|画像|カテゴリ|파일|분류|"
                   r"datei|kategorie|fichier|catégorie|archivo|categoría|файл|категория|ملف|تصنيف|tập tin|"
                   r"thể loại|berkas|kategori)\s*:", re.I)
INTERWIKI = re.compile(r"^[a-z]{2,3}(-[a-z]+)?:", re.I)
EXTERNAL = re.compile(r"\[(?:https?:)?//[^\s\]]+\s*([^\]]*)\]")
BOLD = re.compile(r"'{2,5}")
HEADING = re.compile(r"^(={1,6})\s*(.*?)\s*\1\s*$", re.M)
LANG_CONVERT = re.compile(r"-\{(?:[^{}|;]*\|)?([^{}]*?)\}-")  # zh: -{zh-hans:…;zh-hant:…}- or -{…}-
MAGIC = re.compile(r"__[A-Z]+__")
SPACES = re.compile(r"[ \t]+")
BLANKS = re.compile(r"\n{3,}")
DROP_SECTIONS = re.compile(r"^(references|external links|see also|notes|further reading|sources|bibliography|"
                           r"參考文獻|参考文献|參考資料|参考资料|外部連結|外部链接|參見|参见|注釋|注释|延伸閱讀|"
                           r"参考文献|外部リンク|関連項目|脚注|참고 문헌|외부 링크|같이 보기|각주|"
                           r"einzelnachweise|weblinks|literatur|références|liens externes|voir aussi|notes et références|"
                           r"referencias|enlaces externos|véase también|примечания|ссылки|литература|см\. также)$", re.I)


def _strip_nested(text: str, open_: str, close: str) -> str:
    """Remove balanced ``open_ … close`` spans (templates, tables), nested ones included."""
    out, depth, i, n = [], 0, 0, len(text)
    lo, lc = len(open_), len(close)
    while i < n:
        if text.startswith(open_, i):
            depth += 1
            i += lo
        elif depth and text.startswith(close, i):
            depth -= 1
            i += lc
        else:
            if not depth:
                out.append(text[i])
            i += 1
    return "".join(out)


def _links(text: str) -> str:
    """[[target|label]] -> label, [[target]] -> target; files, categories and interwikis go (nested too)."""
    out, i, n = [], 0, len(text)
    while i < n:
        start = text.find("[[", i)
        if start < 0:
            out.append(text[i:])
            break
        out.append(text[i:start])
        depth, j = 0, start
        while j < n:
            if text.startswith("[[", j):
                depth += 1
                j += 2
            elif text.startswith("]]", j):
                depth -= 1
                j += 2
                if depth == 0:
                    break
            else:
                j += 1
        inner = text[start + 2:j - 2]
        if MEDIA.match(inner) or (INTERWIKI.match(inner) and "|" not in inner):
            pass
        else:
            label = inner.split("|")[-1] if "|" in inner else inner
            out.append(_links(label) if "[[" in label else label.split("#")[0] if "|" not in inner else label)
        i = j
    return "".join(out)


def clean(wikitext: str) -> str:
    text = COMMENT.sub("", wikitext)
    text = REF.sub("", text)
    text = DROP_TAGS.sub("", text)
    text = _strip_nested(text, "{{", "}}")
    text = _strip_nested(text, "{|", "|}")
    text = LANG_CONVERT.sub(lambda m: m.group(1).split(";")[0].split(":")[-1], text)
    text = _links(text)
    text = EXTERNAL.sub(r"\1", text)
    text = TAG.sub("", text)
    text = BOLD.sub("", text)
    text = MAGIC.sub("", text)
    text = html.unescape(text)
    lines, skipping = [], False
    for line in text.split("\n"):
        heading = HEADING.match(line)
        if heading:
            title = heading.group(2).strip()
            skipping = bool(DROP_SECTIONS.match(title))
            if not skipping and title:
                lines.append("\n" + title)
            continue
        if skipping:
            continue
        stripped = line.strip()
        if stripped.startswith(("|", "!", "{", "}")):  # table remnants
            continue
        if stripped.startswith(("*", "#", ":", ";")):
            stripped = "- " + stripped.lstrip("*#:; ").strip()
            if stripped == "-":
                continue
        lines.append(SPACES.sub(" ", stripped))
    return BLANKS.sub("\n\n", "\n".join(lines)).strip()

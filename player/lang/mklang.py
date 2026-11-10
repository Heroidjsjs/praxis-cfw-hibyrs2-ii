"""Translation table without HiBy's text.

   mklang.py split  LANG.TSV STOCK_STR OWN.TSV   keep our own translations; a line of a cell that is exactly
                                                 stock's translation of the same English line becomes "@"
   mklang.py build  OWN.TSV  STOCK_STR LANG.TSV  fill the "@" lines from the stock firmware's str/<lang>/*.ini

Stock's translations are never shipped: the build takes them from the user's own stock firmware
(rootfs usr/resource/str). Lines in a cell are written "\\n" in the file and matched one by one, case-insensitively,
as lang/lang.py did when the table was made. Cells whose lines don't pair up with the English ones are ours."""
import collections, html, os, re, sys

FOLDER = {'sc': 'simplified_chinese', 'tc': 'traditional_chinese', 'jp': 'japanese', 'korean': 'korean',
          'french': 'french', 'german': 'german', 'spain': 'spain', 'italian': 'italy', 'poland': 'poland',
          'russian': 'russian', 'ukrainian': 'ukrainian'}
NOSTOCK = {'off', 'on', 'ok'}                        # too short to trust out of context
SEP = '\\n'                                          # a line break inside a cell, as written in the file


def stock_tables(root):
    """{folder: {file:key: text}} from str/<lang>/*.ini (UTF-16)"""
    out = {}
    for lang in sorted(os.listdir(root)):
        d = os.path.join(root, lang)
        if not os.path.isdir(d): continue
        m = {}
        for f in sorted(os.listdir(d)):
            if not f.endswith('.ini'): continue
            try: t = open(os.path.join(d, f), 'rb').read().decode('utf-16')
            except Exception: continue
            for k, v in re.findall(r'<([A-Za-z0-9_]+)>([^<]*)</\1>', t):
                m[f + ':' + k] = html.unescape(v).replace('​', '').strip()
        out[lang] = m
    return out


def translator(stock):
    """line(english, folder) -> stock's translation of that English line, or None"""
    by_en = collections.defaultdict(list)
    for k, v in stock['english'].items():
        by_en[v.strip().lower()].append(k)

    def line(l, folder):
        keys = by_en.get(l.strip().lower())
        if not keys or l.strip().lower() in NOSTOCK: return None
        c = collections.Counter(stock[folder].get(k) for k in keys if stock[folder].get(k))
        return c.most_common(1)[0][0].replace('\t', ' ') if c else None
    return line


def rows(path):
    lines = open(path, encoding='utf-8').read().rstrip('\n').split('\n')
    return lines[0].split('\t'), [l.split('\t') for l in lines[1:]]


def main(mode, src, stock_root, dst):
    line = translator(stock_tables(stock_root))
    head, body = rows(src)
    n = 0
    for r in body:
        for i, code in enumerate(head[1:], 1):
            if i >= len(r): continue
            en, tx = r[0].split(SEP), r[i].split(SEP)
            if len(en) != len(tx): continue
            for k, (a, b) in enumerate(zip(en, tx)):
                if mode == 'split':
                    if b and b != a and line(a, FOLDER[code]) == b: tx[k] = '@'; n += 1
                elif b == '@':
                    t = line(a, FOLDER[code])
                    if t is None: raise SystemExit(f'no stock translation for {a!r} [{code}]: wrong stock firmware?')
                    tx[k] = t; n += 1
            r[i] = SEP.join(tx)
    open(dst, 'w', encoding='utf-8').write('\n'.join('\t'.join(r) for r in [head] + body) + '\n')
    print(f'{mode}: {len(body)} strings, {n} lines from stock')


if __name__ == '__main__':
    if len(sys.argv) != 5 or sys.argv[1] not in ('split', 'build'): raise SystemExit(__doc__)
    main(*sys.argv[1:])

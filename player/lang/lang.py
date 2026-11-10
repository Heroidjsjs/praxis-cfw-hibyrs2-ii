"""lang.tsv for rs2player: CFW strings (ui.json) x stock's translations (Thai left out).
A line of a CFW string takes mine.json's translation ({english line: {code: text}}) if it has one, else stock's own
translation of the same English text (str/<lang>/*.ini, case-insensitive).
usage: lang.py ui.json stock.json mine.json out.tsv [missing.json]"""
import json, re, sys, collections
COLS = [('sc', 'simplified_chinese'), ('tc', 'traditional_chinese'), ('jp', 'japanese'), ('korean', 'korean'),
        ('french', 'french'), ('german', 'german'), ('spain', 'spain'), ('italian', 'italy'),
        ('poland', 'poland'), ('russian', 'russian'), ('ukrainian', 'ukrainian')]
ui = json.load(open(sys.argv[1])); stock = json.load(open(sys.argv[2])); mine = json.load(open(sys.argv[3]))
by_en = collections.defaultdict(list)                     # english text (lower) -> stock keys
for k, v in stock['english'].items():
    by_en[v.strip().lower()].append(k)
NOSTOCK = {'off', 'on', 'ok'}                               # too short to trust out of context: mine
def stock_line(line, folder):
    keys = by_en.get(line.strip().lower())
    if not keys or line.strip().lower() in NOSTOCK: return None
    c = collections.Counter(stock[folder].get(k) for k in keys if stock[folder].get(k))
    return c.most_common(1)[0][0] if c else None
spec = re.compile(r'%[-+#0]*\d*(?:\.\d+)?[diuxXfgsc%]')
rows, missing, used_stock = [], set(), 0
for s in ui:
    if '\t' in s: continue
    lines = s.split('\n')
    cells = [s.replace('\n', '\\n')]
    for code, folder in COLS:
        out = []
        for l in lines:
            t = None
            if not re.search('[A-Za-z]', l) or re.fullmatch(r'[\d .,:%()+\-/≤°]*(?:min|s|h|kHz|dB|GB)?', l): t = l   # numbers
            if t is None: t = mine.get(l, {}).get(code)    # mine first: also where stock's match is out of context
            if t is None:
                t = stock_line(l, folder)
                if t is not None and t != l: used_stock += 1
            if t is None: missing.add(l); t = l
            if sorted(spec.findall(t)) != sorted(spec.findall(l)):
                raise SystemExit(f'format mismatch [{code}] {l!r} -> {t!r}')
            out.append(t.replace('\t', ' '))
        cells.append('\\n'.join(out))
    rows.append('\t'.join(cells))
open(sys.argv[4], 'w', encoding='utf-8').write('\t'.join(['en'] + [c for c, _ in COLS]) + '\n' + '\n'.join(rows) + '\n')
if len(sys.argv) > 5: json.dump(sorted(missing), open(sys.argv[5], 'w'), ensure_ascii=False, indent=0)
print(len(rows), 'strings;', used_stock, 'stock line translations;', len(missing), 'lines without a translation')

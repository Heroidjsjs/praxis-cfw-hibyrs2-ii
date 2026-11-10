"""stock str/<lang>/*.ini (UTF-16 XML-ish): {lang: {(file, key): text}}"""
import os, re, json, sys, html
root = sys.argv[1]
out = {}
for lang in sorted(os.listdir(root)):
    d = os.path.join(root, lang)
    if not os.path.isdir(d): continue
    m = {}
    for f in os.listdir(d):
        if not f.endswith('.ini'): continue
        raw = open(os.path.join(d, f), 'rb').read()
        try: t = raw.decode('utf-16')
        except Exception: continue
        for k, v in re.findall(r'<([A-Za-z0-9_]+)>([^<]*)</\1>', t):
            m[f + ':' + k] = html.unescape(v).replace('​', '').strip()
    out[lang] = m
json.dump(out, open(sys.argv[2], 'w'), ensure_ascii=False)
print({k: len(v) for k, v in out.items()})

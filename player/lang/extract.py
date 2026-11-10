"""CFW UI strings: those T() saw at runtime (RS2_LANG_MISS log) that are literals in rs2player.c"""
import re, sys, json
src = open(sys.argv[1], encoding='utf-8', errors='surrogateescape').read()
src = re.sub(r'/\*.*?\*/', '', src, flags=re.S)
src = re.sub(r'//[^\n]*', '', src)
lits = set()
tok = re.compile(r'"((?:[^"\\\n]|\\.)*)"')
# join adjacent literals: "a" "b" / "a"\n  "b"
for m in re.finditer(r'(?:"(?:[^"\\\n]|\\.)*"\s*)+', src):
    b = bytearray()
    for raw in tok.findall(m.group(0)):
      i = 0
      while i < len(raw):
        c = raw[i]
        if c == '\\':
            n = raw[i + 1]
            if n == 'x':
                j = i + 2; h = ''
                while j < len(raw) and raw[j] in '0123456789abcdefABCDEF': h += raw[j]; j += 1
                b.append(int(h, 16) & 255); i = j; continue
            b += {'n': b'\n', 't': b'\t', '"': b'"', '\\': b'\\', '0': b'\0'}.get(n, n.encode()); i += 2; continue
        b += c.encode('utf-8', 'surrogateescape'); i += 1
    lits.add(b.decode('utf-8', 'replace'))
seen = open(sys.argv[2], 'rb').read().decode('utf-8', 'replace').split('\x1e')
ui = sorted({s for s in seen if s in lits and re.search('[A-Za-z]{2}', s)})
json.dump(ui, open(sys.argv[3], 'w'), ensure_ascii=False, indent=0)
print(len(ui), 'strings;', len(lits), 'literals')

# plus literals passed straight to the UI helpers (paths the test run may not reach)
def unesc(raw):
    b = bytearray(); i = 0
    while i < len(raw):
        c = raw[i]
        if c == '\\':
            n = raw[i + 1]
            if n == 'x':
                j = i + 2; h = ''
                while j < len(raw) and raw[j] in '0123456789abcdefABCDEF': h += raw[j]; j += 1
                b.append(int(h, 16) & 255); i = j; continue
            b += {'n': b'\n', 't': b'\t', '"': b'"', '\\': b'\\', '0': b'\0'}.get(n, n.encode()); i += 2; continue
        b += c.encode('utf-8', 'surrogateescape'); i += 1
    return b.decode('utf-8', 'replace')
calls = r'\b(?:T|snprintf_T|label|opt_switch|opt_dropdown|opt_slider|sys_button|setting_row|lv_msgbox_add_title|lv_msgbox_add_text|lv_msgbox_add_footer_button|nav_set|lv_dropdown_set_options|confirm_box|info_box|shutdown_begin|list_btn)\s*\('
extra = set()
for m in re.finditer(calls, src):
    depth, j = 1, m.end()
    while j < len(src) and depth:
        depth += {'(': 1, ')': -1}.get(src[j], 0) if src[j] in '()' else 0
        if src[j] == '"':                                  # skip string bodies
            k = j + 1
            while src[k] != '"': k += 2 if src[k] == '\\' else 1
            j = k
        j += 1
    args = src[m.end():j - 1]
    for lm in re.finditer(r'(?:"(?:[^"\\\n]|\\.)*"\s*)+', args):
        s = ''.join(unesc(x) for x in tok.findall(lm.group(0)))
        if re.search('[A-Za-z]{2}', s) and not re.fullmatch(r'[a-z0-9_]+', s) and not s.startswith(('/', 'rs2player', 'RS2_')):
            extra.add(s)
allui = sorted(set(ui) | extra)
json.dump(allui, open(sys.argv[3], 'w'), ensure_ascii=False, indent=0)
print(len(allui), 'with the static ones; new:', sorted(extra - set(ui)))

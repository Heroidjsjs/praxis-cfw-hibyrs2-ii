import test_player as tp, sys
t=tp.T('test_language'); tp.T.setUpClass()
tsv=open('lang.tsv',encoding='utf-8').read()
rows=[l.split('\t') for l in tsv.rstrip('\n').split('\n')]; tr={r[0]:r for r in rows[1:]}
col=['sc','tc','en','jp','korean','french','german','spain','italian','poland','russian','ukrainian']
w=lambda en,lang: tr[en][rows[0].index(col[lang])] if lang != 2 else en
for lang in range(len(col)):
    for ts in (2,):
        sc = (f'wait 600\nexpect {w("Library", lang)}\naudit\ntapt {w("Settings", lang)}\nwait 300\n' +
              ''.join(f'tapt {w(x, lang)}\nwait 300\naudit\nback\nwait 300\n' for x in ('Output','Music mode','EQ','MSEB','Play','System')) +
              f'tapt {w("Playing", lang)}\nwait 300\naudit\nquit\n')
        try:
            t.run_ui(sc, files={'usr/share/rs2player/lang.tsv':tsv}, state={'lang':lang,'text_size':ts})
            bad=[l for l in t.ui_err.splitlines() if l.startswith('audit') and ' 0 problems' not in l and 'problems' not in l]
            print(col[lang], len(bad)); print('\n'.join(bad[:14]))
        except Exception as e: print(col[lang],'EXC',str(e)[-700:])

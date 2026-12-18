#!/usr/bin/env python3
"""Smoke-test index.html with Playwright. Exit 0 = safe to publish."""
import sys, os
from playwright.sync_api import sync_playwright
f = os.path.abspath(sys.argv[1])
errs = []
with sync_playwright() as p:
    b = p.chromium.launch()
    pg = b.new_page(viewport={'width': 1200, 'height': 900})
    pg.on('pageerror', lambda e: errs.append('pageerror: %s' % e))
    pg.goto('file://' + f + '#app')
    pg.wait_for_timeout(1500)
    for v in ('nhl', 'nba', 'cards'):
        try:
            pg.evaluate("homeEnter('%s')" % v)
        except Exception as e:
            errs.append('homeEnter %s: %s' % (v, e))
        pg.wait_for_timeout(700)
        t = pg.inner_text('body')
        for bad in ('NaN', 'undefined', 'Infinity', '[object Object]'):
            if bad in t:
                errs.append('%s view contains %s' % (v, bad))
    n = pg.evaluate("Object.keys(NHL_RAW).length + '/' + Object.keys(NBA_RAW).length + '/' + TEAMS.length")
    print('teams nhl/nba/nfl:', n)
    print('NHL GB days:', pg.evaluate("NHLGB_DATA.days.map(d=>d.label+':'+d.games.length).join(',')"), '| NFL GB week', pg.evaluate('GB_DATA.week'), 'games', pg.evaluate('GB_DATA.games.length'))
    b.close()
if errs:
    print('FAIL'); [print(' ', e) for e in errs]; sys.exit(1)
print('PASS')

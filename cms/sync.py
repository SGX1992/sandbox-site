#!/usr/bin/env python3
"""Writes the content the client edits in Notion into the SANDBOX page.

The client keeps dates, links, FAQs, founder quotes, team, logos, photos, the page texts and the
section images on the Notion page "SANDBOX website content" (cms/config.json has the link and the
database IDs). This script reads those tables and rewrites the marked regions of the page:

    <!--cms:NAME--> ... <!--/cms:NAME-->        in the HTML
    /*cms:NAME*/ ... /*/cms:NAME*/              in the inline script
    data-cms-href="KEY" href="..."              on links
    data-cms-img="KEY" src="..." alt="..."      on section images (table "Images")

Page texts (table "Texts") use the row's Key as the marker name, with a letter that says how the
text is set:

    <!--cms:t.KEY-->   plain text; a line break in Notion is a line break on the page
    <!--cms:h.KEY-->   headline: every line in Notion is a line on the page, *stars* set a word in orange
    <!--cms:s.KEY-->   figure: a leading $ or # is tinted
    <!--cms:w.KEY-->   the words that rotate in the hero, separated by commas

A text row that is empty, or a key the page does not know, changes nothing. {deadline} inside a text
stands for the application deadline from the table "Settings".

Everything outside the markers stays as written. What sits between the markers in the repository
is the fallback: the page as it was when the markers went in.

    python3 cms/sync.py check                    decide whether a deploy is needed (no image work)
    python3 cms/sync.py build --root <site dir>  rewrite <site dir> in place

The token comes from NOTION_TOKEN. It runs in .github/workflows/site.yml on every push and every
ten minutes; `check` writes deploy=true|false to $GITHUB_OUTPUT. A build never runs against the
working copy by accident: --root is required.
"""
import argparse, hashlib, html, io, json, os, re, sys, time, urllib.error, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
CFG = json.loads((HERE / 'config.json').read_text())
API = 'https://api.notion.com/v1'
WARN = []
FILLED = set()      # markers found on at least one page
MEDIA = {}          # one download per uploaded file, however many pages show it

def warn(msg):
    WARN.append(msg)
    print('! ' + msg, file=sys.stderr)

# ── Notion ───────────────────────────────────────────────────────────────────
def notion(path, token, body=None):
    req = urllib.request.Request(
        API + path, method='POST' if body is not None else 'GET',
        data=json.dumps(body).encode() if body is not None else None,
        headers={'Authorization': 'Bearer ' + token, 'Notion-Version': '2022-06-28',
                 'Content-Type': 'application/json'})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            detail = e.read().decode('utf-8', 'replace')[:300]
            if e.code in (429, 500, 502, 503, 504) and attempt < 3:
                time.sleep(3 * (attempt + 1)); continue
            sys.exit(f'Notion answered {e.code} for {path}: {detail}')
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt < 3:
                time.sleep(3 * (attempt + 1)); continue
            sys.exit(f'Notion not reachable for {path}: {e}')

def query(db, token):
    rows, cursor = [], None
    while True:
        body = {'page_size': 100}
        if cursor: body['start_cursor'] = cursor
        d = notion(f'/databases/{db}/query', token, body)
        rows += d['results']
        if not d.get('has_more'): return rows
        cursor = d['next_cursor']

def text(row, name):
    p = row['properties'].get(name) or {}
    return ''.join(x.get('plain_text', '') for x in p.get(p.get('type'), []) or []).strip()

def marked(row, name):
    """Text of a cell where the words set in italics or in a colour come back as *words*: Notion turns typed stars
    into italics, so that is how an orange word in a headline arrives here."""
    p = row['properties'].get(name) or {}
    out = ''
    for x in p.get(p.get('type'), []) or []:
        s, an = x.get('plain_text', ''), x.get('annotations') or {}
        if s.strip() and (an.get('italic') or an.get('color', 'default') != 'default'):
            lead, tail = s[:len(s) - len(s.lstrip())], s[len(s.rstrip()):]
            s = lead + '\n'.join('*' + l.strip() + '*' if l.strip() else l for l in s.strip().split('\n')) + tail
        out += s
    return out.replace('**', '').strip()

def first_file(row, name):
    for f in (row['properties'].get(name) or {}).get('files', []):
        kind = f.get('type')
        url = (f.get(kind) or {}).get('url')
        if not url: continue
        for host in CFG['site_hosts']:
            if url.startswith(host):          # a file that already ships with the site
                return {'site': url[len(host):].split('?')[0]}
        return {'remote': url, 'key': url.split('?')[0]}    # uploaded in Notion; the URL is signed
    return None

def shown(rows):
    """Ticked rows, lowest Order first; rows without a number go last, oldest first."""
    keep = [r for r in rows if (r['properties'].get('Show on website') or {}).get('checkbox')]
    def order(r):
        n = (r['properties'].get('Order') or {}).get('number')
        return (n if n is not None else 1e12, r.get('created_time', ''))
    return sorted(keep, key=order)

OPTIONAL = ('texts', 'images')       # added later; if one cannot be read the page keeps the text and images it was written with

def read_content(token, fixture=None):
    if fixture:
        raw = json.loads(Path(fixture).read_text())
    else:
        raw = {}
        for k, db in CFG['databases'].items():
            if k in OPTIONAL:
                try: raw[k] = query(db, token)
                except SystemExit as e: warn(f'table "{k}" could not be read, kept what the page was written with ({e})')
            else:
                raw[k] = query(db, token)
    c = {}
    c['settings'] = {text(r, 'Key'): text(r, 'Value') for r in raw['settings'] if text(r, 'Key')}
    c['faqs'] = [{'q': text(r, 'Question'), 'a': text(r, 'Answer')} for r in shown(raw['faqs'])
                 if text(r, 'Question') and text(r, 'Answer')]
    c['quotes'] = [{'name': text(r, 'Name'), 'quote': text(r, 'Quote').strip('“”"'), 'role': text(r, 'Role'),
                    'file': first_file(r, 'Photo')} for r in shown(raw['quotes'])
                   if text(r, 'Name') and text(r, 'Quote')]
    c['team'] = [{'name': text(r, 'Name'), 'role': text(r, 'Role'), 'file': first_file(r, 'Photo')}
                 for r in shown(raw['team']) if text(r, 'Name')]
    logos = shown(raw['logos'])
    for key, group in (('press', 'Featured by'), ('startups', 'Startup'), ('partners', 'Partner')):
        c[key] = [{'name': text(r, 'Name'), 'file': first_file(r, 'Logo')} for r in logos
                  if ((r['properties'].get('Group') or {}).get('select') or {}).get('name') == group]
    c['photos'] = [{'name': text(r, 'Name'), 'file': first_file(r, 'Photo')} for r in shown(raw['photos'])]
    if 'texts' in raw:
        c['texts'] = {text(r, 'Key'): marked(r, 'Text') for r in raw['texts'] if text(r, 'Key') and text(r, 'Text')}
    if 'images' in raw:
        c['images'] = {text(r, 'Key'): {'name': text(r, 'Key'), 'alt': text(r, 'Alt text'), 'file': first_file(r, 'Image')}
                       for r in raw['images'] if text(r, 'Key') and first_file(r, 'Image')}
    return c

def fingerprint(content):
    """Hash of everything that reaches the page. Signed download URLs are left out: they change hourly."""
    def strip(o):
        if isinstance(o, dict): return {k: strip(v) for k, v in o.items() if k != 'remote'}
        if isinstance(o, list): return [strip(v) for v in o]
        return o
    return hashlib.sha256(json.dumps(strip(content), sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:20]

def live_fingerprint():
    try:
        req = urllib.request.Request(CFG['live_snapshot'] + f'?t={int(time.time())}', headers={'User-Agent': 'sandbox-cms'})
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r).get('hash')
    except Exception:
        return None

# ── images ───────────────────────────────────────────────────────────────────
def site_file(root, rel):
    p = root / rel
    if not p.is_file():
        return None
    return rel + '?v=' + hashlib.sha1(p.read_bytes()).hexdigest()[:8]

def materialise(root, item, kind):
    """Returns (path relative to the site root, image width at 440 px height) or None.
    kind: photo (wall), portrait (team, quotes), logo, image (a section image, kept large)."""
    ref, label = item.get('file'), item.get('name') or kind
    memo = (json.dumps(ref, sort_keys=True), kind)
    if memo in MEDIA: return MEDIA[memo]
    MEDIA[memo] = got = _materialise(root, ref, label, kind)
    return got

def _materialise(root, ref, label, kind):
    from PIL import Image, ImageOps
    if not ref:
        warn(f'{kind} "{label}": no image, left out'); return None
    if 'site' in ref:
        if kind == 'portrait':          # the cut-out made with the speaker-faces tool, if this person has one
            cut = 'assets/cut/' + os.path.splitext(os.path.basename(ref['site']))[0] + '.webp'
            if site_file(root, cut): return site_file(root, cut), None
        rel = site_file(root, ref['site'])
        if not rel:
            warn(f'{kind} "{label}": {ref["site"]} is not in the site, left out'); return None
        if kind != 'photo': return rel, None
        with Image.open(root / ref['site']) as im:
            return rel, round(im.width * 440 / im.height)
    name = hashlib.sha1(ref['key'].encode()).hexdigest()[:14]
    out = root / 'assets' / 'cms'
    out.mkdir(parents=True, exist_ok=True)
    try:
        req = urllib.request.Request(ref['remote'], headers={'User-Agent': 'sandbox-cms'})
        with urllib.request.urlopen(req, timeout=60) as r:
            data = r.read(30 * 1024 * 1024)
        if kind == 'logo' and ref['key'].lower().endswith('.svg'):
            (out / f'{name}.svg').write_bytes(data)
            return f'assets/cms/{name}.svg', None
        im = ImageOps.exif_transpose(Image.open(io.BytesIO(data)))
        if kind == 'logo':
            im = im.convert('RGBA'); im.thumbnail((640, 640), Image.LANCZOS)
            im.save(out / f'{name}.png', optimize=True)
            return f'assets/cms/{name}.png', None
        if im.mode in ('RGBA', 'LA', 'P'):
            im = im.convert('RGBA')
            bg = Image.new('RGBA', im.size, 'white'); bg.alpha_composite(im); im = bg
        im = im.convert('RGB')
        if kind == 'portrait':
            side = min(im.size)
            left, top = (im.width - side) // 2, max(0, (im.height - side) // 3)   # faces sit above the middle
            im = im.crop((left, top, left + side, top + side))
            im.thumbnail((480, 480), Image.LANCZOS)
            im.save(out / f'{name}.jpg', quality=85, optimize=True)
            return f'assets/cms/{name}.jpg', None
        if kind == 'image':
            im.thumbnail((2000, 2000), Image.LANCZOS)
            im.save(out / f'{name}.jpg', quality=84, optimize=True, progressive=True)
            return f'assets/cms/{name}.jpg', None
        if im.height > 620:
            im = im.resize((round(im.width * 620 / im.height), 620), Image.LANCZOS)
        im.save(out / f'{name}.jpg', quality=80, optimize=True, progressive=True)
        return f'assets/cms/{name}.jpg', round(im.width * 440 / im.height)
    except Exception as e:
        warn(f'{kind} "{label}": image could not be read ({type(e).__name__}), left out. JPG, PNG or WebP work.')
        return None

# ── page ─────────────────────────────────────────────────────────────────────
E = lambda s: html.escape(s, quote=False)
A = lambda s: html.escape(s, quote=True)

def region(page, name, inner, js=False):
    a, b = (f'/*cms:{name}*/', f'/*/cms:{name}*/') if js else (f'<!--cms:{name}-->', f'<!--/cms:{name}-->')
    pat = re.compile(re.escape(a) + '.*?' + re.escape(b), re.S)
    page, n = pat.subn(lambda m: a + inner + b, page)
    if n: FILLED.add(name)          # a page carries only the markers of its own sections
    return page

def js_array(name, rows):
    body = ',\n '.join(json.dumps(r, ensure_ascii=False, separators=(',', ':')).replace('</', '<\\/') for r in rows)
    return f'const {name}=[\n {body}\n];'

def fill(items, least):
    """Moving rows need enough tiles to span a wide screen."""
    out = list(items)
    while out and len(out) < least: out += items
    return out

def number(v, fallback):
    v = re.sub(r'[^\d]', '', v or '')
    return v if v else fallback

def http_url(v):
    return v if re.match(r'https?://[^\s"<>]+$', v or '') else ''

# ── page texts ───────────────────────────────────────────────────────────────
def set_text(kind, v, deadline=''):
    """How a text from the table "Texts" is written into the page, by the letter in front of its marker."""
    if kind == 'h':
        lines = [l.strip() for l in v.split('\n') if l.strip()]
        return ''.join('<span class="line"><span>' + re.sub(r'\*(.+?)\*', r'<span class="grad-text">\1</span>', E(l)) + '</span></span>'
                       for l in lines)
    if kind == 's':
        v = E(' '.join(v.split()))
        return re.sub(r'^([$#])', r'<em>\1</em>', v)
    if kind == 'w':
        words = [E(w.strip()) for w in re.split(r'[,\n]', v) if w.strip()]
        return ''.join(f'<span>{w}</span>' for w in words + words[:1])      # the first word closes the loop
    out = '<br>'.join(E(l.strip()) for l in v.split('\n') if l.strip())
    return out.replace('{deadline}', f'<!--cms:deadline-->{E(deadline)}<!--/cms:deadline-->')     # the date stays a setting

def texts(page, table, deadline):
    def put(m):
        kind, key = m.group(1), m.group(2)
        if key not in table: return m.group(0)
        FILLED.add('texts')
        return f'<!--cms:{kind}.{key}-->{set_text(kind, table[key], deadline)}<!--/cms:{kind}.{key}-->'
    return re.sub(r'<!--cms:([thsw])\.([a-z0-9_]+)-->.*?<!--/cms:\1\.\2-->', put, page, flags=re.S)

def images(page, root, table, src):
    def put(m):
        row = table.get(m.group(1))
        got = materialise(root, row, 'image') if row else None
        if not got: return m.group(0)
        alt = f' alt="{A(row["alt"])}"' if row['alt'] else m.group(3)
        return f'data-cms-img="{m.group(1)}" src="{A(src(got[0]))}"{alt}'
    return re.sub(r'data-cms-img="([a-z0-9_]+)" src="([^"]*)"( alt="[^"]*")', put, page)

def bake(root, spec, c, stamp):
    path = root / spec['file']
    page = path.read_text(encoding='utf-8')
    pre = spec['prefix']
    s = c['settings']
    src = lambda rel: pre + rel

    # page texts and section images
    if c.get('texts'):
        now = re.search(r'<!--cms:deadline-->(.*?)<!--/cms:deadline-->', page)
        page = texts(page, c['texts'], s.get('deadline') or (html.unescape(now.group(1)) if now else ''))
    if c.get('images'): page = images(page, root, c['images'], src)

    # dates and links
    if s.get('deadline'): page = region(page, 'deadline', E(s['deadline']))
    else: warn('Settings: application deadline is empty, kept the previous text')
    if s.get('deadline_short') or s.get('deadline'):
        page = region(page, 'deadline_short', E(s.get('deadline_short') or s['deadline']))
    apply = http_url(s.get('apply_url'))
    if apply:
        page = re.sub(r'data-cms-href="apply_url" href="[^"]*"', lambda m: f'data-cms-href="apply_url" href="{A(apply)}"', page)
    else: warn('Settings: application link is not a full https:// link, kept the previous one')
    mail = s.get('email', '')
    if re.match(r'[^@\s"<>]+@[^@\s"<>]+\.[^@\s"<>]+$', mail):
        page = region(page, 'contact_email', f'<li><a href="mailto:{A(mail)}" data-cursor="link">{E(mail)}</a></li>')
    else: warn('Settings: contact email does not look like an address, kept the previous one')
    icons = {'linkedin': '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M16 8a6 6 0 0 1 6 6v7h-4v-7a2 2 0 0 0-2-2a2 2 0 0 0-2 2v7h-4v-7a6 6 0 0 1 6-6M2 9h4v12H2z"/><circle cx="4" cy="4" r="2"/></svg>',
             'instagram': '<svg viewBox="0 0 24 24" aria-hidden="true"><rect width="20" height="20" x="2" y="2" rx="5" ry="5"/><path d="M16 11.37A4 4 0 1 1 12.63 8A4 4 0 0 1 16 11.37m1.5-4.87h.01"/></svg>'}
    social = ''.join(f'<a href="{A(http_url(s.get(k)))}" target="_blank" rel="noopener" aria-label="{label}" data-cursor="link">{icons[k]}</a>'
                     for k, label in (('linkedin', 'LinkedIn'), ('instagram', 'Instagram')) if http_url(s.get(k)))
    page = region(page, 'social', social)

    # numbers
    n = {k: number(s.get('stat_' + k), d) for k, d in (('applications', '7500'), ('startups', '100'), ('cohorts', '8'), ('credits', '1'))}
    page = region(page, 'nums',
        f'<div><b><span data-count="{n["applications"]}">0</span><sup>+</sup></b><small>Applications</small></div>\n'
        f'      <div><b><span data-count="{n["startups"]}">0</span><sup>+</sup></b><small>Startups enrolled</small></div>\n'
        f'      <div><b><span data-count="{n["cohorts"]}">0</span></b><small>Cohorts since 2022</small></div>\n'
        f'      <div><b>$<span data-count="{n["credits"]}">0</span>m<sup>+</sup></b><small>Partner credits</small></div>')

    # FAQs
    if c['faqs']:
        def answer(a):
            paras = [p.strip() for p in re.split(r'\n\s*\n', a) if p.strip()]
            return ''.join('<p>' + E(p).replace('\n', '<br>') + '</p>' for p in paras)
        page = region(page, 'faqs', '\n      '.join(
            f'<div class="faq rv"><button data-cursor="link"><span>{E(f["q"])}</span><i class="pl"></i></button><div class="a">{answer(f["a"])}</div></div>'
            for f in c['faqs']))
    else: warn('FAQs: no entry is shown, kept the previous questions')

    # team
    team = [(m, materialise(root, m, 'portrait')) for m in c['team']]
    team = [(m, r[0]) for m, r in team if r]
    raw = lambda f: '' if '/cut/' in f else ' class="raw"'      # a photo without a cut-out fills its box instead
    if team:
        page = region(page, 'team', ''.join(
            f'<div><figure class="face"><img{raw(f)} src="{A(src(f))}" alt="" loading="lazy"></figure><div><b>{E(m["name"])}</b><span>{E(m["role"])}</span></div></div>'
            for m, f in team))
    else: warn('Team: no entry is shown, kept the previous team')

    # logos
    def logos(key):
        got = [materialise(root, x, 'logo') for x in c[key]]
        return [src(g[0]) for g in got if g]
    press = logos('press')
    if press: page = region(page, 'press', ''.join(f'<img src="{A(f)}" alt="" loading="lazy">' for f in press))
    else: warn('Logos: no "Featured by" logo is shown, kept the previous ones')
    rows, cut = [], 0
    for key in ('startups', 'partners'):
        files = logos(key)
        n = (3 if key == 'startups' and len(files) >= 24 else 2) if len(files) >= 16 else 1     # startups run in three rows
        size = -(-len(files) // n) if files else 1
        rows += [files[i:i + size] for i in range(0, len(files), size)]
        if key == 'startups': cut = len(rows)          # rows of startups come first, partner rows after
    if rows:
        speeds = ('.42', '.36', '.44', '.46', '.4')
        out = []
        for i, r in enumerate(rows):
            chips = ''.join(f'<div class="logo-chip"><img src="{A(f)}" alt=""></div>' for f in fill(r, 10))
            out.append(f'<div class="row" data-dir="{-1 if i % 2 else 1}" data-speed="{speeds[i % 5]}">{chips}{chips}</div>')
        page = region(page, 'community', '\n    '.join(out))
        page = region(page, 'community_startups', '\n    '.join(out[:cut]))      # the multi-page version shows the two groups on different pages
        page = region(page, 'community_partners', '\n    '.join(out[cut:]))
    else: warn('Logos: no startup or partner logo is shown, kept the previous ones')

    # founder quotes
    # A quote shows the logo of the founder's startup, found in the Logos table by the company name at the end of the role
    # ("CEO & Founder, Hulexo"). A photo in the quote's own row replaces the logo: as a cut-out if one exists, otherwise as supplied.
    by_name = {x['name'].strip().lower(): x for x in c['startups'] + c['partners'] if x['name'].strip()}
    quotes = []
    for q in c['quotes']:
        company = q['role'].rsplit(', ', 1)[-1].strip().lower() if ', ' in q['role'] else ''
        pic, kind = '', ''
        if q['file']:
            r = materialise(root, q, 'portrait')
            if r: pic, kind = src(r[0]), ('face' if '/cut/' in r[0] else 'photo')
        if not pic and company in by_name:
            r = materialise(root, by_name[company], 'logo')
            if r: pic, kind = src(r[0]), 'logo'
        quotes.append([E(q['quote']), E(q['name']), E(q['role']), pic, kind])
    if quotes: page = region(page, 'quotes', js_array('TESTI', fill(quotes, 6)), js=True)
    else: warn('Founder quotes: no entry is shown, kept the previous quotes')

    # photo wall
    photos = [materialise(root, p, 'photo') for p in c['photos']]
    photos = [[src(p[0]), p[1]] for p in photos if p]
    if len(photos) >= 12: page = region(page, 'wall', js_array('WALL', photos), js=True)
    else: warn(f'Photos: only {len(photos)} are shown, the wall needs at least 12. Kept the previous photos')

    path.write_text(page, encoding='utf-8')
    if spec.get('snapshot'): (root / spec['snapshot']).write_text(json.dumps({
        'hash': fingerprint(c), 'generated': stamp, 'source': 'notion',
        'counts': {k: len(v) for k, v in c.items()}, 'notes': WARN}, indent=1))

# ── commands ─────────────────────────────────────────────────────────────────
def output(**kv):
    for k, v in kv.items(): print(f'{k}={v}')
    if os.environ.get('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'], 'a') as f:
            for k, v in kv.items(): f.write(f'{k}={v}\n')

def summary(lines):
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as f: f.write('\n'.join(lines) + '\n')

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['check', 'build'])
    ap.add_argument('--root', help='site directory to rewrite (build)')
    ap.add_argument('--event', default=os.environ.get('GITHUB_EVENT_NAME', 'manual'))
    ap.add_argument('--fixture', help='JSON file with Notion query results per table, instead of calling Notion')
    a = ap.parse_args()
    token = os.environ.get('NOTION_TOKEN', '').strip()
    scheduled = a.event == 'schedule'

    if not token and not a.fixture:
        # Without a token the page ships as written. Once Notion has driven the live page, shipping
        # the fallback would roll the client's edits back, so that is refused.
        if scheduled:
            output(deploy='false', bake='false'); return
        if live_fingerprint():
            sys.exit('NOTION_TOKEN is missing, and the live page is filled from Notion. Not deploying the fallback over it.')
        output(deploy='true', bake='false'); return

    try:
        content = read_content(token, a.fixture)
    except SystemExit as err:
        # The key is there but Notion cannot be read (integration not connected to the page yet, or Notion is down).
        # As long as the live page has never been filled from Notion, the page as written is still the truth: publish it.
        # Once Notion has driven the live page this stays a hard stop, so a hiccup cannot roll the client's edits back.
        if a.cmd == 'check' and not scheduled and not live_fingerprint():
            print(f'! {err}\n! Publishing the page as written; Notion content is not connected yet.')
            output(deploy='true', bake='false'); return
        raise
    mark = fingerprint(content)
    if a.cmd == 'check':
        live = live_fingerprint()
        changed = mark != live
        print(f'notion {mark} · live {live}')
        output(deploy='true' if (changed or not scheduled) else 'false', bake='true')
        return

    if not a.root: sys.exit('build needs --root')
    root = Path(a.root).resolve()
    stamp = time.strftime('%Y-%m-%dT%H:%MZ', time.gmtime())
    for spec in CFG['pages']:
        if (root / spec['file']).is_file(): bake(root, spec, content, stamp)
    need = {'nums', 'social'}          # written on every run, whatever the tables hold
    if need - FILLED: sys.exit('markers missing from every page: ' + ', '.join(sorted(need - FILLED)))
    counts = ', '.join(f'{len(v)} {k}' for k, v in content.items())
    print(f'baked {mark}: {counts}')
    summary([f'**Content from Notion** `{mark}`', '', counts, ''] + [f'- {w}' for w in WARN])

if __name__ == '__main__':
    main()

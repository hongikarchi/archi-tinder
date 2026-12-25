"""Freeze the page a Playwright browser shows into one static HTML document for Figma's html_to_figma. How to use it: README.md here."""
import base64, json, re

# Gives each meaningful element that is on screen data-figma="role:name". `words` = [[start of its text, name], ...];
# without a match the name is the text's Latin letters and digits, else the role. Repeats get -2, -3.
TAG = r"""
words => {
  const ROLE = {article: 'section', a: 'link', textarea: 'field-area', input: 'field', ul: 'list', ol: 'list-ordered', li: 'item'};
  const used = new Set(), out = [];
  const seen = e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(e).visibility !== 'hidden' && r.x < innerWidth && r.right > 0 && r.y < innerHeight; };
  const text = e => (e.getAttribute('aria-label') || e.getAttribute('alt') || e.getAttribute('placeholder') || e.textContent || '').trim().replace(/\s+/g, ' ');
  const named = t => (words.find(([k]) => t.startsWith(k)) || [])[1] || t.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 40).replace(/-$/, '');
  for (const e of document.body.querySelectorAll('header,nav,footer,section,article,h1,h2,h3,h4,button,a,img,ul,ol,li,textarea,input')) {
    if (!seen(e) || e.dataset.figma || e.type === 'file') continue;
    const tag = e.tagName.toLowerCase(), role = ROLE[tag] || tag, box = ['header', 'section', 'article', 'footer', 'ul', 'ol', 'li'].includes(tag);
    const from = box ? e.querySelector('h1,h2,h3') : e, base = from && named(text(from)) || role;
    let n = base, i = 1; while (used.has(n)) n = base + '-' + ++i;
    used.add(n); e.dataset.figma = role + ':' + n; if (!e.id) e.id = 'f-' + out.length; out.push([role + ':' + n, tag, text(e).slice(0, 60)]);
  }
  return out;
}
"""

# Only for Make Web's own screens: page.evaluate(MAKE_WEB) before freeze(). Another project leaves it out.
MAKE_WEB = r"""
() => {
  // the sliding highlight becomes the chosen button's own background, so the button is one group in Figma
  for (const h of document.querySelectorAll('[class*="_highlight_"]')) { const box = h.parentElement, a = box.querySelector('[aria-current="page"],[aria-checked="true"],[aria-selected="true"],[aria-pressed="true"]'), r = h.getBoundingClientRect(), s = getComputedStyle(h);
    if (!a) continue; const near = [a, ...a.querySelectorAll('span')].map(e => { const q = e.getBoundingClientRect(); return [Math.abs(q.x - r.x) + Math.abs(q.width - r.width) + Math.abs(q.y - r.y) + Math.abs(q.height - r.height), e]; }).sort((x, y) => x[0] - y[0])[0];
    if (near[0] > 6) continue; Object.assign(near[1].style, {background: s.background, boxShadow: s.boxShadow, borderRadius: s.borderRadius}); if (s.borderTopWidth !== '0px') near[1].style.border = s.border; h.remove();
    for (const e of box.querySelectorAll('button,button>span')) { e.style.zIndex = 'auto'; if (!e.querySelector(':scope > [style*="absolute"]')) e.style.position = 'static'; } }
  // Figma has no backdrop brightness: same result over a light page with a darker fill
  const nav = document.querySelector('nav'); if (nav) { nav.style.background = 'rgba(0,0,0,0.64)'; nav.style.backdropFilter = 'blur(12px)'; }
  // the messages icon hides part of a line with a mask, which Figma draws whole: draw only the visible line
  document.querySelectorAll('nav svg path[mask]').forEach(p => { p.removeAttribute('mask'); p.setAttribute('d', 'M9 7V5a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2h-.5l.5 3-1.4-1.05'); }); document.querySelectorAll('nav svg defs').forEach(d => d.remove());
}
"""

JS = r"""
W => {
  const H = innerHeight;
  for (const a of document.getAnimations()) { try { a.finish(); a.commitStyles(); } catch (e) {} try { a.cancel(); } catch (e) {} }
  document.querySelectorAll('script,noscript,vite-error-overlay,link,template').forEach(e => e.remove());
  const cs = e => getComputedStyle(e), all = () => [...document.body.querySelectorAll('*')];
  // what is not seen goes
  for (const e of all()) { if (!e.isConnected || e.closest('svg') && e.tagName.toLowerCase() !== 'svg') continue; const s = cs(e);
    if (s.display === 'none' || ((s.opacity === '0' || s.visibility === 'hidden') && ['absolute', 'fixed'].includes(s.position))) e.remove(); }
  document.querySelectorAll('textarea').forEach(t => { t.textContent = t.value; });
  document.querySelectorAll('input').forEach(t => t.setAttribute('value', t.value));
  // a scrolled list keeps its place
  for (const e of all()) { const y = e.scrollTop; if (y > 0 && e.tagName !== 'TEXTAREA') { const k = [...e.children].find(c => !['absolute', 'fixed'].includes(cs(c).position)); if (k) { k.style.marginTop = (parseFloat(cs(k).marginTop) - y) + 'px'; e.scrollTop = 0; } } }
  // fixed parts: pinned to the page where they are now
  document.documentElement.style.cssText += `;width:${W}px;height:${H}px;overflow:hidden;margin:0`;
  document.body.style.cssText += `;position:relative;width:${W}px;height:${H}px;overflow:hidden;margin:0`;
  for (const e of all()) if (cs(e).position === 'fixed') {
    const r = e.getBoundingClientRect(), s = cs(e), w = s.width, h = s.height;
    Object.assign(e.style, {position: 'absolute', width: w, height: h, left: '0px', top: '0px', right: 'auto', bottom: 'auto'});
    const q = e.getBoundingClientRect(); e.style.left = (r.left - q.left) + 'px'; e.style.top = (r.top - q.top) + 'px'; }
  let css = '';
  for (const sh of document.styleSheets) { try { for (const r of sh.cssRules) css += r.cssText + '\n'; } catch (e) {} }
  return {H, css, theme: [...document.documentElement.attributes].map(a => [a.name, a.value]), body: document.body.innerHTML, bodyAttrs: [...document.body.attributes].map(a => [a.name, a.value])};
}
"""


def freeze(page, name, out, photos=None, words=(), width=390):
    """Write out/<name>.html and out/<name>.names.json. `photos`: folder behind the /__sample/<file>.jpg addresses of the fake answers."""
    names = page.evaluate(TAG, list(words))
    d = page.evaluate(JS, width)

    def units(t):  # Figma has no viewport: vh and vw become px
        t = re.sub(r'(?<![\w.#-])(-?\d*\.?\d+)(?:dvh|svh|lvh|vh)\b', lambda m: f"{float(m[1]) * d['H'] / 100:g}px", t)
        return re.sub(r'(?<![\w.#-])(-?\d*\.?\d+)(?:dvw|svw|lvw|vw)\b', lambda m: f"{float(m[1]) * width / 100:g}px", t)

    def attrs(a):
        return ''.join(f' {k}="{v.replace(chr(34), "&quot;")}"' for k, v in a if k != 'id')

    css = re.sub(r'@font-face\s*\{[^}]*\}', '', units(d['css']))
    body = re.sub(r'\ssrcset="[^"]*"', '', units(d['body']))
    html = (f'<!doctype html>\n<html{attrs(d["theme"])}><head><meta charset="utf-8"><title>{name}</title>'
            f'<meta name="viewport" content="width={width}"><style>/*FONTS*/</style><style>\n{css}\n*,*::before,*::after{{animation:none!important;transition:none!important}}</style></head>'
            f'<body{attrs(d["bodyAttrs"])}>{body}</body></html>')
    if photos:
        html = re.sub(r'(?:https?://[\w.:-]+)?/__sample/([\w-]+\.jpg)',
                      lambda m: 'data:image/jpeg;base64,' + base64.b64encode((photos / m[1]).read_bytes()).decode(), html)
    out.mkdir(parents=True, exist_ok=True)
    (out / f'{name}.html').write_text(html, 'utf-8')
    (out / f'{name}.names.json').write_text(json.dumps(names, ensure_ascii=False, indent=0), 'utf-8')

# Built screens to Figma: freeze a page into one HTML

`freeze.py` turns the page a Playwright browser shows into one static HTML document that Figma's `html_to_figma` turns into editable layers.
Freeze made-up data only: typed-in values and hidden text go into the file too.

- **In:** an open Playwright page. **Out:** `<out>/<name>.html` (styles collected, photos inlined, fixed parts pinned, `vh`/`vw` as px) and `<out>/<name>.names.json` (layer names).
- **Open the page:** run the front end locally, then in headless Chromium at 390 x 844 with `reduced_motion='reduce'`, answer every API call from fixtures with `context.route('**/*', ...)` and block other hosts. Photos come from a local folder at `/__sample/<file>.jpg`. Wait for a text of the screen and `document.fonts.ready`. For a long page, make the viewport as tall as the page first.
- **Call:** `freeze(page, 'login', Path('frozen'), photos=Path('photos'), words=[['로그인', 'login']], width=390)`. Make Web's own screens first run `page.evaluate(MAKE_WEB)`; other projects leave it out.
- **Fonts:** the page's `@font-face` rules are dropped. Put your own, with the font files as `data:` URIs, where the HTML says `/*FONTS*/`. Figma needs the same family, or it draws another one.
- **Send:** call `html_to_figma` with the file key and the page's node id. It answers with an address that works once, for an hour. POST the HTML there with `Content-Type: text/html` (50 MB at most) and the answer lists the new `nodeIds`. On 429 wait `retry_after_seconds`; two at a time worked. Nothing outside the file is fetched, so inline every picture. For several frames from one document, put each screen in a `.frame` element and pass `cssSelector: ".frame"`.
- **Layer names:** `freeze.py` writes `data-figma="role:name"` on each element (`words` gives names for text that is not Latin). Copy it to `aria-label` before sending, because Figma puts that into the layer's name; a picture's layer is named after its `alt`. Then clean the names with `use_figma`.
- **What differed in Figma:** text widths differ slightly, so lines broke elsewhere, and Korean broke inside words: put a `<br>` where the browser breaks. Text cut by CSS (`ellipsis`, `line-clamp`) needs a real `…`. SVG masks and `backdrop-filter: brightness()` are not drawn. Compare each frame with a browser screenshot.

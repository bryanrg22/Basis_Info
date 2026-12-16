# Landing site

The public landing page and its two entry pages, as plain HTML, CSS and JavaScript modules with
no build step.

| Page | File | What it is |
| --- | --- | --- |
| Landing | `index.html` | The product story, section by section, each with a working figure |
| Sign in | `signin.html` | The public sign-in page. Its buttons do not sign anyone in yet; they point visitors to the demo page. The team's real sign-in is the app (`web/index.html?mode=live#login`), which no public page links to |

On a phone the product is not offered (2026-11-23): the landing page and the demo form work, the
sign-in page shows a note to sign in on a computer instead of its form, and the app
(`web/index.html`) sends every product link to that page before any of its scripts run.
`src/phone.js` decides: a touch-first device (MDN's test: `navigator.maxTouchPoints`, then
`pointer: coarse`) whose screen is under 600 CSS px on its short side. Phones are 320 to 440 px
either way up; tablets start at 744 (iPad mini), and a narrow desktop window or a touchscreen
laptop is never sent away. The rule's cases are in `web/tests/phone-gate.test.cjs`.
| Book a demo | `demo.html` | The demo request form; it posts to the Basis API (`POST /v1/demo-requests`, `docs/api/DEMO_REQUESTS.md`) at the address in the page's `basis-api` meta tag |

## Layout

```
index.html, signin.html, demo.html
src/
  paper.css      the landing page's styles, and the base the entry pages build on
  entry.css      the sign-in and demo pages
  paper.js       the landing page's entry module (imports the figures below)
  entry.js       the entry pages' forms (imports terminal.js, earth.js and street.js)
  phone.js       the phone check: sets html[data-device=phone]; the app's entry script uses it too
  record.js, rooms.js, kitchen.js, trust.js, sign.js, reveal.js, connect.js, scroll.js
                 one module per figure or behaviour; each file's header says what it shows
  terminal.js, street.js, earth.js
                 the sign-in terminal and the demo page's two figures (street level, and from above)
  harbor.js      the Harbor House sample's room photos and inventories
  data/          what the figures draw, written by the tools below (never typed by hand)
tools/           the scripts that write src/data/, and the static build
vercel.json      headers and clean URLs for hosting
```

Every figure uses the synthetic Harbor House sample study (`web/live/sample-api.js`); no client
data appears anywhere on these pages.

### Styles: desktop, tablet and phone

Each stylesheet is organised by component, in page order. A component's base (desktop) rules come
first and its responsive rules (`@media`) sit directly beneath them, so a component's desktop,
tablet and phone styles are read and changed in one place rather than split across a separate
mobile file. The breakpoints are listed at the top of `paper.css`: 980px (tablets), 800px (the
header folds into the menu), 700px (phones) and 560px (small phones).

Where a desktop figure depends on side-by-side layout, the phone version is redesigned rather than
stacked, and a part that only earns its place beside the copy is left out: the hero's sources show on
desktop only (stacked, the three chips stay in the sentence as marks), and the record shows its
finished rows at once (the group chat story plays on desktop only).

## Running it locally

From the repository root:

```sh
python3 web/serve.py --port 3100
```

Then open `http://127.0.0.1:3100/site/landing/`. The figures that show room photos need the five
sample photos and their thumbnails in `web/assets/` (`kitchen.webp`, `kitchen-detail.webp`,
`living.webp`, `bedroom.webp`, `exterior.webp`, and `thumbs/`). They are not in git (listing-style
images of unknown licence); `web/README.md` says where to copy them from. The earlier street-level
figure (`demo.html?figure=street`) needs `web/assets/street-house.webp`, a street-level capture of a house on public ground, also not
in git (the picture is the map service's; `tools/street_measure.py` says how it is taken and
writes it). Without it the demo page hides the figure.
The demo page's figure, the overhead card (the address typed into an empty card, the aerial photo, the laser dots, the roof dots, the
outline and a side view, in a loop), needs `web/assets/aerial-house.webp` the same way; without it the card is hidden: the public
county's 2023 aerial photo of the house the step-by-step laser walk used (a private Fairfax County
home: the card names only its county, and its address and coordinates are never written), turned
so the ridge runs up the card and cropped by `tools/earth_measure.py`. `CARD_HOUSE=mo1222` builds
the earlier card from the public HABS house instead.

## Regenerating the figures' data

| Data | Command | Source |
| --- | --- | --- |
| `terminal.json` | `node web/site/landing/tools/terminal_data.cjs` | the sample engine's priced schedule |
| `kitchen.json`, `living.json`, `bedroom.json`, `exterior.json` | `tools/localize_photos.py` (header has the command) | the product's photo localizer; a paid call per photo |
| `street.json`, `web/assets/street-house.webp` | `python3 web/site/landing/tools/street_measure.py <close.png> <framing.png>` (header says how the two captures are taken) | one street-level picture; the scale from its brick coursing, checked against the house's published measured drawings |
| `earth.json`, `web/assets/aerial-house.webp` | `cd backEnd && BASIS_ENV=test PYTHONPATH=$PWD BASIS_EVAL_DATA_DIR=~/basis-eval-data uv run --offline python ../web/site/landing/tools/earth_measure.py`, from a checkout of the newest main | the product's lidar shell for the house (`basis.geo.shell.derive_kept` under today's settings) on its cached public lidar points: every dot inside the picture, the roof and wall outlines and the side view's heights, placed on the gather's aerial photo by its own map box |
| `room-masks.json` | `python3 web/site/landing/tools/room_masks.py` | the localizer output above |

`tools/crop_check.py` checks that the kitchen figure's labels sit on empty wall or floor.

## Link previews

Each page's head carries Open Graph tags, so a link pasted into Messages, Slack, LinkedIn, WhatsApp or X
shows the basis card instead of whatever large image the page happens to load first. It follows Apple's
TN3156 ("Create rich previews for Messages"): the title is the page's own (`og:title`), the brand goes in
`og:site_name`, the image is graphical (the logo; the words are left to the title), at least 900 px wide,
and there is a square touch icon of at least 108 px. The card is 1200 x 630 (1.91:1, LinkedIn's minimum
1200 x 627) drawn at 2x.

| File | What it is |
| --- | --- |
| `web/site/assets/share/card.png` | `og:image`, 2400 x 1260 |
| `web/site/assets/share/apple-touch-icon.png` | the touch icon, 360 x 360 |
| `tools/share_image.html`, `share_logo.svg`, `share_mark.svg` | what they are drawn from |

`node web/site/landing/tools/share_image.mjs` redraws both (its header says what it needs); a redrawn PNG
needs its line in `tooling/client_data_exceptions.txt` re-pinned (`shasum -a 256`). `og:url` and
`og:image` are absolute and name the production address, `https://basis-landing-xi.vercel.app`, because
crawlers do not all resolve relative URLs; a preview of any deployment's address then shows the same
card. When the site moves to its own domain, change that address in the three pages. Messages caches a
preview per link on each device, so a link already sent keeps its old preview; a new message with the
link (or the link with a query such as `?v=2`) fetches the new one.

## Building for hosting

```sh
node web/site/landing/tools/build_static.mjs [outDir]
```

writes a self-contained folder (default `web/site/landing/dist/`, not tracked): the three pages at
the root, `src/`, every asset the pages load under `assets/`, and `vercel.json`. Deploy that folder
to any static host; with Vercel, `vercel deploy <outDir>`. Before a public deploy, set the demo
page's `basis-api` meta tag to the deployed API, and add the site's origin to the API's
`DEMO_REQUEST_ALLOWED_ORIGINS`.

### Checking a build

Serve the folder (`python3 -m http.server -d <outDir> 8790`) and load each page at desktop and
phone widths with the browser's network panel open: no request should fail. A page that adds an
asset must add it to the lists at the top of `tools/build_static.mjs`.

# Basis visual design review

## December 2026: one item seen in several photo groups (Assets review)

The screens for docs/api/REVIEW_RULES.md 7.6 and 7.7 (`live/same-items.js`,
`live/same-items.css`; FRONTEND_BACKLOG section 33), seen on the sample's `&same=` rows only and
scored by the same two-model council over three rounds against the polish branch fed the same
rows. What it does, each the maintainer's to redirect:

* **One line per item in the schedule.** The row that carries the item reads as the item
  ("Windows, whole property", "Driveway, whole property") with the property's count under its
  name ("12 counted outside in 3 groups; 4 seen again from inside in 3 groups"). The rows
  counted on it sit under it on a tinted band joined by a branch line, as a file's changes sit
  under its header in a code review: "Seen in Street", with "4 of the 12 windows" for a group in
  the count, "1 window seen again from inside, not added" for the other side's groups, no
  quantity of their own ("—") and "In the 12", "Not added" or "Included above" where the dollars
  would be. Their status is a settled grey-green ("Counted once", "Linked by you"), not the
  review amber, and they carry no amber bar: settling them is Keep separate or nothing. A row
  whose carrying row a filter hides stands alone and says which row carries it. The side of a
  group is the API's (`exterior` and `parking` outside; `other`, `ambiguous` and `mechanical`
  none; every other room type inside).
* **Questions above the schedule.** Each suggestion is a question ("The same driveway as the
  Street row?") with Yes and No, grouped by label with "Yes to all", and, when both rows are
  priced, the dollars Yes takes off the schedule. An answer waits in Review & send with Undo;
  nothing changes before it is sent.
* **The asset page.** A carrying row shows a table of its groups (side, what each saw, whether it
  is in the line's count) and a sum line ("On this line: 12 = Front yard 5 + Street 4 + Side
  yard 3; 4 seen again from inside, not added"). A row counted on another shows no 0 or $0.00:
  its facts and cost card say the dollars are on the carrying row, which is a link. Same item
  as... opens a picker of the other rows (same label first, each with its room and price) that
  says what leaves the schedule and what a link sets aside, and waits for a row to be chosen.
* **The Correct dialog** says whose change it is before saving: the whole line's on the
  carrying row, that room's on a row counted on it (which then stands apart), a folded or
  linked row's, or a row measured with another. A folded row's quantity field is empty, says
  "On another row" and shows what its photographs saw. The note that the count cannot change
  at Assets is left out on these rows, where it can.
* **Words.** Every new flag reads as a plain sentence with a plain fix (the catalogue's own
  texts name settings and documents); the API's sentence for an engineer's material that is not
  priced is shown as sent; Review & send titles each row with its room and says what the answer
  does to the dollars. A dialog with more below its buttons shades their top edge.

Open, not changed (the reviewers disagreed or only one asked): the photographs of both groups
beside a question (Sol, every round); blue on the answered states and the whole-line note
(Opus, every round); one amber card instead of the "Counted on another row" card and the flags
card on a folded row's page; the carrying row's Room cell ("Front yard" for the whole
property); the in-table question tag wrapping to two lines; the scope in the dialog's title;
the source and receiving rows side by side in the picker and Review & send.

**Final check (one read-only reviewer per window size, over all 72 screens of both branches).**
None found a same-item screen that blocks work. Changed after it: the fix under a suggestion
no longer sends the engineer to the Assets page from the asset page that asks the question
("Answer the question about this row"); a folded row's Correct dialog says its unit price is
"On another row" instead of "Unpriced"; "Its own item" fits its words; the API's material
sentence sits in the review list with the flags instead of under it; a disabled button in a
dialog looks disabled (Mark as the same item looked ready before a row was chosen; dialogs sit
outside the workspace, whose disabled style did not reach them); support codes read "For
support:" as the Property screens' do. Still open: the photo caption "none counted" on a group
that counted the item (FRONTEND_BACKLOG 33, the API's evidence); the Cost calculation's "="
hanging at 834 px (a layout from before these screens); "Basis AI:" in the Correct dialog's
hints (as on main).

## November 2026: tablet widths and one app (UI polish after the Property area)

The app's smallest supported screen is a tablet (834 px); phones get the sign-in notice (PR #186).
Every screen was captured at 1440 x 900, 1280 x 800 and 834 x 1112 on the sample, with automated
checks for clipped text, sideways page scroll, console errors and serious axe issues, and scored by
a council over seven rounds (two models from different providers from round four; round seven
added the street-level screens and was the last, the scores having been flat since round four).
What changed, each the maintainer's to redirect:

* **Home's study rows share one set of columns** (CSS subgrid), each as wide as its widest entry:
  a status is never cut ("Failed at Appraisal · retry") and the columns line up from row to row.
* **The assets schedule** wraps names and categories, puts a quantity's tag (Draft, Traced) under
  its number, and below 1000 px keeps asset, quantity, total, status and actions: the room moves
  under the category, the unit cost stays on the asset's page, and Details gives way to the name,
  which opens the same page. Hidden columns are zero-width, not removed, because the group rows'
  colspan counts every column.
* **Library** stacks the stage above its status below 1380 px; at tablet width its columns size to
  their content and the client gives way. **Team** drops the open-studies count and an invitation's
  sent date at tablet width.
* **One stepper.** Below 1000 px the step bar is the compact stepper (number above label, as
  Material's alternative-label stepper; a done step's check says Completed). Study progress's stage
  list uses the review pages' tile for the current step, and the same compact form at tablet width.
  The step waiting for review keeps its amber number. Done steps use the icon set's check.
* **The measure tool's foot has its own space.** The controls scroll in their own body (with a
  shadow only when there is more) above a short foot: the Verified mark, Clear and Save, so the
  whole statement is on screen when saving and the foot never covers a row. Undo, Redo and Delete
  corner sit in the picture's toolbar beside the zoom, as a drawing canvas keeps them by the
  drawing (Excalidraw, tldraw); Ctrl or Cmd+Z and the Delete key still do the same; the tool's
  instructions sit on a line under that toolbar, by what they describe. Beside the picture the
  panel leads with the answer: who drew the outline, the result and its edges (or openings), then
  the controls, so at 1280 x 800 a drafted patio's four edge rows show whole. Below 1000 px the dialog stacks: the picture takes
  the height left, and under it the controls sit on the left with the result and its edges on the
  right, the foot under both. The picture chips wrap. An area's total is a tag like the edge
  lengths (two lines on one plate), not a halo. An area with cut-outs puts its total at the interior point farthest from every edge
  (the pole of inaccessibility, as Mapbox's polylabel), never on a cut-out; when the total would
  sit on an edge's length (a narrow strip) it goes where the diagram's name placer finds room, beside
  the shape with a short leader if need be.
* **Rows of figures** (an asset's facts, Results' totals) keep each value on one line, wrap whole
  figures when narrow, and draw their own dividers. A step's status wraps inside its tile.
* **Correction dialogs:** a "Basis AI" or "Set by you" line wraps flush under its label and fields
  in a row line up by their inputs. A disabled button keeps its disabled look under the pointer.
* **One icon set at one weight.** Every icon is drawn with a 1.5 px stroke on screen whatever its
  size (non-scaling stroke, as Lucide's absoluteStrokeWidth), and interface icons snap to four
  sizes: 12 inline with small text, 14 in small buttons, 16 by default, 20 in the navigation
  (they were drawn at nine sizes from 12 to 22). The zoom buttons, the disclosures (the Edges
  table, the passed checks) and the updated-study pill use the set instead of text characters or
  the browser's triangle. Measure carries a ruler as Edit carries a pencil; the Property page's
  "again" actions carry the refresh mark. At tablet width a row's actions are text only.
* **Lot facts and captions:** a figure and its unit never break apart (5,210 SF); the four sides'
  captions all have the same lines (the face and where it looks, then the date, then the source);
  the diagram's source sits in the key strip under the drawing, not in a box on its corner.
* **The step bar** gives each step the width its words need (the rest shared), so "Needs
  signature" stays on one line; the sticky schedule header keeps its rule and a soft shadow as a
  layer over the rows passing under it; at tablet width the status column fits "Needs review".
* **Messages** sit on the review's decision bar (its own chrome), not over the table's last rows;
  at tablet width, where the bar has no free middle, they show at the top under the app bar.
* **The decision bar has its own space.** It is docked as a band across the foot of the
  workspace and the page reserves its height, so the last rows scroll clear of it instead of
  passing under it.
* **The street-level screens** (the Street level tab, Check from the street, the Street view tag on
  a row) use the same parts as the rest: the notice that a saved view is no longer offered sits
  above the picture, the limit of twenty views is said where Save would be, dates are whole
  ("August 2024"), and a label keeps its abbreviations ("AC condenser"). The sample shows them
  with a drawn stand-in for the viewer (`&street=`, `live/sample-street-view.js`): no real
  imagery, no key and no request to the provider in mock mode.
* **Small things from the final check:** the "rows have no price" heading counts only the rows
  still without a price; the confirm button of a removal is filled (red); Edit measurement is
  the size of Correct classification; checkboxes and inputs take the app's green and corners;
  "Needs signature" has its dot; a public picture's mark stays on one line.
* **Lengths on the picture never meet.** A cut-out's lengths go inside the hole when they fit there
  (as a drawing dimensions a hole), outside when not, and one that would land on the outer
  shape's lengths is left to the panel; a line's total is a tag like every other length and
  stays on the picture; the area's total also clears a photo's scale label.
* **Breadcrumb and words:** the breadcrumb ends on the page ("Studies › Harbor House › Property");
  an asset's classification method reads in words ("Classification rule", not "rules"). On the
  Library at tablet width an engineer's name wraps at its space; on Team an email breaks only
  after its @ and a licence number never inside itself.
* **Accessibility:** the account menu, the edge labels and the Edges table's lengths are named so
  their visible text is in their names (WCAG 2.5.3); the measuring overlays are labelled groups,
  since they hold focusable corners.

Open, not changed: the two error figures on Draft it (FRONTEND_BACKLOG section 25, the
maintainer's decision); edge labels of a small cut-out sit close to the outer edge's labels; a
diagram's scale box can sit over a dimension at some pans; edge tags round to whole feet where
the Edges table shows inches. Round seven's two reviewers named no fix in common; what each
asked for alone is in FRONTEND_BACKLOG section 32.

**Final check (one read-only reviewer per window size, over every screen).** One finding blocked
work: at 834 px the facade photo shrank to nothing after the first corner click (the picture's
frame had a 300 px floor taller than the space left once the hint grew a line; the floor is gone,
and the photo keeps its size). Also changed: the street-level note no longer reads as the viewer
failing; the saved-view notice spans the viewer (the page's 75ch paragraph limit cut it short);
the row tag reads "From the street", not a product's name; the viewer's error text is centred;
support codes under a flag read "For support:". Still open, from before these rounds or the
sample's figures: the two error figures on Draft it (above); the reconciliation banner's "building
basis" not on the Results screen; "3 assets are unpriced" beside "Sign the report"; the
renovation evidence naming the pool where the patio changed; the pin note beside "found by the
address search"; "Basis AI:" in field hints; "lidar shell" in the facade help; lower-case "pm"
in the paused banner; "Result JSON" and "Allocation CSV" naming formats; the Live badge beside
"Sample data". Not checked: an 834 px window shorter than 1112 px.

## November 2026: Measure tool

A length on every edge of a traced shape, as Fusion 360 and EagleView show them, editing after
drawing, typed lengths, measuring on photos, and the AI's original beside the engineer's edit
(`live/property.js`, `live/property-model.js`, `live/property.css`; EVAL_REPORT 104;
`docs/review_2026-10-15/AI_MEASUREMENT_PLAN.md` sections 3 and 6). The screen is the maintainer's
to redirect.

* **One tool, two places.** The Property page's side panel (as before) and a dialog opened by
  Measure on the Assets list and Measure or Edit measurement on the asset page, so a row is
  measured where it is reviewed. Every row with an area or a length offers Measure (the engineer
  can measure and change any such quantity, not only one the takeoff could not size: roof,
  siding, flooring are priced by formulas); it is the primary button only on a row held for a
  measured quantity. On the live study (2026-11-25) 71 of 388 rows offer it.
* **The picker.** The property's top-down pictures (outside items, the pin confirmed) as chips;
  then the asset's own photos as up to eight thumbnails (where it was seen, then its room's); every
  other photo behind one "All photos (52)" list. A study with 52 photos had pushed the picture
  below the fold as 52 chips.
* **Picture and controls together.** The dialog fills the window: the picture takes the height
  left (CSS container units fit it to the pane), the controls sit beside it and scroll on their
  own with Undo to Save pinned at their foot. Checked at 1440 x 900 and 1280 x 800: the picture
  and Save are both on screen with no page scroll. Below 1000 px wide it stacks.
* **Labels.** Feet and inches to the nearest inch at each edge's middle, outside the shape, turned
  along the edge but never upside down; whole feet when the full text does not fit on screen,
  none when nothing fits (the Edges table lists every edge). Area and perimeter (SY when the unit
  is SY) at a point inside the shape; a line's total at its end; a wall face as length x height.
  Label and handle sizes follow the screen (picture pixels per screen pixel measured after each
  render), so they read the same at every zoom.
* **Editing.** Drag a corner (pointer events: mouse, pen, touch), drag an edge's middle dot to add
  one, Delete or Backspace (or the button) removes the selected corner, arrows move it a pixel
  (Shift: ten), + adds a corner after it. Undo and Redo (Cmd/Ctrl+Z, Shift+Cmd+Z, Ctrl+Y) cover
  drawing and editing. Snap (on by default, a visible toggle) pulls to the shape's corners, then
  the parcel's corners, then its edges, within 8 screen pixels. An edit that makes a ring cross
  itself, or puts a corner off the picture, is undone with the server's words.
* **Typed lengths.** Click a label (or Enter on it, or a length in the Edges table) and type
  54'-3", 54' 3", 54.25, 54.25 ft, 36 in or 16.5 m: the far corner moves along the edge and the
  label always matches the geometry (Fusion's driving dimension, never AutoCAD's text override).
  When both corners of the edge are square (within 3 degrees: the sample's model draft has corners
  2.05 degrees off), the far side slides with it and a rectangle stays a rectangle, as a sketch
  with perpendicular constraints would; otherwise the next edge stretches.
* **The original.** A stored measurement (a model's draft; there are none yet, the sample has one
  with `&measure=draft`) opens as it is with "Drafted by Basis · not verified". Once changed, the
  draft stays dashed yellow beside the new shape, changed labels turn amber, and the Edges table
  shows the draft's length and the change per edge. Verified is a checkbox: on by default for an
  engineer's own trace, off for a draft until the engineer ticks it.
* **Photos.** Scale first (a photo opens on the Scale tool): two clicks on something of known
  length and its length typed or picked from the hints; the area and line tools wait for it. The scale line is drawn with its length.
* **Zoom.** A small shape opens zoomed onto it (2x or 4x); the zoomed picture keeps its scroll
  across renders.
* **Photo | Diagram.** A switch beside the zoom on every georeferenced top-down view (not on
  photos) swaps the picture for a clean plan in the same pixels: light ground, lot lines (adjacent
  dashed), each measured item in its type's colour with its lengths and total, a key, north, a scale
  bar in round feet and the picture's date and source. The overlay is the same in both, so a shape
  can be traced on the photo and checked on the plan. Photo by default; the choice is kept in this
  browser. The lidar's roof outline is drawn grey with its edge lengths and in the key, and the
  tool snaps to it (in photo mode too): the shape's own corners first, then the building's corners
  and edges, then the parcel's. The north arrow, scale bar and source sit in the stage's corners
  over the picture, so they stay on screen when zoomed (the scale bar a round length chosen for the
  current zoom); no length or name is placed under them, at any zoom or scroll. The key is a strip
  at the top of the bar under the picture, one line per item, so it never covers the drawing. A
  name sits inside its shape or outside every other, with a leader that crosses no label, lot line
  or other shape; else it is left out and named in the title (it stays in the key). Captures 40 to 47 (sample) and 50 to 59 (live).

Headless captures at 1440 x 900 on the sample (`?mode=live&api=sample&sample=assets&property=confirmed&measure=draft`),
kept with the private work files (`$BASIS_EVAL_DATA_DIR/work/measure_tool/`): 01 to 27 on the
sample (the list, the fence traced and typed, a drag, the patio draft edited with its original, a
refused crossing, the photo with its scale, the send, the read-only card, the Property page
zoomed, Measure on every row, the picker and layout at both sizes, a rectangle typed and still
square), 30 to 35 on the live study (the list, the picker over 52 photos, a counter measured on its
photo, restored after a reload from the server's draft, removed again). Draft it and the facade
mode (EVAL_REPORT 111; `&facade=exif` or `nolens`): 80 to 92 (the Draft it panel, a box, the
draft received, edited with its original dashed, saved, a refusal; the west wall opened in Facade,
the wall clicked with the shell's side, six openings measured, saved, no lens asked and worked out
from the vanishing points, a phone).

## November 2026: Property

The study's dated pictures of its property, its public records and the tracing tool
(`live/property.js`, `live/property-model.js`, `live/property.css`; `README.md`, "The Property
area"). The screen design is the maintainer's: everything below is a proposal to redirect.

### Where it sits, and why

* **Not a step.** The step bar is the gates (Upload to Report & sign); a capture is a background
  record that starts at intake and serves every gate (the appraisal's site check, the components
  of the outside, the assets' measurements, renovation dates). A step would read as something to
  approve. It sits with the other study records (History, Study inputs, Results) as a link, and
  as a card at the top of Study progress's side column, above Study details.
* **The card asks the first question.** `docs/review_2026-10-15/PROPERTY_CAPTURE.md` section 7.2:
  the first thing the engineer sees is the point the search found. The card shows the close
  aerial with the pin and, until it is confirmed, "Is this the right house?" as its action.
* **Measuring starts from the row.** A row the takeoff could not size gets Measure on the assets
  review (the row is where the engineer finds the problem); it opens the Property area on the
  suggested picture with the tool in the side column, and Save puts the measurement with the
  review's other corrections, so it is sent, reviewed and audited like them.

### Decisions (each the maintainer's to change)

* **Map-free.** The pin is moved by clicking the house on a top-down picture: no map library, no
  provider tiles; the picture is already of the place. A point can only be dropped on a picture
  the capture took, so an address that found no place is fixed by editing the address.
* **Pictures on the photo workspace's forest canvas**, with an opaque caption line under each:
  date, season, pixel size, then the source or credit (the credit is required by public sources
  and names no provider in the sample). Overlays use a light halo under a dark line so they read
  on any picture: the parcel yellow (adjacent parcels dashed), the pin red, the tracing green,
  cut-outs dashed amber.
* **Default view:** the wide aerial while the pin is unconfirmed (the house in its setting), the
  close aerial after; the suggested `measure_on` view when measuring. Phones always open on the
  close aerial (the wide one shows the house at a few pixels).
* **"Stale" views.** The API marks a view stale when the pin's version changed, and confirming
  the pin changes the version without moving it, so every confirmation would ask to take the
  pictures again (6 page loads an hour per worker). The app treats a stale view whose centre is
  still the pin as current and asks for a retake only when the point moved. Reported to the
  backend; the fix belongs there (compare the point, not the version).
* **Pixels to lon/lat** use the WGS84 radii of curvature at the view's centre, the same ones the
  server measures with (`basis/domain/traced.py`), not the backlog's rounded 111,320 and 110,540
  metres a degree: those would bias a traced area by about half a percent at 43 degrees north
  (`tests/property-model.test.cjs` measures it). A public view converts through its exact Mercator
  box. A public image has a year, not a date, so a measurement on it leaves `captured_on` out and
  the review flags it undated; the tool says so before saving. Coarse public years (over 0.5 m a
  pixel) are for seeing, not measuring.
* **The tracing interaction** follows the measuring tools engineers know: the area or length
  updates with every click, as in QGIS's measure tool and Esri's area measurement widget (area and
  perimeter of the polygon being drawn, with a clear action); an area closes by clicking its first
  corner (highlighted once there are three), a line finishes by clicking its last point again,
  Enter or Finish line (QGIS finishes on a right click, which nobody finds); Undo, Clear and Esc;
  zoom to 400 % with the picture scrolling under a fixed toolbar. Shapes stay with the picture
  they were drawn on, and carry over only to a picture with the same georeference (every dated
  view shares the close aerial's camera). References: [ArcGIS AreaMeasurement2D](https://developers.arcgis.com/javascript/latest/references/core/widgets/AreaMeasurement2D/),
  [QGIS measure tools help](https://svn.osgeo.org/qgis/trunk/qgis/resources/context_help/QgsMeasureDialog-en_US)
  (an older help text; the right-click finish was not re-checked in a current QGIS).
* **Compare:** side by side by default on a desktop, a slider on a phone and whenever asked; the
  slider only when both pictures share a georeference, since a slider over two scales misleads.
* **Renovation evidence** is recorded from the compare (the two dates it shows), as
  corroboration only, which the panel says.
* **Phone (390 px), redesigned not stacked** (the repository's rule: ask whether each element
  belongs on a phone): the house question first, one picture at a time with the view chips
  swiping sideways, the dated pictures and the four sides as swipeable rows, the compare as a
  slider. Cut: zoom buttons, the optional head actions (Take them again when nothing asks for it,
  the back button the breadcrumb already gives), the list of assets to measure, thumbnail
  credits. The tracing tool is desktop and tablet only and the phone says so instead.

### Verified

Node: `tests/property-model.test.cjs` (the measurement against the server's documented values,
the ellipsoid's closed form at every latitude from 25 to 49 N within 0.01 %, and the server
module's own answers on 24 synthetic shapes to the cent; georeference round trips; status texts;
the history strip; capabilities), `tests/sample-property.test.cjs` (the routes as the contracts
say, the drawn site measuring what it is, the measurement pricing the row),
`tests/property-screen.test.cjs` (the rendered area for each capability set and state, the
correction it adds, 412 and 429). Browser: Chromium at 1440 x 900 and WebKit at 390 x 844 on the
sample, every state and the flows above; no console error from these screens (the only errors
were the sample photos absent from git, as before). Captures are kept outside the repository
(`~/basis-eval-data/work/property_screen/`). Not verified: a real capture's PNGs (the sample draws
SVG), the iOS Simulator, a screen reader pass, live mode against the branches' running backend.

## October 22: shared engineer interface

The photo workspace's contrast and control discipline now extends through the engineer
workflow and public entry. Glass stays in navigation; documents, forms and numerical
tables use opaque surfaces. Compact study navigation leaves more space for evidence.
Appraisal gets independent field/document scrolling; rooms keep separate named groups;
Library keeps a register that scales through pagination. No new owner workflow or
unsupported persistence was added. The plan, reference decisions and verification are
recorded in [INTERFACE_REVIEW_QA.md](INTERFACE_REVIEW_QA.md).

## October 22: the wired photo component workspace

This section supersedes the historical prototype-only description below **for the photo
viewer**. Changes are confined to `web/`; the shared viewer uses the real object API in
live mode. Sage glass navigation and the Basis assets are retained. Working content has
opaque surfaces: forest canvas `#24382f`, white inspector, ink `#213b30`, secondary text
`#53675d`, accent `#3c6b54`, border `#d5dfd8`. Existing Inter supplies a 12/13/18/26px
scale. Spacing follows an 8px rhythm; tokens define colors, sizes, radii and shadow.
Hover/focus changes take 180ms and respect reduced motion. The photo carries the visual
weight; its inspector is a single, independently scrolling column, not a page of cards.

The initial design plan was a photo editor with a stable canvas, type/instance inspector,
and room filmstrip. Reviewing it against this brief removed decorative metrics, model
metadata and additional nested toolbars. Selection updates the mounted workspace; it
does not rebuild the sidebar or trigger document scrolling.

### Research and decisions

These are interaction references, not claims that the products were copied or that their
logged-in applications were comprehensively tested.

* [CVAT AI tools](https://docs.cvat.ai/docs/manual/advanced/ai-tools/): choose a class
  before drawing, and distinguish positive/negative refinement from final acceptance.
  Basis exposes the supported box/candidate flow and clearly identifies missing refinement.
* [Label Studio interactive annotation](https://labelstud.io/guide/ml_tutorials/segment_anything_model):
  inspect a suggestion before accepting it. The current API persists immediately, so
  Basis says so and offers Keep/Remove afterward rather than pretending it has a draft API.
* [Roboflow Smart Polygon](https://roboflow.com/blog/sam-2-roboflow): separate finding an
  outline from selecting/reviewing an object; retain explicit user control over the result.
* [V7 Auto-Annotate](https://docs.v7labs.com/docs/auto-annotate): make correction a visible
  next step beside a selected object. Refine/Split/Merge live with that object’s actions.
* [Encord image editor](https://docs.encord.com/platform-documentation/Annotate/annotate-label-editor/annotate-images):
  readable labels over busy images, explicit shape tools, and overlap management. Basis
  uses solid 36px pin targets, leader lines, a dense-cluster picker, and repeat-click/key cycling.
* [Segments.ai vector interface](https://docs.segments.ai/how-to-annotate/label-images/image-vector-interface):
  one selection shared by image and sidebar, with an explicit return to selection mode.
* [Meta’s interactive selection demonstration](https://ai.meta.com/blog/segment-anything-foundation-model-image-segmentation/):
  ambiguity can have several valid masks. Offer candidate preview/cycling rather than
  silently choosing an obscuring outline.
* [Figma canvas controls](https://help.figma.com/hc/en-us/articles/15297425105303-Explore-design-files)
  and [Apple Photos shortcuts](https://support.apple.com/en-ge/guide/photos/pht9b4411b24/mac):
  fit/zoom/pan and visible photo navigation. Canvas zoom is separate from browser zoom;
  input fields and drawing contexts retain their keyboard behavior.
* [Apple HIG](https://developer.apple.com/design/human-interface-guidelines/): preserve
  the established navigation/content distinction. The specific inspector page could not
  be retrieved by the research tool; no unverified inspector quotation is used here.
* [Refactoring UI public chapter outline](https://www.refactoringui.com/): consistent
  spacing/type choices and a deliberate hierarchy instead of many equally weighted boxes.
* [Linear’s UI redesign](https://linear.app/now/how-we-redesigned-the-linear-ui): reduce
  navigation noise and align headers, controls and metadata around the task.
* [Vercel Geist](https://vercel.com/geist/stack): a common token/control system and
  strong contrast. This is plain JavaScript/CSS, not a React/component-library migration.
* [Stripe Dashboard](https://docs.stripe.com/dashboard/basics): keep navigation separate
  from contextual resource actions and use action-specific confirmation.
* [NN/g heuristics](https://media.nngroup.com/media/articles/attachments/NNg_Jakob%27s_Usability_Heuristic_Summary.pdf):
  visible save progress, plain language, reversible exits, and honest unsupported states.

The existing mock screenshots and verification claims below describe earlier versions;
current results and limits are in [VISION_REVIEW_QA.md](VISION_REVIEW_QA.md).

This is an isolated, clickable visual proposal. It retains the current app's actual Basis logo PNGs, Inter font, and established green palette. No production frontend routes, Firebase logic, backend files, or API contracts were changed. No external messages, deployment, real uploads, or model calls are performed.

## Open the review

From this directory:

```sh
python3 -m http.server 3100 --bind 127.0.0.1
```

Open http://127.0.0.1:3100/#landing. Use the screen selector at the top to explore 19 views, including existing-page findings and proposed enterprise pages. The review works as static HTML/CSS/JS; no install is required. Do not deploy this fixture gallery as the production website.

## Team workspace extension

The owner/engineer proposal is documented in [TEAM_HANDOFF.md](TEAM_HANDOFF.md). The role selector demonstrates owner-only overview and invitations, all-team versus personal studies, creator/editor attribution, creator-only engineer lists, invitation acceptance states, and polled editing-presence/read-only concepts. No actual team service or permission enforcement was implemented.

`team-verification.json` records 114 repeated desktop view/role checks across 19 views and two roles, plus the role and editing-state interactions exercised. Although viewport changes were requested, the measured page viewport remained desktop-sized. These do not establish final phone/tablet behavior. No page-level overflow or broken images were found at the measured desktop size.

## Direction

Preserve the existing brand and useful workflow. Add depth through soft green backgrounds, translucent navigation, subtle surface highlights, rounded controls, and image-aligned object selection. Keep tables, source documents, and evidence on stable, solid surfaces. Glass is a CSS interpretation inspired by Apple's navigation/material guidance, not a claim of native Liquid Glass refraction.

Motion is limited to user-triggered hover feedback. Reduced-motion, reduced-transparency, and increased-contrast CSS are included. Primary-button gradients were darkened after checking white-text contrast against their lightest color stop.

## Original landing page recovered

The sibling dev/GitHub/basis-landing and dev/GitHub/costseg_landing directories are empty copies. Actual source was found at:

`/Users/bryanramirez-gonzalez/Documents/GitHub/costseg_landing`

Its mounted page contains: navbar, Cost Segregation Accelerated hero, Book a demo, product screenshot, feature cards, marketing metrics, Record / Review / Receive, pricing, final CTA, and footer. FAQs appears in navigation but is not mounted as a section.

Original draft pricing is retained in the proposal for visual review:

- Free: $0/month; 2 projects/month.
- Team: $750/month; 50 projects/month.
- Enterprise: custom, historically described as $2,000–$5,000/month; unlimited projects.

These are recovered marketing terms, not verified current commercial offers. Existing feature, benchmarking, compliance, and numerical performance claims require confirmation before publication. The proposed homepage does not repeat the unverified performance metrics or blanket compliance claim.

The older landing page uses a cube/Base mark, while the current application uses the Basis logo PNGs. This proposal preserves the current application's actual logo assets and does not introduce a new mark. Public content structure, demo entry point, and pricing tiers remain present.

A standalone `basis-landing.jsx` also exists in Documents/GitHub/basis-landing, but that directory's mounted `src/App.jsx` is a Vite starter. The costseg_landing app is the verified mounted original described here.

## Scope and coverage

All 15 `frontend/src/app/**/page.tsx` files were read. Ten distinct legacy screen families and the photo modal were inspected with synthetic/local fixtures. Several paths are redirects rather than separate screens:

- `/` routes to sign-in or dashboard.
- `/study/[id]/review/resources` is appraisal review.
- `/study/[id]/review/first` is photo/room organization.
- `analyze/assets`, `analyze/takeoffs`, and `review/takeoffs` redirect to engineering takeoff.
- Engineering takeoff index routes to the first asset or shows an empty state.

The real app at port 3000 stayed on the authentication loading screen during inspection. To inspect protected layouts, `legacy-preview.py` creates a disposable copy under `/tmp/basis-legacy-visual-audit`, substitutes local fixture providers, disables Firebase initialization and live study service operations, and uses a system-font fallback. The production authentication and data providers are untouched. Do not treat fixture rendering as an end-to-end application test.

To reproduce legacy fixtures:

```sh
python3 design-review/legacy-preview.py
cd /tmp/basis-legacy-visual-audit
npm run dev -- --hostname 127.0.0.1 --port 3001
```

The original landing was separately reproduced under `/tmp/basis-original-landing`, with its layout and components intact, a system-font fallback, and the available Next runtime. Its screenshot is a visual reproduction, not a live deployment inspection.

## Contract boundaries

Checked sources: `docs/api/openapi.json`, `backEnd/basis/api/routes/decisions.py`, `backEnd/basis/api/routes/evidence.py`, and `backEnd/basis/workflow/study_workflow.py`.

- The workflow envelope contains progress inside `status`, which can be null.
- Photo analysis occurs during `extracting`; the current Stage enum has no separate `analyzing_photos` value.
- pending_photos is remaining work. completed_photos is incremented after terminal attempts, including flagged failures; do not label it successful detections.
- `awaiting` determines where a decision is allowed; stage and revision are also required.
- Approval with corrections is rejected. The current OpenAPI example still shows the opposite and needs later backend documentation correction.
- The evidence endpoint returns an empty list.
- Cancellation needs execution-status/run-outcome handling; StudyStatus does not include cancelled. Cooperative cancellation can produce a completed execution with a cancelled run outcome.
- Full appraisal, room inventory, and asset gate read payloads are not exposed by the checked API spec. Presentation fields in this gallery are not frozen API schemas.
- Per-photo object records, SVG outlines, manual additions, source pages, and citations remain illustrative. Outlines are hand-drawn paths aligned to the local photo, not SAM output.
- Residential 27.5-year and nonresidential 39-year categories must remain study-dependent. No tax recommendation or classification is established by sample data.
- Workflow budget is distinct from customer billing.

## Verification

`layout-checks.json` records the initial desktop (1440×1000) and phone (390×844) layout pass across 17 screens: no page-level horizontal overflow and no broken image references. A further 51 repeated desktop layout checks after refinement, plus all baseline/proposal image pairs, are recorded in `verification.json`. The requested size changes did not affect the measured viewport in that pass, so final phone/tablet layout remains unverified. No page-level overflow or broken image references were found at the measured desktop size.

Browser interactions checked:

- Study filters, query match, no-match state, and clearing search.
- Per-object outline selection using keyboard Enter, hide/show outlines, remove/restore, and marking a photo reviewed.
- Appraisal correction entry, approval guard when corrections exist, and returning to extraction.
- All nine processing/exception preview states.
- All five takeoff tabs.
- Export-not-connected messaging and Escape dismissal of the modal.

These checks verify the design gallery only. Backend wiring, real auth, data persistence, uploading, evidence delivery, report export, permission enforcement, and real study completion are not implemented by this work.

## References

- [Apple: Materials](https://developer.apple.com/design/human-interface-guidelines/materials) — glass as a navigation/control layer.
- [Cursor](https://cursor.com/) — product-first public storytelling and interface imagery.
- [Linear](https://linear.app/) — workflow hierarchy and consistent product surfaces.
- [Procore Estimating](https://www.procore.com/estimating) — domain-relevant source-linked takeoff information.

Images are existing local repository property-photo assets. Logo files are byte-for-byte copies of the app assets. Inter is copied from the existing app's generated Next font cache for a self-contained local preview.

## Individual screenshot delivery

` screenshots/index.html ` is a browsable gallery with 21 separate full-page page/role images, 22 tab/state images, 3 updated navigation views, and 2 draft-dialog views. `basis-page-screenshots.zip` contains all 48 images, their manifests, and an offline image index. These are direct browser captures of the proposal, with illustrative data. Main page images are 1778 pixels wide; state captures retain the browser-provided resolution.

## Navigation refinement

The prototype defaults to the compact glass rail. An explicit button expands labels and the workspace/account context. Home uses a house icon; Settings uses a cog; the workspace logo returns to the studies dashboard. Public logos still return to the landing page. The toggle retains keyboard focus and supports Enter, Space, and Escape, following the [WAI disclosure control guidance](https://www.w3.org/WAI/ARIA/apg/patterns/disclosure/).

Verified in the browser: both modes at an actual 820px viewport, Home/logo/Start study/Settings destinations, navigation state across pages, active-page semantics, Owner and Engineer links, unchanged appraisal screen access, and mobile overlay dismissal by clicking the backdrop at an actual 481px viewport. Both scripts pass node --check. These are prototype checks, not production authentication or backend checks. Updated compact and expanded screenshots are included separately; earlier page captures retain their previous navigation.

## Sidebar motion, identity, and hover preview

The sidebar now stays mounted when toggled. A 360 ms CSS transition animates its width, label opacity, and the original logo inside a growing glass pill. The user avatar remains visible when collapsed; expansion reveals name, company, and role. The account entry opens Settings. The design-notes question mark was removed from the product rail; design notes remain in the prototype toolbar.

Mouse hover opens an overlay after 120 ms, preserving the page position. Leaving closes it after 180 ms unless keyboard focus is inside. The toggle pins the sidebar open; Escape dismisses either mode. Hover is limited to fine-pointer devices above the mobile breakpoint; small screens retain button and backdrop control. A pending hover timer is cancelled on navigation, manual toggling, and breakpoint changes. Reduced-motion CSS disables transitions.

Browser verification: intermediate widths were observed in both transition directions; the draft property-name input survived Enter/Space toggles; focused controls remained mounted; hover kept the main page at x=91.98px in a 1158px viewport; moving away closed the preview, pinning retained expansion, and Escape dismissed it. Account navigation, Taylor Reed/Owner and Alex Morgan/Engineer identity, hidden engineer administration, and mobile backdrop dismissal at 481px were checked. Browser console returned no errors. Both scripts passed node --check. No production auth or backend changes.

References: [CSS transitions](https://developer.mozilla.org/en-US/docs/Web/CSS/Reference/Properties/transition), [reduced motion](https://developer.mozilla.org/en-US/docs/Web/CSS/Reference/At-rules/@media/prefers-reduced-motion), and [WAI content on hover or focus](https://www.w3.org/WAI/WCAG22/Understanding/content-on-hover-or-focus.html).

## Unsaved changes and local preview drafts

The compact sage glass prompt offers Save draft, Discard changes, and Keep editing. It uses the existing Basis logo and navigation material. Home, the logo, page links, the preview selector, role changes, and browser hash navigation are guarded when the tracked study draft differs from its last saved values. Escape and the close button keep editing; keyboard focus is trapped in the alert dialog. Clicking the backdrop never discards work.

Save draft stores form and staged review edits under a versioned, role-specific localStorage key. It does not upload files, submit gate decisions, or call a backend. File names can be retained, but file bytes are not stored. Asset form values survive tab and component changes. Discard restores the saved baseline, including visible asset inputs. Reverted edits return to a clean state. Storage errors retain the dirty state and show an error without navigating. The demo contains one sample study draft per preview role; it is not a multi-study persistence or authorization implementation.

Browser checks: all three choices; saving, reloading, and restoring the property name; asset quantity and notes across tabs; discarding asset edits back to quantity 1420 and empty notes; Back/Keep editing retaining the input and URL; role-switch protection; Escape, tab order and wrapping; a 481px layout with 16px dialog margins; and no browser console errors. Six node tests cover dirty/revert behavior, unload-listener attachment, storage failure, restoration, corrupt storage, role separation, and field-order equivalence. Run: `node --test design-review/tests/drafts.test.cjs`. All six passed.

A native beforeunload warning is attached only while dirty. Its browser-specific wording, mobile limitations, and actual native prompt appearance were not verified by the browser checks. In-app dialogs and saved-draft restoration were verified. The prototype hash guard restores a blocked address with replaceState; production needs the router's history-aware navigation blocker.

Pinned navigation now docks flush left with square outer edges and fills the viewport below the preview toolbar; the main pane reserves space beside it. Compact and hover modes retain the floating glass rail. Verified dock coordinates: left 0px, top 43.99px, bottom 896.66px at viewport height 896px (rounding from the browser zoom).

References: [beforeunload](https://developer.mozilla.org/en-US/docs/Web/API/Window/beforeunload_event) and [WAI alert dialogs](https://www.w3.org/WAI/ARIA/apg/patterns/alertdialog/).

## Latest workspace refinement (October 16)

Home now differs by role. Owners land on Company overview with company-wide active/completed/total counts and team workload; My work switches to their personal study list plus owned/assigned review queue. Engineers see their own or explicitly assigned work with no owner controls. Company review workload is separate from personal notifications. Activity has been shortened in navigation and redesigned as a dated, attributed history with expandable field changes. The company label sits under Basis; the footer shows name and role. The glass navigation and existing Basis logos are retained.

Run `node --test design-review/tests/*.cjs`: all 16 tests passed, covering drafts, role-scoped fixture visibility, assignments, counts, creator workload, combined filters, pagination, and attributed activity. Browser checks confirmed different owner/personal/engineer views, creator filtering, the owner assigned Fairview review versus the engineer Harbor review, 240-study counts (200 active / 40 completed), final page 231–240, before/after history, and no console errors. Owner and engineer layouts were inspected at an actual 390px viewport with document width 390px. This verifies these workspace views, not every existing page at that width.

The latest individual captures are under screenshots/latest/ and appear first in the screenshot gallery; previous captures are labeled earlier revisions. API wiring, real tenant permissions, live aggregates, invitation delivery, presence, and durable event history remain backend work. The existing reference-study detail screens are not bound to every row in the large fixture. See TEAM_HANDOFF.md for integration requirements.

Company logo candidates are shown in brand-references.html using official, unmodified CSSI and CBIZ wordmarks. README.md lists both firms as pilots; the intended workspace brand is not yet confirmed.

The footer user button now opens an account menu with identity and Log out; the gear still opens settings. Keyboard/outside dismissal and dirty-study navigation protection were verified. Log out is a local sign-in-screen preview, not real session revocation. See TEAM_HANDOFF.md for auth wiring requirements and browser checks.

## Settings page, replacing the profile dialog

The gear is labeled Settings and stays outside the account menu. Both it and Profile settings in the user menu open the full Settings page; the latter selects Profile. Owners see Profile, Workspace, Cost sources, and Team & invitations. Engineers see personal Profile. Name/photo controls live in the page, not a modal. Profile saves remain browser-local; company changes remain unconnected previews.

The full-page structure, entry points, role visibility, name validation/save/Cancel/reload, and 390px fit were verified in the browser. All 20 tests passed. The native photo-picker check was interrupted; photo processing is covered with mocked image/canvas tests, not a completed browser upload check. Latest captures: screenshots/latest/settings-profile.png, settings-workspace.png, settings-engineer.png, and settings-mobile.png. TEAM_HANDOFF.md records the persistence limits and backend work.

## Engineer-first walkthrough

Open [engineer-walkthrough.html](http://127.0.0.1:3100/engineer-walkthrough.html) for all 13 current engineer screens and a short proposal for each. Appraisal review and study Files have new layouts; other views retain their current structure with the shared legibility treatment. The prototype now defaults to Engineer. The sidebar mechanics remain unchanged. The dashboard removes the duplicate summary for engineers and shows creator-owned work as Created by you.

The Files page demonstrates a per-property library, appraisal/photo/supporting-document categories, search, photo previews, and sample image download links. Its Add files control is a design concept; storage and uploads remain unconnected. The original PDF is represented by a clearly labeled placeholder and is not downloadable. The review fixture now uses five photos consistently. See TEAM_HANDOFF.md for verified behavior and the remaining integration work.

The latest engineer image bundle is basis-engineer-screens.zip; it includes the offline walkthrough and individual viewport/full-page/state captures. The earlier image gallery and archive remain available as historical design revisions. All 21 tests passed. New appraisal and Files layouts were checked at measured desktop 1416px and narrow 487px widths, with no document overflow. Other pages are shown for review and still have specific follow-up design proposals.

October 18: Library is now the company-wide study archive, with a separate read-only study record, historical dates, search by property/client/address/engineer/file name, and Studies/Files views. Home stays personal. Client identity is included in the upload form and study list. Upload uses one mixed-file target with local group suggestions and filters. The latest 15-screen guide and screenshot ZIP include these views. See TEAM_HANDOFF.md for the verified behavior and backend work still required.

Follow-up: Library now browses studies only; files/reports/activity stay inside their study. PDF file cards have first-page thumbnails and a real local PDF.js reader (pages, zoom, download). Locally selected PDFs use the same reader. The archive demonstration uses a clearly labeled fictional PDF; original-document storage remains unconnected. Viewer screenshots are included in the guide.

October 18 Library polish: revised the whole study register with a full-width search, compact status filters, custom sort/page-size menus, stronger type/contrast, fewer repeated actions, and responsive cards. The approved sidebar is unchanged. Updated Library, menu, narrow-screen and before-comparison screenshots are in the engineer guide and ZIP.

October 18 engineer-wide pass: the 15-screen walkthrough now contains current screenshots for every engineer view. product-polish.css and product-controls.js unify controls and working surfaces while preserving the sidebar. Start a study also has a sample address-suggestion combobox with manual entry and draft persistence; real address lookup is not connected. The save-before-leaving dialog has corrected inset spacing and a compact glass presentation. See TEAM_HANDOFF.md and the desktop/mobile measurements for verified behavior.

October 18 room-review repair: separate collapsible room groups, full-card component selection, current-room Previous/Next and filmstrip, and a large photo viewer for every fixture photo. See the updated room/viewer screenshots and TEAM_HANDOFF.md. Integration remains with Claude Code.

# The Couchdogs design language

One look for the TV, the devices, the website and anything else Couchdogs shows. Use these values instead of picking new ones; the code that already uses them is listed at the end.

## Colours

| Name | Hex | Use |
|---|---|---|
| Charcoal | `#121318` | Page background everywhere. Not navy: a navy page looked bright blue on a TV. |
| Charcoal 2 | `#171922` | A second background band on long web pages |
| Navy | `#13203D` | Tiles, cards, the dogs in the logo |
| Couch orange | `#FC7749` | Focus, primary buttons, the couch |
| Dogs orange | `#F46A3A` | "dogs" in the wordmark, links, highlighted words |
| Warm white | `#FAF7F2` | Text on dark, the logo's background, light bands |
| Dim | `#A3A6B0` | Secondary text, hints |
| Muzzle / ear | `#4A5372` / `#2C3759` | Logo details only |

Orange is for one thing per view: the focused tile, the main button. Never orange body text.

## Type

- **Headings, tile names, buttons:** Quicksand Bold (`fonts/Quicksand-Bold.ttf`, SIL OFL). It is the only weight we ship.
- **Body text:** the system sans-serif (`system-ui`).
- On the TV, sizes are in `vh` so they read the same from the couch at any resolution.

## Shapes

- **Rounded, never sharp, two sizes.** Blocks (tiles, the header block, screenshots, the install box): 1.5vh on the TV, 16 px on the web. Small things (badges, chips, web buttons): 1vh on the TV, 11 px on the web. No full pills: they read as a second style next to the logo block. Dialog cards on the TV use 3vh.
- **Flat.** No blurred shadows on the TV (its renderer, Servo, draws them as hard blobs); a soft shadow is fine on the web.
- **Glow, on the web only:** a soft couch-orange glow behind dark objects that would melt into the charcoal page (device frames). Not behind flat crops of the interface: those sit on the page as they are. No bright full-width bands; light surfaces stay small (the logo block, the header). Long pages alternate full-width sections between Charcoal and Charcoal 2.
- **Focus** is an orange outline and a slight scale-up (1.05 on tiles), never a colour change of the whole tile.

## The logo

| File | What | Where |
|---|---|---|
| `couchdogs-logo.svg` | The banner: the dogs on the couch and the wordmark, on warm white with rounded corners | README, website header, anywhere wide |
| `couchdogs-icon.svg` | The dogs on the couch in a warm-white rounded square | App icons, favicons |
| `couchdogs-mark.svg` | The dogs on the couch, no background | On light backgrounds only |
| `couchdogs-mark-dark.svg` | The mark lit from behind by a soft blue glow | Small marks on dark backgrounds (the docs header) |
| `couchdogs-boxart.svg` | 3:4 box art | Moonlight's app list |
| `couchdogs-social.png` | 1280×640 preview card | GitHub social preview |

- The navy dogs disappear on charcoal: on a dark background, use the banner or the icon (both bring their warm-white block), or the dark mark.
- **On the TV** the banner's block sits flush with the top-left corner, as part of the header, followed by the page's name. **On the web** the header is one warm-white block, inset and rounded, holding the logo, the links and the main button.
- Never recolour, stretch or redraw the logo. `generate.py` makes every SVG (`uv run --no-project --with fonttools python brand/generate.py`); change the logo there.

## Icons

- **UI icons:** simple line icons, round caps and joins, in warm white (orange for emphasis on the web).
- **App icons:** each app's own icon where its brand allows it. Where it does not (YouTube), a Couchdogs-drawn icon: a white line drawing on a rounded square with a diagonal gradient.

## Motion

Short and calm. On the TV, focus moves with a 0.12 s transform and colour change, and nothing runs while the page is still. On the web, sections fade up once as they scroll into view, and not at all with reduced motion turned on.

## Words

Plain and direct, as in the docs: say what it does for a household, in short sentences. No em dashes.

## Where these values live in code

- The TV and device interface: `:root` in `stack/shell/web/shell.css`
- Device frames on the website (TV, laptop, handheld, phone) are drawn in CSS in the landing page, in near-black `#0a0b0f`; screenshots go inside them unchanged
- The website: `website/site.css` (docs pages) and `website/overrides/home.html` (the landing page)
- The logo: the constants at the top of `generate.py`

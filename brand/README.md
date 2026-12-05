# The name and the icon

![The nine icons](icons.png)

Chosen on 4 December 2026: the name **Hindsight** (1 below), on its own, without "EG" in front, and the icon
**Screen** (`icons/02-screen`), the dot on your screen. The app used to be called EG Recorder, a working title; at its
first start under the new name it moves its settings, cache and `Videos\EG Recorder` folder across (`paths.migrate`).
The icon: `tools/make_icon.py` copies `icons/02-screen/icon.ico` to `assets/hindsight.ico`, where the window, taskbar
and tray (`egrec/look.py`), the program file (`build.ps1`) and the installer take it from. The rest is kept as the
record of what was looked at; the names on the sheet are the first nine, which were turned down.

## Names

The first nine (Glimpsewright, Replaylumen, Rewindlight, Encorelight, Cliplantern, Reelmotif, Momentrondo,
Cuelantern, Hindlight) were turned down: made-up compounds that need explaining. These are real words and plain
compounds that say what the app is for the moment you hear them.

Looked up on 4 December 2026 with a web search for a recording, clipping or video app of the same name. Every one is
registered as .com and .app, as real words are, so a website would need a longer address (get…, …app, eg…). That
isn't a trademark search. Before publishing, look the chosen one up at USPTO, EUIPO and WIPO's Global Brand Database.

| # | Name | Why | Same name in this field |
|---|---|---|---|
| 1 | **Hindsight** | instant replay is hindsight: you decide to keep it after it happened | none found |
| 2 | **Encore** | once more: the replay | none found |
| 3 | **Tapeloop** | how instant replay works: an endless loop of tape holding the last minutes | none found |
| 4 | **Comeback** | the comeback you'll want to show, and the moment brought back | none found |
| 5 | **Receipts** | gamer slang for proof: it happened, here's the clip | none found |
| 6 | **Gotcha** | caught on tape | none found |
| 7 | **Keepsake** | the moments worth keeping | none found |
| 8 | **Cutback** | a cut, back in time | none found |
| 9 | **Kept** | everything worth keeping, kept | none found |

Left out after the search: **Clutch** ("Clutch" shares console and PC game clips, and "Clutchd" is an instant replay
recorder for PC games), **Afterplay** (a retro-gaming platform, and "AfterPlay: Court Recorder" records play
sessions), **Spool** (an iOS music-video editor) and **Echo** (a free open-source game clip recorder). Left out
without a search, as known names in the field: **Flashback** (FlashBack Express, a screen recorder), **Lookback** (a
user-research recorder) and **Rerun** (rerun.io, which records and replays data).

## Icons

Drawn with Keyrondo's and Handstream's code (`tools/icon_parts.py` and the frame of `tools/draw_concepts.py`): the same
tile, the same orange, grey and white, the same bevels and shadows, the same checks. Only the nine drawings are new,
and the sheet uses EG Tessel.

Each folder in `icons` has four variants, each as `.svg` (one drawing), `.png` (512 px) and `.ico` (16, 20, 24,
30, 32, 36, 40, 48, 60, 64, 72, 80, 96, 128 and 256 px):

| | |
|---|---|
| `icon` | on the dark tile of EG Player, Freepad, Keyrondo and Handstream |
| `icon-light` | on orange, for Windows' light mode |
| `bare-dark` | without a tile, for dark taskbars |
| `bare-light` | without a tile, for light taskbars |

Made after Microsoft's guidelines for Windows app icons, as the family's were:

- drawn on the 48 x 48 grid, seen straight from the front, no letters, one or two metaphors, as few shapes as possible;
- one hue (orange) plus greys in light, medium and dark, so that the shapes can be told apart without colour;
- up to 48 px drawn anew: larger shapes, no shadows, straight edges on whole pixels, and 24 px and below simplified
  (fewer film holes, thicker rings and handles, bigger gaps);
- the bare ones have 94 to 100 % of their area at a contrast of 3:1 or more with the taskbar, and a margin of at
  least 7 px of 256, measured in [checks.txt](checks.txt). The closest pair at 16 px (Rewind and Trim) differs by 34
  of 255, more than any pair in Handstream's set.
- Weak spots: on a light taskbar the dark tile of Ring and Screen has only a third of its area at 3:1 (their big
  white shapes), and Film on orange for light mode only 17 % (a light picture on a light taskbar).

`tools/draw_concepts.py` draws all of it again; `--sheet` draws only `icons.png`.
